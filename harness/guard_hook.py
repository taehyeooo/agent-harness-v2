"""실행 전 검사를 세션에 잇는다. 입력 읽기, 기록, 설치를 맡는다."""
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from harness import config, guard, projects
from harness.store import HarnessError, Refused, read_json, run_git, write_text

HELP = "검사가 고장 났다면 사용자가 터미널에서 harness guard uninstall <프로젝트>를 실행하면 꺼집니다."
SETTINGS = ".claude/settings.local.json"
TIMEOUT = 30
MERGE = re.compile(r"(\s*(?:[\w.~:-]*(?:/[\w.~-]+)*/)?harness(?:\.exe)?[ \t]+task[ \t]+merge[ \t]+([\w-][\w.-]*)[ \t]+(T\d+))(\s*(?:2>&1\s*)?)")
MERGED = ("merged", "failed", "unconfirmed")  # 매니저의 병합 결과. 도구 호출이 아니다
TICKET_SECONDS = 24 * 3600  # 확인 창에 늦게 답할 수 있다. 다른 조건은 병합할 때 다시 본다
CUT = 400
NAMES = r"[\w-]{0,40}(?:token|secret|passw(?:or)?d|pass|passphrase|api[_-]?key|access[_-]?key|private[_-]?key|cookie|authorization)[\w-]{0,40}"
VALUE = r"(?:'[^']*'?|\"[^\"]*\"?|[^\s'\"]+)"
MASKS = [
    (re.compile(r"(?i)\b(cookie|authorization)(\s*:\s*)[^'\"]+"), r"\1\2***"),
    (re.compile(r"(?i)\b(bearer|basic)(\s+)[^\s'\"]+"), r"\1\2***"),
    (re.compile(rf"(?i)(?<![\w-])({NAMES})(['\"]?\s*[=:]\s*){VALUE}"), r"\1\2***"),
    (re.compile(rf"(?i)(?<!\S)(--?{NAMES})(\s+){VALUE}"), r"\1\2***"),
    (re.compile(r"([?&](?:key|sig|code|auth)=)[^&\s'\"]+"), r"\1***"),
    (re.compile(rf"(?<!\S)(-u|--user|-a|--body|-p)(\s+|=){VALUE}"), r"\1\2***"),
    (re.compile(r"(?<!\S)-p\S+"), "-p***"),
    (re.compile(r"(://[^/\s:@]{0,80}):[^@\s/]+@"), r"\1:***@"),
    (re.compile(r"\b(gh[pousr]_|github_pat_|sk-|pk_live_|sk_live_|xox[a-z]-|AKIA|AIza)[\w-]+"), r"***"),
    (re.compile(r"[\w+/-]{48,}={0,2}"), "***"),
]


def mask(text):
    """비밀값으로 보이는 것을 가린다. 앞부분만 보고, 잘린 끝 단어는 버린다."""
    if len(text) > CUT:
        text = re.sub(r"\S*$", "", text[:CUT])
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


def git_root(path):
    try:
        return run_git(path, "rev-parse", "--show-toplevel", check=False).stdout.strip() or None
    except (HarnessError, OSError):
        return None


def origin(path):
    try:
        return run_git(path, "remote", "get-url", "origin", check=False).stdout.strip() or None
    except (HarnessError, OSError):
        return None


def is_branch(path, name):
    try:
        return any(not run_git(path, "rev-parse", "-q", "--verify", f"refs/{kind}/{name}", check=False).returncode for kind in ("heads", "remotes/origin"))
    except (HarnessError, OSError):
        return False


def all_projects(state):
    """(등록된 모든 프로젝트, 읽지 못한 이름). 다른 레포를 향한 명령을 그 레포의 규칙으로 보는 데 쓴다.
    하나가 깨졌다고 상관없는 세션까지 막지 않는다. doctor가 알린다."""
    local, workers, out, broken = config.load()["local_paths"], config.workers(), [], []
    for file in sorted(Path(state, "projects").glob("*/project.json")) if state else []:
        slug = file.parent.name
        try:
            p = {**projects.DEFAULTS, **read_json(file)}
            if not (isinstance(p["repo"], str) and isinstance(p["base_branch"], str) and all(
                    isinstance(p[k], list) and all(isinstance(t, str) for t in p[k]) for k in ("deploy_commands", "paid_commands"))):
                raise TypeError(slug)
        except (HarnessError, OSError, TypeError, KeyError):
            broken.append(slug)
            continue
        paths = [local.get(slug), *(w.get("path") for k, w in workers.items() if k.startswith(f"{slug}/"))]
        folders = {f for d in paths if d for f in (Path(d).as_posix(), Path(d).resolve().as_posix())}
        out.append(guard.Project(p["repo"], p["base_branch"], p["deploy_commands"], p["paid_commands"], sorted(folders)))
    return out, broken


def context(data):
    """(판정에 쓸 사정, 프로젝트 이름)"""
    cwd = data.get("cwd") or os.getcwd()
    start = os.environ.get("CLAUDE_PROJECT_DIR") or cwd
    worker, slug = who(start)
    state = config.load()["state_dir"]
    project = (state and slug and read_json(Path(state) / projects.rel(slug))) or projects.DEFAULTS
    hooks = [Path(d) / SETTINGS for d in (start, config.load()["local_paths"].get(slug)) if d and slug and enabled(slug)]
    closed = [p for d in filter(None, (config.config_dir(), state, *hooks)) for p in {Path(d).as_posix(), Path(d).resolve().as_posix()}]
    return guard.Context(worker=worker, cwd=Path(cwd).as_posix(), home=Path.home().as_posix(), closed=closed, branch=branch,
                         root=git_root, origin=origin, is_branch=is_branch,
                         protected={"main", "master", project["base_branch"]}, deploy=project["deploy_commands"],
                         paid=project["paid_commands"], projects=all_projects(state)[0],
                         merge_deploys={s for s, how in merge_modes().items() if how.get("mode") != "auto"}), slug


def record(row):
    """한 줄로 남긴다. 실패해도 도구 호출을 막지 않는다."""
    try:
        d = config.config_dir() / "log"
        d.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False).encode("utf-8", "replace") + b"\n"
        fd = os.open(d / f"guard-{row['at'][:7]}.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    except Exception:  # 기록 때문에 허용한 명령이 막히지 않게 한다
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
    found = records()
    rows = [r for r in found if r["verdict"] not in MERGED]
    verdicts = Counter(r["verdict"] for r in found)
    return {"total": len(rows), **{v: verdicts[v] for v in ("allow", "ask", "deny", "pass", "error", *MERGED)},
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
        if not isinstance(tool, str) or not isinstance(given, dict) or (tool in ("Bash", "PowerShell") and not isinstance(given.get("command"), str)):
            raise ValueError("입력 형식이 다릅니다.")
        ctx, slug = context(data)
        verdict, rule, reason = guard.decide(tool, given, ctx)
        mine = tool in ("Bash", "PowerShell") and verdict in ("allow", "ask") and not ctx.worker and not codex
        red = red_merge(given["command"]) if mine else ""
        if red:
            verdict, rule, reason = "ask", rule or "merge-red", f"{red}{' 병합하면 운영에 배포됩니다.' if rule == 'deploy' else ''}"
        result = answer(verdict, reason, codex)
        if mine:
            if command := give_ticket(given["command"], "red" if red else verdict):
                result["hookSpecificOutput"]["updatedInput"] = {**given, "command": command}
        text = str(given.get("command") or given.get("file_path") or given.get("path") or "")
        if verdict == "allow" and given.get("command") and not MERGE.fullmatch(text):  # 병합은 어느 작업인지 남긴다
            text = guard.outline(text)  # 허용한 명령은 이름만 남긴다
        row = {"at": at, "who": "worker" if ctx.worker else "manager", "project": slug, "tool": tool, "verdict": verdict, "rule": rule,
               "text": mask(text)[:120]}
    except Exception as e:
        record({"at": at, "verdict": "error", "rule": None, "text": type(e).__name__})
        print(f"[하네스] 실행 전 검사가 실패해 막았습니다: {type(e).__name__}: {e}\n{HELP}", file=sys.stderr)
        return 2
    record(row)
    if result:
        print(json.dumps(result, ensure_ascii=False))
    return 0


# 설치

def executable():
    """세션이 부를 설치된 실행 파일. 개발 중인 폴더의 것은 쓰지 않는다."""
    home = Path(__file__).resolve().parent
    if not run_git(home, "rev-parse", "--show-toplevel", check=False).returncode:
        raise Refused("개발 중인 폴더에서 실행했습니다. tools/install.py로 설치한 harness로 다시 하세요. 개발 중 실수가 모든 세션을 막는 일을 피합니다.")
    exe = Path(sys.executable).with_name("harness.exe" if os.name == "nt" else "harness")
    if not exe.is_file():
        raise Refused(f"설치된 실행 파일을 찾지 못했습니다: {exe}")
    return str(exe)


def enabled(slug):
    return slug in config.load().get("guard_projects", [])


def merge_modes():
    """매니저의 병합을 켠 프로젝트와 {"mode", 켤 때의 레포와 브랜치}. 모양이 틀리면 켜지 않은 것으로 본다."""
    found = config.load().get("merge_projects")
    return {k: v for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}


def red_merge(command):
    """🔴 PR의 병합이면 확인 창에 띄울 글."""
    from harness import merge  # merge가 이 파일을 쓴다. 병합 명령일 때만 읽는다
    m = MERGE.fullmatch(command)
    return merge.question(m[2], m[3]) if m and m[2] in merge_modes() else ""


def ticket_file(slug, tid):
    return config.config_dir() / "merge" / f"{slug}-{tid}"


def give_ticket(command, verdict):
    """매니저가 부른 병합 명령에 한 번 쓰는 허가를 붙여 돌려준다. 명령이 이것 하나일 때만이다. 모르는 모양이면 None이고 병합 명령이 거절한다.
    허가는 이 호출의 명령에만 들어간다. 사용자가 확인 창에서 거절하면 아무도 쓸 수 없다."""
    m = MERGE.fullmatch(command)
    if not m or m[2] not in merge_modes():
        return None
    value = secrets.token_hex(16)
    try:
        write_text(ticket_file(m[2], m[3]), f"{verdict} {hashlib.sha256(value.encode()).hexdigest()}")
    except OSError:
        return None
    return f"{m[1]} --ticket {value}{m[4]}"


def take_ticket(slug, tid, value):
    """허가를 쓰고 (검사의 판정, 만든 시각)을 돌려준다. 다른 호출의 것이거나 오래됐으면 판정이 빈 글이다."""
    file = ticket_file(slug, tid)
    try:
        made, (verdict, digest) = file.stat().st_mtime, file.read_text(encoding="utf-8").split()
        if not hmac.compare_digest(digest, hashlib.sha256((value or "").encode()).hexdigest()):
            return "", 0
        file.unlink()  # 같은 허가를 둘이 쓰면 하나는 여기서 실패한다
    except (OSError, ValueError):
        return "", 0
    return (verdict, made) if time.time() - made < TICKET_SECONDS else ("", 0)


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
    file = (Path(folder) / SETTINGS).resolve()  # 심볼릭 링크면 가리키는 파일을 고친다
    data = _load(file)
    if run_git(folder, "ls-files", "--", SETTINGS).stdout.strip():
        raise Refused(f"{SETTINGS}가 git에 들어 있어 고치지 않았습니다. 개인 경로가 올라갈 수 있습니다.")
    hooks = data.get("hooks") or {}
    entries = [e for e in hooks.get("PreToolUse") or [] if not _ours(e)]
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


def folders(slug):
    """이 기기에서 훅이 있어야 할 폴더. 원본 레포와 워커의 작업 폴더다."""
    paths = [config.load()["local_paths"].get(slug), *(w.get("path") for k, w in config.workers().items() if k.startswith(f"{slug}/"))]
    return [p for p in dict.fromkeys(paths) if p and Path(p).is_dir()]


def uninstall(slug):
    """한 폴더에서 실패해도 나머지에서는 뺀다. 빼지 못한 까닭을 돌려준다."""
    with config.edit() as c:
        c["guard_projects"] = [s for s in c.get("guard_projects", []) if s != slug]
        if isinstance(c.get("merge_projects"), dict):  # 다시 켰을 때 병합까지 저절로 켜지지 않게 한다
            c["merge_projects"].pop(slug, None)
    failed = []
    for folder in folders(slug):
        try:
            write_hook(folder, None)
        except (HarnessError, OSError) as e:
            failed.append(f"{folder}: {e}")
    return failed


def missing(slug):
    """켜 두었는데 훅이 없는 폴더."""
    def has(folder):
        try:
            return any(_ours(e) for e in (_load(Path(folder) / SETTINGS).get("hooks") or {}).get("PreToolUse") or [])
        except HarnessError:
            return False
    return [f for f in folders(slug) if not has(f)]


def ready(exe, seconds=60, wait=3):
    """설치된 harness가 실제로 실행될 때까지 다시 부르고, 몇 번째에 됐는지 돌려준다.

    윈도우의 스마트 앱 컨트롤은 방금 설치한 실행 파일의 첫 실행을 막을 때가 있다. 조금 뒤 다시 부르면 풀린다.
    """
    end, tries = time.monotonic() + seconds, 0
    while True:
        tries += 1
        try:
            r = subprocess.run([str(exe), "--version"], capture_output=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=20)
            if not r.returncode and r.stdout.strip():
                return tries
            why = f"종료 코드 {r.returncode} {(r.stderr or '').strip()[-300:]}"
        except FileNotFoundError as e:  # 기다려도 생기지 않는다
            raise HarnessError(f"설치된 harness가 없습니다: {exe}") from e
        except (OSError, subprocess.TimeoutExpired) as e:
            why = str(e)
        if time.monotonic() + wait > end:
            raise HarnessError(f"설치된 harness가 실행되지 않습니다: {exe}\n{why}")
        time.sleep(wait)


def check(slug):
    """훅이 부를 harness가 도는지 확인한다. 돌지 않으면 세션의 도구가 모두 막힌다."""
    if enabled(slug):
        ready(config.load()["guard_command"])


def prepare(slug, folder):
    """워커의 작업 폴더에 훅을 넣고 도는지 확인한다. 세션을 띄우거나 이어서 일을 맡기기 전에 부른다."""
    if enabled(slug):
        write_hook(folder, config.load()["guard_command"])
        check(slug)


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
            if rules := (data.get("permissions") or {}).get(kind):
                notes.append(f"{file.name}에 {text} 규칙이 있어 훅보다 먼저 적용됩니다: {', '.join(rules)}")
        for e in (data.get("hooks") or {}).get("PreToolUse") or []:
            if not _ours(e):
                notes += [f"{file.name}에 다른 실행 전 훅이 있습니다: {h.get('command')}" for h in e.get("hooks", [])]
    return notes
