"""GitHub 조회. gh 명령을 부르는 코드는 이 파일에 둔다."""
import json
import shutil
import subprocess

from harness.store import HarnessError

PR_FIELDS = "number,state,headRefName,baseRefName,headRefOid,mergedAt,labels,title,isCrossRepository,isDraft"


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
        raise HarnessError(f"GitHub 명령이 실패했습니다: {r.stderr.strip()}")
    return r.stdout


def read_json(text):
    try:
        return json.loads(text)
    except ValueError:
        raise HarnessError("GitHub의 답을 읽지 못했습니다.") from None


def pull_request(repo, number):
    return read_json(gh("pr", "view", str(number), "-R", repo, "--json", PR_FIELDS))


def merge(repo, number, head, draft=False):
    """PR의 끝이 head일 때만 병합한다. 그사이 커밋이 올라오면 GitHub이 거절한다."""
    if len(head) != 40:
        raise HarnessError(f"커밋 번호 전체가 필요합니다: {head}")
    if draft:
        gh("pr", "ready", str(number), "-R", repo)
    try:
        gh("pr", "merge", str(number), "-R", repo, "--merge", "--match-head-commit", head)
    except HarnessError as e:
        raise HarnessError(f"{e}" + (f"\nPR #{number}은 초안에서 준비 상태로 바뀐 채 열려 있습니다." if draft else "")) from None


def pull_files(repo, number):
    """바뀐 파일 전부. GitHub은 3000개까지만 알려 주므로 그만큼이면 판정하지 않는다."""
    files = []
    for page in range(1, 31):
        rows = read_json(gh("api", f"repos/{repo}/pulls/{number}/files?per_page=100&page={page}"))
        files += rows
        if len(rows) < 100:
            return files
    raise HarnessError("바뀐 파일이 너무 많아 위험도를 계산할 수 없습니다. PR을 나누세요.")
