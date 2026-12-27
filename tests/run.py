"""테스트 클래스마다 프로세스를 나눠 동시에 돌린다. python tests/run.py"""
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def classes():
    for f in sorted((ROOT / "tests").glob("test_*.py")):
        for name in re.findall(r"^class (\w+Test)\(", f.read_text(encoding="utf-8"), re.M):
            yield f"tests.{f.stem}.{name}"


def run(name):
    r = subprocess.run([sys.executable, "-m", "unittest", name], cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace")
    count = re.search(r"Ran (\d+)", r.stderr)
    return name, r.returncode, int(count[1]) if count else 0, r.stderr


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    with ThreadPoolExecutor(min(8, (os.cpu_count() or 2) * 2)) as pool:
        rows = list(pool.map(run, classes()))
    for name, code, _, text in rows:
        if code:
            print(f"== {name}\n{text}")
    failed = sum(bool(code) for _, code, _, _ in rows)
    print(f"테스트 {sum(n for _, _, n, _ in rows)}개, 실패한 묶음 {failed}개")
    return int(bool(failed) or not rows)


if __name__ == "__main__":
    sys.exit(main())
