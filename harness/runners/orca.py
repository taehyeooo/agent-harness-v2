"""Orca 실행기. orca 명령을 부르는 코드는 이 파일에만 둔다."""
import json
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness.runners.base import Runner
from harness.store import HarnessError, run_git

ENDED = {"succeeded": "finished", "failed": "failed", "stopped": "failed", "abandoned": "failed"}
REMOTE_SECONDS = 600
KEEP = re.compile(r"emulator|에뮬|server|서버", re.I)


def idle(terminal, path):
    """셸이 그 폴더에서 다음 명령을 기다리기만 하는 터미널인지. 확실하지 않으면 거짓이다.

    프롬프트가 폴더 이름으로 끝나야 한다. 진행률, 입력을 기다리는 프로그램, ssh나 도커 안의 셸을 빈 셸로 보지 않는다.
    """
    names = {terminal.get("title") or "", terminal.get("paneTitle") or ""} - {Path(path).name}  # 폴더 이름은 Orca가 붙인 제목이다
    if terminal.get("agentIdentity") or any(map(KEEP.search, names)):
        return False
    lines = [line.strip() for line in (terminal.get("preview") or "").splitlines() if line.strip()]
    if any(re.match(r"\[\d+\]", line) for line in lines):  # 뒤에서 도는 작업이 있다
        return False
    name = re.escape(Path(path).name)
    prompt = re.compile(rf"(PS )?[A-Za-z]:[\\/]([^<>|]*[\\/])?{name}>|(.{{0,200}}[ /])?{name} ?[%$#❯➜]")
    return bool(lines) and any(prompt.fullmatch("".join(lines[-n:])) for n in (1, 2))  # 긴 경로는 두 줄로 꺾인다


def orca(*args):
    exe = shutil.which("orca")
    if not exe:
        raise HarnessError("Orca를 찾지 못했습니다.")
    try:
        r = subprocess.run([exe, *args, "--json"], capture_output=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=300)
    except subprocess.TimeoutExpired:
        raise HarnessError(f"Orca가 답하지 않습니다: {args[0]} {args[1]}") from None
    try:
        data = json.loads(r.stdout)
        if data["ok"] and isinstance(data["result"], dict):
            return data["result"]
        message = data["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = "응답을 읽을 수 없습니다."
    raise HarnessError(f"Orca 명령이 실패했습니다: {args[0]} {args[1]}: {message}")


class OrcaRunner(Runner):
    name = "orca"

    def __init__(self, call=orca, wait=2):
        self.call, self.wait = call, wait

    def prepare(self, repo, name, branch, base):
        r = self.call("worktree", "create", "--repo", f"path:{repo}", "--name", name, "--branch", branch,
                      "--base-branch", base, "--no-parent", "--setup", "inherit")
        try:
            path = r["worktree"]["path"]
        except (KeyError, TypeError):
            raise HarnessError("Orca가 작업 폴더 경로를 돌려주지 않았습니다.") from None
        # 이미 있는 브랜치면 Orca는 번호를 붙인 새 브랜치를 만든다. 원래 브랜치로 바꾼다.
        actual = run_git(path, "branch", "--show-current").stdout.strip()
        if actual != branch:
            try:
                run_git(path, "switch", "-q", branch)
            except HarnessError:
                self.remove(repo, path)  # 방금 만든 빈 폴더다. 남기면 아무도 모르는 폴더가 된다
                run_git(repo, "branch", "-D", actual, check=False)
                raise
            run_git(repo, "branch", "-D", actual)
        return path

    def start(self, path, brief, title, agent):
        r = self.call("orchestration", "worker-start", "--environment", "local", "--spec-file", str(brief),
                      "--task-title", title, "--agent", agent, "--worktree", f"path:{path}")
        if not r.get("dispatchId") or r.get("failedStage"):
            if r.get("dispatchId"):
                self.stop(r["dispatchId"])
            raise HarnessError(f"워커를 시작하지 못했습니다: {r.get('failedStage') or '번호가 없습니다'}")
        return r["dispatchId"]

    def status(self, handle):
        try:
            r = self.call("orchestration", "worker-show", "--dispatch", handle)
        except HarnessError:
            return "unknown"
        return ENDED.get(r.get("state")) or ("working" if r.get("liveness") == "live" else "unknown")

    def stop(self, handle):
        """일이 끝난 것과 세션이 닫힌 것은 다르다. 세션이 닫힌 것까지 확인한다."""
        try:
            r = self.call("orchestration", "worker-stop", "--dispatch", handle)
            if r.get("alreadySettled"):
                self.call("orchestration", "worker-release", "--dispatch", handle)
            for left in (3, 2, 1, 0):
                r = self.call("orchestration", "worker-show", "--dispatch", handle)
                if r.get("state") in ENDED and r.get("liveness") == "exited":
                    return True
                if left:
                    time.sleep(self.wait)
        except HarnessError:
            pass
        return False

    def send(self, handle, title, body_file):
        r = self.call("orchestration", "send", "--to", f"dispatch:{handle}", "--subject", title,
                      "--body-file", str(body_file))
        return _new_dispatch(r) or handle

    def find(self, path):
        more = ()
        while True:
            r = self.call("orchestration", "worker-list", "--environment", "local", "--limit", "100", *more)
            for w in r.get("workers", []):
                if str(w.get("workspace", "")).endswith(f"::{path}") and w.get("liveness") != "exited":
                    return w["dispatchId"]
            if not r.get("nextCursor"):
                return None
            more = ("--cursor", r["nextCursor"])

    def close_idle(self, path):
        for left in (2, 1, 0):  # 막 끝난 세션은 조금 늦게 사라진다
            busy = []
            for t in self.call("terminal", "list", "--environment", "local", "--worktree", f"path:{path}", "--limit", "100")["terminals"]:
                if not t.get("connected"):
                    continue
                if idle(t, path):
                    self.call("terminal", "close", "--environment", "local", "--terminal", t["handle"])
                else:
                    busy.append(t.get("title") or t["handle"])
            if not busy or not left:
                return busy
            time.sleep(self.wait)

    def remote(self, machine, repos, commands):
        at = ("--environment", machine)
        env = next((e for e in self.call("environment", "list").get("environments", []) if e.get("name") == machine), None)
        if not env:
            raise HarnessError("Orca에 같은 이름으로 연결된 기기가 없습니다.")
        wanted = {f"github.com/{r}".casefold() for r in repos}
        repo = next((r for r in self.call("repo", "list", *at).get("repos", []) if ((r.get("gitRemoteIdentity") or {}).get("canonicalKey") or "").casefold() in wanted), None)
        if not repo:
            raise HarnessError("그 기기의 Orca에 이 레포가 없습니다.")
        shell = ("--shell", "powershell.exe") if env.get("hostPlatform") == "win32" else ()
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # 기다리다 꺼져도 아래에서 터미널을 닫는다
        made = self.call("terminal", "create", *at, "--worktree", f"path:{repo['path']}", "--title", "harness 정리", *shell)["terminal"]["handle"]
        try:
            time.sleep(self.wait * 2)  # 셸이 뜰 때까지
            # 친 명령도 화면에 보이므로 끝 표시는 실행해야 이어지는 글로 적는다
            self.call("terminal", "send", *at, "--terminal", made, "--enter", "--text", "; ".join([*commands, 'echo HARNESS"-END"']))
            end = time.monotonic() + REMOTE_SECONDS
            while time.monotonic() < end:
                text = "".join(line.strip() for line in self.call("terminal", "read", *at, "--terminal", made, "--limit", "1000")["terminal"]["tail"])
                if "HARNESS-END" in text:
                    return text
                time.sleep(self.wait)
            raise HarnessError("제시간에 끝나지 않았습니다.")
        finally:
            try:
                self.call("terminal", "close", *at, "--terminal", made)
            except HarnessError:
                print(f"참고: {machine} 기기의 'harness 정리' 터미널을 닫지 못했습니다. 직접 닫으세요.", file=sys.stderr)

    def remove(self, repo, path):
        # 세션이 막 끝났으면 Orca가 아직 살아 있다고 볼 수 있다. 강제로 지우지 않고 조금 뒤 다시 한다.
        for left in (2, 1, 0):
            try:
                self.call("worktree", "rm", "--worktree", f"path:{path}")  # 브랜치는 남긴다
                return
            except HarnessError:
                if not left:
                    raise
                time.sleep(self.wait)


def _new_dispatch(receipt):
    """끝난 워커에 보내면 새 번호로 이어진다. 영수증에서 그 번호를 찾는다."""
    for part in (receipt, receipt.get("followUp"), receipt.get("follow_up")):
        if isinstance(part, dict) and part.get("dispatchId"):
            return part["dispatchId"]
    return None
