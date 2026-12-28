"""기기별 사용자 설정. 레포 밖 ~/.config/agent-harness/ 에 둔다."""
import contextlib
import os
import platform
from pathlib import Path

from harness.store import HarnessError, Refused, SCHEMA, Store, file_lock, read_json, write_json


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


def _value(name):
    return load().get(name)


def machine():
    return _value("machine")


def default_agent():
    return _value("default_agent")


def verify_agent():
    return _value("verify_agent") or default_agent()


def runner_name():
    return _value("runner")


def local_path(slug):
    path = _value("local_paths").get(slug)
    if not path or not Path(path).is_dir():
        raise Refused(f"이 기기의 레포 위치가 없습니다. harness project set {slug} --local-path <경로>")
    return path


# 이 기기에서 띄운 워커. handle과 작업 폴더는 다른 기기에서 쓸 수 없어 상태 폴더에 넣지 않는다.

def workers():
    return (read_json(config_dir() / "workers.json") or {}).get("workers", {})


def set_worker(key, fields):
    with file_lock(config_dir() / "config.lock"):
        rows = workers()
        rows[key] = {**rows.get(key, {}), **fields}
        write_json(config_dir() / "workers.json", {"schema": SCHEMA, "workers": rows})


def drop_worker(key):
    with file_lock(config_dir() / "config.lock"):
        rows = workers()
        if rows.pop(key, None):
            write_json(config_dir() / "workers.json", {"schema": SCHEMA, "workers": rows})
