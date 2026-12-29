"""테스트용 실행기. 진짜 git 작업 폴더를 만들지만 세션은 띄우지 않는다."""
import json
import uuid
from pathlib import Path

from harness import config
from harness.runners.base import Runner
from harness.store import HarnessError, run_git


class FakeRunner(Runner):
    name = "fake"

    def _dir(self):
        d = config.config_dir() / "fake"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _load(self, handle):
        f = self._dir() / f"{handle}.json"
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None

    def set_status(self, handle, status, **more):
        data = {**(self._load(handle) or {"sent": []}), "status": status, **more}
        (self._dir() / f"{handle}.json").write_text(json.dumps(data), encoding="utf-8")

    def prepare(self, repo, name, branch, base):
        path = Path(repo).parent / "worktrees" / name
        exists = not run_git(repo, "rev-parse", "-q", "--verify", f"refs/heads/{branch}", check=False).returncode
        run_git(repo, "worktree", "add", "-q", *([str(path), branch] if exists else ["-b", branch, str(path), base]))
        return str(path)

    def start(self, path, brief, title, agent):
        handle = f"fake-{uuid.uuid4().hex[:8]}"
        self.set_status(handle, "working", path=str(path), agent=agent)
        return handle

    def status(self, handle):
        data = self._load(handle)
        return data["status"] if data else "unknown"

    def stop(self, handle):
        if self.status(handle) not in ("finished", "failed"):
            self.set_status(handle, "failed")
        return True

    def send(self, handle, title, body_file):
        text = Path(body_file).read_text(encoding="utf-8")
        self.set_status(handle, "working", sent=[*self._load(handle)["sent"], text])
        return handle

    def find(self, path):
        for f in self._dir().glob("*.json"):
            data = self._load(f.stem)
            if data.get("path") == str(path) and data["status"] == "working":
                return f.stem
        return None

    def close_idle(self, path):
        f = self._dir() / "busy"
        return f.read_text(encoding="utf-8").split() if f.exists() else []

    def remote(self, machine, repos, commands):
        raise HarnessError("연결된 기기가 아닙니다.")

    def remove(self, repo, path):
        if run_git(path, "status", "--porcelain").stdout.strip():
            raise HarnessError("커밋하지 않은 변경이 있습니다.")
        run_git(repo, "worktree", "remove", str(path))
