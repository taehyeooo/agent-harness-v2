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


def ready(repo, number):
    gh("pr", "ready", str(number), "-R", repo)


def merge(repo, number, head):
    """PR의 끝이 head일 때만 병합한다. 그사이 커밋이 올라오면 GitHub이 거절한다."""
    if len(head) != 40:
        raise HarnessError(f"커밋 번호 전체가 필요합니다: {head}")
    gh("pr", "merge", str(number), "-R", repo, "--merge", "--match-head-commit", head)


def current(rows):
    """(묶음, 이름, 결과, 시각)에서 새로 돌아 밀려난 취소만 뺀다. 실패는 뒤에 같은 이름이 통과해도 남긴다."""
    return [(name, result) for key, name, result, at in rows
            if result != "CANCELLED" or not any(k == key and a > at for k, _, _, a in rows)]


def ci(repo, number, head):
    """head에서 돈 CI 검사의 (이름, 결과). 끝나지 않은 것은 결과가 PENDING이다. 검사가 없으면 빈 목록이다."""
    # 검사 목록에는 아직 작업을 만들지 않은 Actions 실행이 없다. 실행 목록을 함께 본다
    found = read_json(gh("api", f"repos/{repo}/actions/runs?head_sha={head}&per_page=100"))
    if found["total_count"] > len(found["workflow_runs"]):
        raise HarnessError("CI 실행이 너무 많아 모두 확인할 수 없습니다.")
    rows = [(("run", r["workflow_id"], r["event"]), r["name"], (r["conclusion"] or "").upper() if r["status"] == "completed" else "PENDING", r["created_at"])
            for r in found["workflow_runs"]]
    info = read_json(gh("pr", "view", str(number), "-R", repo, "--json", "headRefOid,statusCheckRollup"))
    if info["headRefOid"] != head:
        raise HarnessError("CI를 확인하는 사이에 PR의 커밋이 바뀌었습니다.")
    for c in info["statusCheckRollup"] or []:
        if "context" in c:  # 예전 방식의 커밋 상태
            rows.append((("status", c["context"]), c["context"], (c["state"] or "").upper(), c.get("startedAt") or ""))
        else:
            group = c.get("workflowName") or ""
            rows.append((("check", group, c["name"]), f"{group} / {c['name']}" if group else c["name"],
                         (c["conclusion"] or "").upper() if c["status"] == "COMPLETED" else "PENDING", c.get("startedAt") or ""))
    return current(rows)


def has_workflows(repo):
    """켜져 있는 Actions 워크플로가 있나. GitHub이 스스로 만든 것은 빼고 본다."""
    found = read_json(gh("api", f"repos/{repo}/actions/workflows?per_page=100"))
    return any(w["state"] == "active" and not w["path"].startswith("dynamic/") for w in found["workflows"])


def pull_files(repo, number):
    """바뀐 파일 전부. GitHub은 3000개까지만 알려 주므로 그만큼이면 판정하지 않는다."""
    files = []
    for page in range(1, 31):
        rows = read_json(gh("api", f"repos/{repo}/pulls/{number}/files?per_page=100&page={page}"))
        files += rows
        if len(rows) < 100:
            return files
    raise HarnessError("바뀐 파일이 너무 많아 위험도를 계산할 수 없습니다. PR을 나누세요.")
