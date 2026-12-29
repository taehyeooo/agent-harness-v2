"""이 기기의 도구와 상태 폴더 점검."""
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness import config, guard_hook, merge
from harness.store import HarnessError

MIN_CLAUDE = (2, 1, 295)  # 훅의 onFailure 설정이 생긴 버전


def run(*args):
    """(종료 코드, 출력). 프로그램이 없거나 답이 없으면 코드가 None이다."""
    exe = shutil.which(args[0])
    if not exe:
        return None, ""
    try:
        r = subprocess.run([exe, *args[1:]], capture_output=True, encoding="utf-8", errors="replace",
                           timeout=15, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return r.returncode, r.stdout.strip()


def version_of(text):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, m.groups())) if m else None


def check_claude(run=run):
    code, out = run("claude", "--version")
    version = version_of(out)
    if code != 0 or not version:
        return "warn", "Claude Code를 찾지 못했습니다."
    if version < MIN_CLAUDE:
        return "fail", "Claude Code 2.1.295 이상이 필요합니다. 그보다 낮으면 실행 전 검사가 고장 났을 때 도구가 그대로 실행됩니다."
    return "ok", ".".join(map(str, version))


def check_tool(name, level):
    code, out = run(name, "--version")
    return ("ok", out.splitlines()[0] if out else "있음") if code == 0 else (level, f"{name}을 찾지 못했습니다.")


def check_gh():
    # 출력에는 계정 정보가 있어 종료 코드만 쓴다
    code, _ = run("gh", "auth", "status")
    if code is None:
        return "fail", "GitHub CLI를 찾지 못했거나 답이 없습니다."
    return ("ok", "로그인됨") if code == 0 else ("fail", "GitHub 로그인이 필요합니다. gh auth login을 실행하세요.")


def check_remote(url, run=run):
    if not url:
        return "warn", "원격이 없어 이 기기에만 저장됩니다."
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if not m:
        return "warn", "GitHub 주소가 아니라 공개 여부를 확인하지 못했습니다."
    code, out = run("gh", "repo", "view", m[1], "--json", "visibility", "--jq", ".visibility")
    if code != 0:
        return "warn", "공개 여부를 확인하지 못했습니다."
    if out.upper() == "PUBLIC":
        return "fail", "상태 레포가 공개돼 있습니다. 바로 비공개로 바꾸세요."
    return "ok", "비공개"


def check_state():
    """[(이름, 결과, 설명)]"""
    try:
        store = config.open_store()
        trouble, remote = store.trouble(), store.remote()
    except (HarnessError, OSError) as e:
        return [("상태 폴더", "fail", str(e))]
    return [("상태 폴더", *(("warn", trouble) if trouble else ("ok", "정상"))), ("상태 레포", *check_remote(remote))]


def check_guard():
    on = config.load().get("guard_projects", [])
    if not on:
        return "ok", "켜진 프로젝트가 없습니다."
    log = config.config_dir() / "log"
    if log.exists() and not (log.is_dir() and os.access(log, os.W_OK)):
        return "warn", f"기록을 쓸 수 없습니다. 검사는 동작합니다: {log}"
    exe = config.load().get("guard_command", "")
    if not Path(exe).is_file():
        return "fail", "설치된 harness가 없어져 모든 도구 호출이 막힙니다. 다시 설치하거나 harness guard uninstall로 끄세요."
    try:
        guard_hook.ready(exe, seconds=0)
    except HarnessError as e:
        return "fail", f"훅이 부를 harness가 실행되지 않아 모든 도구 호출이 막힙니다. 방금 설치했으면 몇 초 뒤 다시 확인하세요. {e}"
    if lost := [f for slug in on for f in guard_hook.missing(slug)]:
        return "fail", "켜 두었는데 훅이 없는 폴더가 있습니다. harness guard install로 다시 넣으세요: " + ", ".join(lost)
    if broken := guard_hook.all_projects(config.load()["state_dir"])[1]:
        return "warn", f"project.json을 읽지 못해, 다른 폴더에서 이 프로젝트를 향한 명령을 등록한 규칙으로 보지 못합니다: {', '.join(broken)}"
    merges = [slug for slug in on if merge.mode(slug)]
    return "ok", ", ".join(on) + (f". 매니저의 병합을 켠 곳: {', '.join(merges)}" if merges else "")


def check_all():
    jobs = [("git", check_tool, "git", "fail"), ("GitHub CLI", check_gh), ("Claude Code", check_claude),
            ("Orca", check_tool, "orca", "warn")]
    with ThreadPoolExecutor() as pool:
        futures = [(name, pool.submit(fn, *args)) for name, fn, *args in jobs]
        state = pool.submit(check_state)
        return [(name, *f.result()) for name, f in futures] + [("실행 전 검사", *check_guard())] + state.result()
