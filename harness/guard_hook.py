"""실행 전 검사를 세션에 잇는다. 입력 읽기, 기록, 설치를 맡는다."""
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from harness import config, guard, projects
from harness.store import HarnessError, Refused, read_json, run_git, write_text

HELP = "검사가 고장 났다면 사용자가 터미널에서 harness guard uninstall <프로젝트>를 실행하면 꺼집니다."
SETTINGS = ".claude/settings.local.json"
TIMEOUT = 30
MASKS = [
    (re.compile(r"(?i)(bearer|basic|token)(\s+)[^\s'\"]+"), r"\1\2***"),
    (re.compile(r"(?i)([\w-]*(?:token|secret|password|passwd|api[_-]?key|access[_-]?key|private[_-]?key)[\w-]*)(\s*[=:]\s*|\s+)([^\s'\"]+|'[^']*'|\"[^\"]*\")"), r"\1\2***"),
    (re.compile(r"(://[^/\s:@]*):[^@\s/]+@"), r"\1:***@"),
    (re.compile(r"\b(gh[pousr]_|github_pat_|sk-|pk_live_|sk_live_|xox[a-z]-|AKIA|AIza)[\w-]+"), r"***"),
    (re.compile(r"\b(?=[\w+/-]*\d)(?=[\w+/-]*[A-Za-z])[\w+/-]{48,}={0,2}"), "***"),
]


def mask(text):
    for pattern, to in MASKS:
        text = pattern.sub(to, text)
    return text


def inside(path, folder):
    path, folder = Path(path).resolve(), Path(folder).resolve()
    return path == folder or folder in path.parents


def who(folder):
    """(워커인지, 프로젝트). 세션이 시작된 폴더로 안다."""
    for key, w in config.workers().items():
        if w.get("path") and inside(folder, w["path"]):
            return True, key.split("/")[0]
    for slug, path in config.load()["local_paths"].items():
        if inside(folder, path):
            return False, slug
    return False, None


def branch(path):
    try:
        return run_git(path, "branch", "--show-current", check=False).stdout.strip() or None
    except (HarnessError, OSError):
        return None


def context(data):
    """(판정에 쓸 사정, 프로젝트 이름)"""
    cwd = data.get("cwd") or os.getcwd()
    worker, slug = who(os.environ.get("CLAUDE_PROJECT_DIR") or cwd)
    state = config.load()["state_dir"]
    project = (state and slug and read_json(Path(state) / projects.rel(slug))) or projects.DEFAULTS
    closed = [p for d in filter(None, (config.config_dir(), state)) for p in {Path(d).as_posix(), Path(d).resolve().as_posix()}]
    return guard.Context(worker=worker, cwd=Path(cwd).as_posix(), home=Path.home().as_posix(), closed=closed, branch=branch,
                         protected={"main", "master", project["base_branch"]}, deploy=project["deploy_commands"],
                         paid=project["paid_commands"]), slug


def record(row):
    """한 줄로 남긴다. 실패해도 도구 호출을 막지 않는다."""
    try:
        d = config.config_dir() / "log"
        d.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False) + "\n"
        fd = os.open(d / f"guard-{row['at'][:7]}.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except OSError:
        pass


def records():
    rows = []
    for f in sorted((config.config_dir() / "log").glob("guard-*.jsonl")):
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass  # 쓰다가 꺼진 줄
    return rows


def stats():
    rows = records()
    verdicts = Counter(r["verdict"] for r in rows)
    return {"total": len(rows), **{v: verdicts[v] for v in ("allow", "ask", "deny", "pass", "error")},
            "rules": Counter(r["rule"] for r in rows if r.get("rule")), "since": rows[0]["at"] if rows else None}


def answer(verdict, reason, codex):
    """도구가 읽을 답. Codex는 묻기를 지원하지 않고, 허용은 답하지 않는 것으로 알린다."""
    if codex:
        if verdict in ("allow", "pass"):
            return None
        if verdict == "ask":
            verdict, reason = "deny", f"{reason} Codex에서는 확인 창을 띄울 수 없으니 사용자가 직접 실행해야 합니다."
    if verdict == "pass":
        return None
    out = {"hookEventName": "PreToolUse", "permissionDecision": verdict}
    return {"hookSpecificOutput": {**out, **({"permissionDecisionReason": f"[하네스] {reason}"} if reason else {})}}


def run(stream, codex=False):
    """훅의 시작점. 무엇이 잘못돼도 도구를 통과시키지 않도록 종료 코드 2를 돌려준다."""
    at = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        data = json.loads(stream.read().decode("utf-8"))
        tool, given = data["tool_name"], data["tool_input"]
        if not isinstance(tool, str) or not isinstance(given, dict) or (tool == "Bash" and not isinstance(given.get("command"), str)):
            raise ValueError("입력 형식이 다릅니다.")
        ctx, slug = context(data)
        verdict, rule, reason = guard.decide(tool, given, ctx)
        result = answer(verdict, reason, codex)
    except Exception as e:
        record({"at": at, "verdict": "error", "rule": None, "text": type(e).__name__})
        print(f"[하네스] 실행 전 검사가 실패해 막았습니다: {type(e).__name__}: {e}\n{HELP}", file=sys.stderr)
        return 2
    text = given.get("command") or given.get("file_path") or given.get("path") or ""
    record({"at": at, "who": "worker" if ctx.worker else "manager", "project": slug, "tool": tool, "verdict": verdict, "rule": rule,
            "text": mask(str(text))[:120]})
    if result:
        print(json.dumps(result, ensure_ascii=False))
    return 0


# 설치

def executable():
    """세션이 부를 설치된 실행 파일. 개발 중인 폴더의 것은 쓰지 않는다."""
    home = Path(__file__).resolve().parent
    if not run_git(home, "rev-parse", "--show-toplevel", check=False).returncode:
        raise Refused("개발 중인 폴더에서 실행했습니다. pipx install로 설치한 harness로 다시 하세요. 개발 중 실수가 모든 세션을 막는 일을 피합니다.")
    exe = Path(sys.executable).with_name("harness.exe" if os.name == "nt" else "harness")
    if not exe.is_file():
        raise Refused(f"설치된 실행 파일을 찾지 못했습니다: {exe}")
    return str(exe)


def enabled(slug):
    return slug in config.load().get("guard_projects", [])


def _load(file):
    if not file.exists():
        return {}
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except ValueError:
        raise HarnessError(f"설정 파일을 읽을 수 없어 고치지 않았습니다: {file}") from None
    if not isinstance(data, dict):
        raise HarnessError(f"설정 파일의 모양이 다릅니다: {file}")
    return data


def _ours(entry):
    return any(h.get("args") == ["guard"] and Path(h.get("command", "")).stem == "harness" for h in entry.get("hooks", []))


def write_hook(folder, exe):
    """폴더의 로컬 설정에 훅을 넣는다. exe가 없으면 뺀다."""
    file = Path(folder) / SETTINGS
    data = _load(file)
    if run_git(folder, "ls-files", "--", SETTINGS).stdout.strip():
        raise Refused(f"{SETTINGS}가 git에 들어 있어 고치지 않았습니다. 개인 경로가 올라갈 수 있습니다.")
    hooks = data.get("hooks", {})
    entries = [e for e in hooks.get("PreToolUse", []) if not _ours(e)]
    if exe:
        entries.append({"matcher": "*", "hooks": [{"type": "command", "command": exe, "args": ["guard"], "timeout": TIMEOUT, "onFailure": "block"}]})
        ignore(folder)
    hooks = {**hooks, "PreToolUse": entries}
    if not entries:
        hooks.pop("PreToolUse")
    data = {**data, "hooks": hooks}
    if not hooks:
        data.pop("hooks")
    if data or file.exists():
        write_text(file, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def ignore(folder):
    if run_git(folder, "check-ignore", "-q", SETTINGS, check=False).returncode:
        exclude = Path(folder, run_git(folder, "rev-parse", "--git-path", "info/exclude").stdout.strip())
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with open(exclude, "a+", encoding="utf-8", newline="\n") as f:
            f.seek(0)
            old = f.read()
            f.write(("" if not old or old.endswith("\n") else "\n") + f"/{SETTINGS}\n")


def install(slug):
    """사용자가 켠 프로젝트에만 넣는다. 이 뒤로 띄우는 워커 폴더에도 들어간다. 겹치는 설정을 돌려준다."""
    folder, exe = config.local_path(slug), executable()
    write_hook(folder, exe)
    with config.edit() as c:
        c["guard_projects"] = sorted({*c.get("guard_projects", []), slug})
        c["guard_command"] = exe
    return overlaps(folder)


def uninstall(slug):
    with config.edit() as c:
        c["guard_projects"] = [s for s in c.get("guard_projects", []) if s != slug]
    folders = [config.local_path(slug), *(w["path"] for k, w in config.workers().items() if k.startswith(f"{slug}/") and w.get("path"))]
    for folder in folders:
        if Path(folder).is_dir():
            write_hook(folder, None)


def prepare(slug, folder):
    """워커의 작업 폴더에 훅을 넣는다. 세션을 띄우기 전에 부른다."""
    if enabled(slug):
        write_hook(folder, config.load()["guard_command"])


def overlaps(folder):
    """훅의 허용보다 앞서서 확인 창을 띄우거나 막는 설정과, 함께 도는 다른 훅."""
    notes = []
    for file in (Path.home() / ".claude/settings.json", Path(folder) / ".claude/settings.json", Path(folder) / SETTINGS):
        try:
            data = _load(file)
        except HarnessError as e:
            notes.append(str(e))
            continue
        for kind, text in (("ask", "묻는"), ("deny", "막는")):
            if rules := data.get("permissions", {}).get(kind):
                notes.append(f"{file.name}에 {text} 규칙이 있어 훅보다 먼저 적용됩니다: {', '.join(rules)}")
        for e in data.get("hooks", {}).get("PreToolUse", []):
            if not _ours(e):
                notes += [f"{file.name}에 다른 실행 전 훅이 있습니다: {h.get('command')}" for h in e.get("hooks", [])]
    return notes
