"""GitHub 조회. gh 명령을 부르는 코드는 이 파일에 둔다."""
import json
import shutil
import subprocess

from harness.store import HarnessError

PR_FIELDS = "number,state,headRefName,baseRefName,headRefOid,mergedAt,labels"


def gh(*args):
    exe = shutil.which("gh")
    if not exe:
        raise HarnessError("GitHub CLI를 찾지 못했습니다.")
    try:
        r = subprocess.run([exe, *args], capture_output=True, encoding="utf-8", errors="replace",
                           stdin=subprocess.DEVNULL, timeout=60)
    except subprocess.TimeoutExpired:
        raise HarnessError("GitHub이 답하지 않습니다.") from None
    if r.returncode:
        raise HarnessError(f"GitHub 조회가 실패했습니다: {r.stderr.strip()}")
    return r.stdout


def pull_request(repo, number):
    return json.loads(gh("pr", "view", str(number), "-R", repo, "--json", PR_FIELDS))
