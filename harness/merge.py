"""매니저의 병합. 사용자가 이 기기의 설정에서 켠 프로젝트에서만, 검증이 판정한 커밋 그대로 병합한다."""
import sys
import time
from datetime import datetime

from harness import config, github, guard_hook, projects, risk, tasks
from harness.risk import MARKS, worst
from harness.store import HarnessError, Refused

RED = "red"  # 확인 창에서 🔴임을 보고 승인한 허가
CI_PASSED = ("SUCCESS", "SKIPPED", "NEUTRAL")  # GitHub 필수 검사와 같은 기준이다
CI_WAITING = ("PENDING", "EXPECTED")
KEEP = {"main", "master", "develop", "dev", "stage", "staging", "prod", "production", "qa", "next", "release", "releases"}  # 병합한 뒤에도 계속 쓰는 브랜치 이름
SETTLE = 15  # 초안을 푼 뒤 새로 도는 CI가 GitHub에 나타날 때까지 기다리는 초
AUTO, ASK = "auto", "ask"  # ask는 병합이 곧 운영 배포인 레포다. 실행 전 검사가 병합마다 묻는다


def mode(slug):
    """켜져 있으면 auto나 ask. 실행 전 검사가 꺼진 프로젝트는 워커를 막지 못하므로 꺼진 것으로 본다."""
    found = guard_hook.merge_modes().get(slug, {}).get("mode")
    return found if found in (AUTO, ASK) and guard_hook.enabled(slug) else None


def target(project):
    """켤 때와 병합할 때 같아야 하는 것. 이름만 같고 가리키는 곳이 바뀌면 사용자가 켠 것이 아니다."""
    return {"repo": project["repo"], "base_branch": project["base_branch"], "state_dir": str(config.load()["state_dir"])}


def allow(store, slug, deploys):
    project = projects.get(store, slug)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Refused("매니저의 병합은 사용자가 터미널 창에서 직접 켭니다. 에이전트 세션 안에서는, 앞에 !를 붙여도 켤 수 없습니다.")
    if not guard_hook.enabled(slug):
        raise Refused(f"실행 전 검사가 켜진 프로젝트에서만 켤 수 있습니다. 먼저 harness guard install {slug}")
    with config.edit() as c:
        c["merge_projects"] = {**guard_hook.merge_modes(), slug: {"mode": ASK if deploys else AUTO, **target(project)}}


def block(slug):
    with config.edit() as c:
        c["merge_projects"] = {k: v for k, v in guard_hook.merge_modes().items() if k != slug}


def refusal(task):
    """판정만 보고 매니저가 병합할 수 없는 까닭. 없으면 빈 글이다."""
    v = task["verdict"]
    if task["kind"] != "change" or not task["pr"]:
        return "병합할 PR이 없는 작업입니다."
    if task["status"] != "passed" or not v:
        return f"검증을 통과한 작업이 아닙니다: {task['status']}"
    if v["grade"] not in MARKS:
        return f"판정이 {v['grade']}입니다."
    if v["accepted_skips"]:
        return f"확인하지 못한 검사가 있습니다: {', '.join(v['accepted_skips'])}"
    if not v["head"]:
        return "판정한 커밋이 기록에 없습니다."
    return ""


def label(verdict):
    return f"{MARKS[verdict['grade']]} {verdict['risk']['score']}점"


def question(slug, tid):
    """🔴 PR의 병합이면 확인 창에 띄울 한 줄. 아니면 빈 글이고, 병합할 수 없는 작업은 묻지 않고 병합 명령이 거절한다."""
    try:
        task = tasks.get(config.open_store(), slug, tid)
        if not mode(slug) or refusal(task) or task["verdict"]["grade"] != RED:
            return ""
        v = task["verdict"]
        why = [f"{name} 🔴" for name, grade in (("검증 지적", (v["review"] or {}).get("grade")), ("서비스 레포 Actions 등급", v["actions_grade"])) if grade == RED]
        why = " ".join(", ".join(why + [text for _, text in v["risk"]["reasons"]]).split())
        why = "".join(c for c in why if c.isprintable())  # 파일 이름의 제어 문자가 창의 글을 바꾸지 않게 한다
        return f"{slug} PR #{task['pr']} 병합, 판정 {label(v)}, 커밋 {v['head'][:7]}. 🔴인 이유: {why if len(why) <= 300 else why[:300] + '…'}."
    except (HarnessError, KeyError, TypeError):  # 모양이 다른 기록은 허가를 받지 못해 병합 명령이 거절한다
        return ""


def record(slug, task, result):
    """실행 전 검사 기록에 병합 결과를 남긴다. 검사는 명령이 실행되기 전에 적으므로 PR과 판정을 모른다."""
    v = task["verdict"]
    guard_hook.record({"at": datetime.now().astimezone().isoformat(timespec="seconds"), "who": "manager", "project": slug, "tool": "harness", "verdict": result,
                       "rule": None, "text": f"{task['id']} PR #{task['pr']} {label(v)}", "task": task["id"], "pr": task["pr"], "grade": v["grade"],
                       "score": v["risk"]["score"], "head": v["head"]})


def settle():
    time.sleep(SETTLE)


def ci_refusal(repo, number, head):
    """CI 때문에 병합할 수 없는 까닭. 없으면 빈 글이다."""
    found, ran = github.ci(repo, number, head)
    names = lambda rows: ", ".join(dict.fromkeys(name for name, _ in rows))
    if failed := [r for r in found if r[1] not in CI_PASSED + CI_WAITING]:
        return f"통과하지 못한 CI 검사가 있습니다: {names(failed)}"
    if waiting := [r for r in found if r[1] in CI_WAITING]:
        return f"CI 검사가 아직 끝나지 않았습니다: {names(waiting)}. 끝난 뒤 같은 명령을 다시 부르세요."
    if not ran and github.has_workflows(repo):
        return "레포에 켜진 워크플로가 있는데 이 커밋에서 성공한 Actions 실행이 없습니다. 아직 시작하지 않았으면 끝난 뒤 다시 부르세요. 초안을 풀어야 도는 CI면 초안을 푼 뒤 다시 부르세요. 이 PR에서 돌지 않는 CI면 사용자가 병합합니다."
    return ""


def check(slug, tid, project, task):
    """지금 GitHub의 PR이 병합할 수 있는 상태인지 보고 PR을 돌려준다."""
    info, v = github.pull_request(project["repo"], task["pr"]), task["verdict"]
    if info["state"] != "OPEN":
        raise Refused(f"열린 PR이 아닙니다: {info['state']}. 이미 병합했으면 harness task done {slug} {tid}")
    tasks.check_pr(project, task, info)
    if info["headRefOid"] != v["head"]:
        raise Refused(f"판정 뒤 커밋이 바뀌었습니다. 판정 {v['head'][:7]}, 지금 {info['headRefOid'][:7]}. harness task done {slug} {tid}로 되돌린 뒤 다시 검증하세요.")
    if worst(risk.label_grade(info["labels"])) == RED != v["grade"]:  # 확인 창에는 판정의 등급만 나온다
        raise Refused("판정한 뒤에 서비스 레포 Actions 등급이 🔴으로 바뀌었습니다. 이 병합은 사용자가 합니다.")
    if why := ci_refusal(project["repo"], task["pr"], v["head"]):
        raise Refused(why)
    return info


def clean(store, repo, branch, head):
    """병합한 브랜치를 GitHub에서 지우고 안내를 돌려준다. 병합은 끝났으므로 지우지 못해도 오류를 내지 않는다."""
    try:
        bases = {p["base_branch"] for p in projects.all_projects(store) if p["repo"].lower() == repo.lower()}
        kept = branch in bases or branch.split("/")[0].lower() in KEEP
        why = "계속 쓰는 브랜치로 보입니다." if kept else github.delete_branch(repo, branch, head)
    except HarnessError as e:
        why = str(e)
    return f"병합한 브랜치를 남겨 두었습니다: {branch}. {why}" if why else f"병합한 브랜치를 GitHub에서 지웠습니다: {branch}"


def merge(store, slug, tid, ticket=None):
    """병합하고 (판정, 브랜치 안내)를 돌려준다. 조건에 하나라도 맞지 않으면 병합하지 않는다."""
    how, (given, made) = mode(slug), guard_hook.take_ticket(slug, tid, ticket)
    if not how:
        raise Refused(f"매니저의 병합이 꺼져 있습니다. 병합은 사용자가 합니다. 켜려면 사용자가 터미널에서 harness guard allow-merge {slug} --no-deploys. 병합하면 운영에 배포되는 레포면 --deploys")
    project, task = projects.get(store, slug), tasks.get(store, slug, tid)
    if {k: v for k, v in guard_hook.merge_modes()[slug].items() if k != "mode"} != target(project):
        raise Refused("병합을 켠 뒤에 레포, 기준 브랜치, 상태 폴더 중 하나가 바뀌었습니다. 사용자가 harness guard allow-merge로 다시 켜야 합니다.")
    if why := refusal(task):
        raise Refused(f"{why} 이 병합은 사용자가 합니다.")
    # 누가 부르는지는 실행 전 검사만 안다. 워커, 훅이 없는 세션, 검사가 알아보지 못한 모양에는 허가가 없다
    if given not in ((RED,) if task["verdict"]["grade"] == RED else (ASK, RED) if how == ASK else ("allow", ASK, RED)):
        raise Refused(f"실행 전 검사가 허가하지 않은 병합입니다. 훅이 켜진 매니저 세션에서, 다른 명령과 묶지 말고 harness task merge {slug} {tid}만 실행하세요.")
    if datetime.fromisoformat(task["verdict"]["at"]).timestamp() > made:
        raise Refused("병합을 부른 뒤에 판정이 새로 나왔습니다. 사용자가 확인한 커밋과 다를 수 있으니 같은 명령을 다시 부르세요.")
    v = task["verdict"]

    def unchanged():
        now = tasks.get(store, slug, tid)
        if refusal(now) or now["verdict"] != v:
            raise Refused("확인하는 사이에 작업 상태가 바뀌었습니다. harness status로 다시 확인하세요.")

    info = check(slug, tid, project, task)
    unchanged()
    opened = ""
    if info.get("isDraft"):
        github.ready(project["repo"], task["pr"])
        opened = f"\nPR #{task['pr']}은 초안에서 준비 상태로 바뀐 채 열려 있습니다."
        try:  # 초안을 풀면 CI가 새로 돌고 등급이 바뀔 수 있다
            settle()
            info = check(slug, tid, project, task)
            unchanged()
        except HarnessError as e:
            raise type(e)(f"{e}{opened}") from None
    failed = None
    try:  # 사용자의 병합과 구별되게 병합 커밋에 적는다. 첫 줄은 GitHub이 원래 넣는 PR 제목이다
        github.merge(project["repo"], task["pr"], v["head"], f"{info['title']}\n\n하네스 매니저 병합, 판정 {label(v)}")
    except HarnessError as e:
        failed = e  # 답이 늦었을 뿐 병합됐을 수 있다. 아래에서 다시 본다
    try:
        after = github.pull_request(project["repo"], task["pr"])
    except HarnessError as e:
        record(slug, task, "unconfirmed")
        raise HarnessError(f"{failed or e}\n병합을 요청한 뒤 결과를 확인하지 못했습니다. 이미 병합됐을 수 있습니다. GitHub에서 PR #{task['pr']}을 확인하세요. 작업 브랜치는 지우지 않았습니다: {task['branch']}") from None
    # 거절된 틈에 다른 커밋이 병합됐으면 이 병합이 아니다
    merged = after["state"] == "MERGED" and (not failed or after["headRefOid"] == v["head"])
    record(slug, task, "merged" if merged else "failed" if failed else "unconfirmed")
    if not merged:
        if failed:
            raise HarnessError(f"{failed}{opened if after['state'] == 'OPEN' else ''}")
        raise Refused(f"병합을 요청했지만 아직 병합되지 않았습니다: {after['state']}. GitHub에서 PR #{task['pr']}을 확인하세요.")
    return v, clean(store, project["repo"], task["branch"], v["head"])
