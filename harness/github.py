"""GitHub 조회. gh 명령을 부르는 코드는 이 파일에 둔다."""
import json
import re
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


def merge(repo, number, head, body):
    """PR의 끝이 head일 때만 병합한다. 그사이 커밋이 올라오면 GitHub이 거절한다. body는 병합 커밋의 본문이고 제목은 GitHub이 정한다."""
    if len(head) != 40:
        raise HarnessError(f"커밋 번호 전체가 필요합니다: {head}")
    gh("pr", "merge", str(number), "-R", repo, "--merge", "--match-head-commit", head, "--body", body)


BRANCH = """query($owner: String!, $name: String!, $branch: String!, $ref: String!) { repository(owner: $owner, name: $name) {
  id defaultBranchRef { name } ref(qualifiedName: $ref) { target { oid } }
  stacked: pullRequests(states: OPEN, baseRefName: $branch, first: 1) { nodes { number } }
  other: pullRequests(states: OPEN, headRefName: $branch, first: 1) { nodes { number } } } }"""
DELETE = """mutation($repo: ID!, $ref: GitRefname!, $head: GitObjectID!) {
  updateRefs(input: {repositoryId: $repo, refUpdates: [{name: $ref, beforeOid: $head, afterOid: "0000000000000000000000000000000000000000"}]}) { clientMutationId } }"""


def delete_branch(repo, branch, head):
    """브랜치의 끝이 head일 때만 지운다. 지우지 않고 둔 까닭을 돌려준다. 지웠거나 이미 없으면 빈 글이다."""
    (owner, name), ref = repo.split("/"), f"refs/heads/{branch}"
    look = lambda: read_json(gh("api", "graphql", "-f", f"query={BRANCH}", "-f", f"owner={owner}", "-f", f"name={name}", "-f", f"branch={branch}",
                                "-f", f"ref={ref}"))["data"]["repository"]
    found = look()
    if not found["ref"]:
        return ""
    if (found["defaultBranchRef"] or {}).get("name") == branch:
        return "레포의 기본 브랜치입니다."
    if using := found["stacked"]["nodes"] + found["other"]["nodes"]:  # 지우면 그 PR이 닫힐 수 있다
        return f"열린 PR #{using[0]['number']}이 이 브랜치를 쓰고 있습니다."
    if found["ref"]["target"]["oid"] != head:
        return "병합한 뒤에 올라온 커밋이 있습니다."
    try:
        gh("api", "graphql", "-f", f"query={DELETE}", "-f", f"repo={found['id']}", "-f", f"ref={ref}", "-f", f"head={head}")
    except HarnessError:
        if look()["ref"]:  # GitHub의 자동 삭제가 먼저 지웠으면 실패가 아니다
            raise
    return ""


def current(rows):
    """(묶음, 이름, 결과, 순서)에서 같은 검사가 새로 돌아 밀려난 것을 뺀다. 새 실행이 건너뛰기만 했으면 옛 결과를 남긴다."""
    return [(name, result) for key, name, result, at in rows
            if not any(k == key and a > at and r not in ("SKIPPED", "NEUTRAL") for k, _, r, a in rows)]


def ci(repo, number, head):
    """head에서 돈 CI 검사의 (이름, 결과) 목록과, 그중 성공한 Actions 실행이 있는지. 끝나지 않은 것은 결과가 PENDING이다."""
    # 검사 목록에는 아직 작업을 만들지 않은 Actions 실행이 없다. 실행 목록을 함께 본다
    found = read_json(gh("api", f"repos/{repo}/actions/runs?head_sha={head}&per_page=100"))
    if found["total_count"] > len(found["workflow_runs"]):
        raise HarnessError("CI 실행이 너무 많아 모두 확인할 수 없습니다.")
    # 시각은 초 단위라 같을 수 있다. 번호로 앞뒤를 가른다
    rows = [(("run", r["workflow_id"], r["event"]), r["name"], (r["conclusion"] or "").upper() if r["status"] == "completed" else "PENDING",
             (r["created_at"], r["id"])) for r in found["workflow_runs"]]
    ran = any(r["conclusion"] == "success" and not r["path"].startswith("dynamic/") for r in found["workflow_runs"])
    info = read_json(gh("pr", "view", str(number), "-R", repo, "--json", "headRefOid,statusCheckRollup"))
    if info["headRefOid"] != head:
        raise HarnessError("CI를 확인하는 사이에 PR의 커밋이 바뀌었습니다.")
    for i, c in enumerate(info["statusCheckRollup"] or []):
        if "context" in c:  # 예전 방식의 커밋 상태
            rows.append((("status", i), c["context"], (c["state"] or "").upper(), ()))
            continue
        group, job = c.get("workflowName"), re.search(r"/job/(\d+)", c.get("detailsUrl") or "")
        # 다른 앱이 올린 검사는 이름이 같아도 같은 검사인지 알 수 없어 모두 본다
        rows.append((("check", group, c["name"]) if group else ("check", i), f"{group} / {c['name']}" if group else c["name"],
                     (c["conclusion"] or "").upper() if c["status"] == "COMPLETED" else "PENDING", (c.get("startedAt") or "", int(job[1]) if job else 0)))
    return current(rows), ran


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
