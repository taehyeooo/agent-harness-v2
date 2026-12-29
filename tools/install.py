"""이 폴더의 하네스를 pipx로 설치하고, 실제로 실행될 때까지 확인한다. 이유는 docs/design.md의 설치 절에 있다."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.guard_hook import ready  # noqa: E402
from harness.store import HarnessError  # noqa: E402


def pipx():
    return ["pipx"] if shutil.which("pipx") else [sys.executable, "-m", "pipx"]


def executables(run=subprocess.run):
    """사람과 에이전트가 부르는 파일과 훅이 부르는 파일. 윈도우에서는 서로 다른 파일이다."""
    def ask(name):
        return Path(run([*pipx(), "environment", "--value", name], capture_output=True, encoding="utf-8", check=True).stdout.strip())
    name, scripts = ("harness.exe", "Scripts") if os.name == "nt" else ("harness", "bin")
    return [ask("PIPX_BIN_DIR") / name, ask("PIPX_LOCAL_VENVS") / "agent-harness" / scripts / name]


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    if subprocess.run([*pipx(), "install", "--force", str(ROOT)]).returncode:
        print("설치하지 못했습니다. 다른 세션이 harness를 쓰고 있으면 끝난 뒤 다시 실행하세요.", file=sys.stderr)
        return 1
    try:
        for exe in executables():
            tries = ready(exe)
            print(f"실행을 확인했습니다: {exe}" + (f" ({tries}번째에 성공)" if tries > 1 else ""))
    except (HarnessError, OSError, subprocess.CalledProcessError) as e:
        print(f"설치했지만 실행을 확인하지 못했습니다. 워커를 시작하지 마세요.\n{e}", file=sys.stderr)
        return 1
    print("설치를 마쳤습니다. 이제 워커를 시작해도 됩니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
