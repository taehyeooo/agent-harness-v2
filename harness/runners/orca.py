"""Orca 실행기. orca 명령을 부르는 코드는 이 파일에만 둔다."""
import json
import shutil
import subprocess
import time

from harness.runners.base import Runner
from harness.store import HarnessError

ENDED = {"succeeded": "finished", "failed": "failed", "stopped": "failed", "abandoned": "failed"}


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
        if data["ok"]:
            return data["result"]
        message = data["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = "응답을 읽을 수 없습니다."
    raise HarnessError(f"Orca 명령이 실패했습니다: {args[0]} {args[1]}: {message}")


class OrcaRunner(Runner):
    name = "orca"

    def __init__(self, call=orca):
        self.call = call

    def prepare(self, repo, name, branch, base):
        r = self.call("worktree", "create", "--repo", f"path:{repo}", "--name", name, "--branch", branch,
                      "--base-branch", base, "--no-parent", "--setup", "inherit")
        try:
            return r["worktree"]["path"]
        except (KeyError, TypeError):
            raise HarnessError("Orca가 작업 폴더 경로를 돌려주지 않았습니다.") from None

    def start(self, path, brief, title, agent):
        r = self.call("orchestration", "worker-start", "--environment", "local", "--spec-file", str(brief),
                      "--task-title", title, "--agent", agent, "--worktree", f"path:{path}")
        if not r.get("dispatchId") or r.get("failedStage"):
            raise HarnessError(f"워커를 시작하지 못했습니다: {r.get('failedStage') or '번호가 없습니다'}")
        return r["dispatchId"]

    def status(self, handle):
        try:
            r = self.call("orchestration", "worker-show", "--dispatch", handle)
        except HarnessError:
            return "unknown"
        return ENDED.get(r.get("state")) or ("working" if r.get("liveness") == "live" else "unknown")

    def stop(self, handle):
        try:
            r = self.call("orchestration", "worker-stop", "--dispatch", handle)
        except HarnessError:
            return False
        return r.get("state") in ENDED

    def send(self, handle, title, body_file):
        r = self.call("orchestration", "send", "--to", f"dispatch:{handle}", "--subject", title,
                      "--body-file", str(body_file))
        return _new_dispatch(r) or handle

    def find(self, path):
        for w in self.call("orchestration", "worker-list", "--environment", "local", "--limit", "100").get("workers", []):
            if str(w.get("workspace", "")).endswith(f"::{path}") and w.get("state") not in ENDED:
                return w["dispatchId"]
        return None

    def remove(self, repo, path):
        # 세션이 막 끝났으면 Orca가 아직 살아 있다고 볼 수 있다. 강제로 지우지 않고 조금 뒤 다시 한다.
        for wait in (2, 5, None):
            try:
                return self.call("worktree", "rm", "--worktree", f"path:{path}", "--delete-branch")
            except HarnessError:
                if wait is None:
                    raise
                time.sleep(wait)


def _new_dispatch(receipt):
    """끝난 워커에 보내면 새 번호로 이어진다. 영수증에서 그 번호를 찾는다."""
    for part in (receipt, receipt.get("followUp"), receipt.get("follow_up")):
        if isinstance(part, dict) and part.get("dispatchId"):
            return part["dispatchId"]
    return None
