"""기기별 사용자 설정. 레포 밖 ~/.config/agent-harness/ 에 둔다."""
import contextlib
import os
import platform
from pathlib import Path

from harness.store import HarnessError, SCHEMA, Store, file_lock, read_json, write_json


def config_dir():
    return Path(os.environ.get("AGENT_HARNESS_HOME") or Path.home() / ".config" / "agent-harness")


def defaults():
    return {"schema": SCHEMA, "state_dir": None, "machine": platform.node() or "unknown",
            "default_agent": "claude", "local_paths": {}}


def load():
    return {**defaults(), **(read_json(config_dir() / "config.json") or {})}


@contextlib.contextmanager
def edit():
    """설정을 고친다. 오류가 나면 저장하지 않는다."""
    with file_lock(config_dir() / "config.lock"):
        data = load()
        yield data
        write_json(config_dir() / "config.json", data)


def open_store():
    data = load()
    if not data["state_dir"]:
        raise HarnessError("아직 준비하지 않았습니다. harness init --state-dir <경로>를 먼저 실행하세요.")
    return Store(data["state_dir"])
