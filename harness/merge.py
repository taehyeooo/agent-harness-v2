"""매니저의 병합. 사용자가 이 기기의 설정에서 켠 프로젝트에서만, 검증이 판정한 커밋 그대로 병합한다."""
import os

from harness import config, github, guard_hook, projects, risk, tasks
from harness.risk import MARKS, worst
from harness.store import Refused

ALLOWED = ("green", "orange")
AUTO, ASK = "auto", "ask"  # ask는 병합이 곧 운영 배포인 레포다. 실행 전 검사가 병합마다 묻는다


def mode(slug):
    """켜져 있으면 auto나 ask. 실행 전 검사가 꺼진 프로젝트는 워커를 막지 못하므로 꺼진 것으로 본다."""
    found = guard_hook.merge_modes().get(slug)
    return found if found in (AUTO, ASK) and guard_hook.enabled(slug) else None


def allow(store, slug, deploys):
    projects.get(store, slug)
    if not guard_hook.enabled(slug):
        raise Refused(f"실행 전 검사가 켜진 프로젝트에서만 켤 수 있습니다. 먼저 harness guard install {slug}")
    with config.edit() as c:
        c["merge_projects"] = {**(c.get("merge_projects") or {}), slug: ASK if deploys else AUTO}


def block(slug):
    with config.edit() as c:
        c["merge_projects"] = {k: v for k, v in (c.get("merge_projects") or {}).items() if k != slug}


def refusal(task):
    """판정만 보고 매니저가 병합할 수 없는 까닭. 없으면 빈 글이다."""
    v = task["verdict"]
    if task["kind"] != "change" or not task["pr"]:
        return "병합할 PR이 없는 작업입니다."
    if task["status"] != "passed" or not v:
        return f"검증을 통과한 작업이 아닙니다: {task['status']}"
    if v["grade"] not in ALLOWED:
        return f"판정이 {MARKS.get(v['grade'], v['grade'])}입니다."
    if v["accepted_skips"]:
        return f"확인하지 못한 검사가 있습니다: {', '.join(v['accepted_skips'])}"
    if not v["head"]:
        return "판정한 커밋이 기록에 없습니다."
    return ""


def merge(store, slug, tid):
    """병합하고 판정을 돌려준다. 조건에 하나라도 맞지 않으면 아무것도 바꾸지 않는다."""
    if any(guard_hook.who(d)[0] for d in (os.getcwd(), os.environ.get("CLAUDE_PROJECT_DIR")) if d):
        raise Refused("워커는 병합하지 않습니다.")
    if not mode(slug):
        raise Refused(f"매니저의 병합이 꺼져 있습니다. 병합은 사용자가 합니다. 켜려면 사용자가 터미널에서 harness guard allow-merge {slug} --no-deploys. 병합하면 운영에 배포되는 레포면 --deploys")
    project, task = projects.get(store, slug), tasks.get(store, slug, tid)
    if why := refusal(task):
        raise Refused(f"{why} 이 병합은 사용자가 합니다.")
    info, v = github.pull_request(project["repo"], task["pr"]), task["verdict"]
    if info["state"] != "OPEN":
        raise Refused(f"열린 PR이 아닙니다: {info['state']}. 이미 병합했으면 harness task done {slug} {tid}")
    tasks.check_pr(project, task, info)
    if info["headRefOid"] != v["head"]:
        raise Refused(f"판정 뒤 커밋이 바뀌었습니다. 판정 {v['head'][:7]}, 지금 {info['headRefOid'][:7]}. harness task done {slug} {tid}로 되돌린 뒤 다시 검증하세요.")
    if worst(risk.label_grade(info["labels"])) not in ALLOWED:  # 판정한 뒤에 붙은 등급일 수 있다
        raise Refused("서비스 레포 Actions 등급이 🔴입니다. 이 병합은 사용자가 합니다.")
    github.merge(project["repo"], task["pr"], v["head"], info.get("isDraft"))
    after = github.pull_request(project["repo"], task["pr"])
    if after["state"] != "MERGED":
        raise Refused(f"병합을 요청했지만 아직 병합되지 않았습니다: {after['state']}. GitHub에서 PR #{task['pr']}을 확인하세요.")
    return v
