"""워커 실행기. 나머지 코드는 어떤 도구가 워커를 띄우는지 모른다."""
import os

from harness.store import HarnessError


def get(name=None):
    name = os.environ.get("AGENT_HARNESS_RUNNER") or name or "orca"
    if name == "orca":
        from harness.runners.orca import OrcaRunner
        return OrcaRunner()
    if name == "fake":
        from harness.runners.fake import FakeRunner
        return FakeRunner()
    raise HarnessError(f"모르는 실행기입니다: {name}")
