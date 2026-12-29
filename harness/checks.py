"""예약 점검. 읽기만 하고 아무것도 바꾸지 않는다. 사람이 봐야 할 것만 돌려준다."""
from datetime import datetime, timedelta
from pathlib import Path

from harness import config, decisions, doctor, github, projects, tasks
from harness.store import HarnessError

WAIT = timedelta(days=1)
STARTING = timedelta(minutes=10)


def age(at):
    return datetime.now().astimezone() - datetime.fromisoformat(at)


def workers(store, runner):
    """끝났거나 사라졌는데 기록하지 않은 워커."""
    said = {"finished": "끝났는데 기록하지 않았습니다", "failed": "실패했습니다", "unknown": "상태를 알 수 없습니다"}
    for slug, t in tasks.all_tasks(store):
        for run in t["runs"] if t["status"] not in tasks.CLOSED else []:
            if run["state"] in tasks.LIVE and run["machine"] == config.machine():
                status = tasks.worker_status(slug, t["id"], run, runner)
                if run["state"] == "starting" and status == "unknown" and age(run["started_at"]) < STARTING:
                    continue  # 지금 띄우는 중이다
                if t["status"] == "blocked" and status == "finished":
                    continue  # 답을 기다리며 쉰다
                if status in said:
                    yield f"{slug} {t['id']} {run['id']} 워커가 {said[status]}."


def prs(store, runner):
    """병합됐거나 판정 뒤 바뀐 PR."""
    for slug, t in tasks.all_tasks(store):
        if t["status"] in tasks.CLOSED or not t["pr"]:
            continue
        try:
            info = github.pull_request(projects.get(store, slug)["repo"], t["pr"])
        except HarnessError as e:
            yield f"{slug} {t['id']} PR을 확인하지 못했습니다: {e}"
            continue
        if info["state"] == "MERGED":
            yield f"{slug} {t['id']} PR이 병합됐습니다. harness task done {slug} {t['id']}"
        elif info["state"] == "CLOSED":
            yield f"{slug} {t['id']} PR이 병합 없이 닫혔습니다."
        elif t["status"] == "passed" and t["verdict"]["head"] != info["headRefOid"]:
            yield f"{slug} {t['id']} 판정 뒤 커밋이 바뀌었습니다. harness task done {slug} {t['id']}"


def waiting(store, runner):
    """하루 넘게 답을 기다리는 결정."""
    for slug, d in decisions.all_decisions(store):
        if d["answer"] is None and age(d["asked_at"]) > WAIT:
            yield f"{slug} {d['id']} 하루 넘게 답을 기다립니다: {d['problem']}"


def folders(store, runner):
    """끝난 작업에 남은 작업 폴더."""
    for slug, t in tasks.all_tasks(store):
        if t["status"] in tasks.CLOSED - {"cancelled"}:  # 그만둔 작업의 폴더는 일부러 남긴다
            for run in t["runs"]:
                w = config.workers().get(tasks.key(slug, t["id"], run))
                if w and w["path"] and Path(w["path"]).is_dir():
                    yield f"{slug} {t['id']} 작업 폴더가 남아 있습니다. harness task clean {slug} {t['id']}"
                    break


def state(store, runner):
    """상태 폴더와 실행 전 검사."""
    if trouble := store.trouble():
        yield trouble
    for file in store.files("**/*.json"):
        try:
            store.read(file)
        except HarnessError as e:
            yield str(e)
    level, text = doctor.check_guard()
    if level != "ok":
        yield text


CHECKS = {"state": state, "workers": workers, "prs": prs, "decisions": waiting, "folders": folders}


def run(store, runner, name=None):
    rows = []
    for n, fn in CHECKS.items():
        if name in (None, n):
            try:
                for text in fn(store, runner):
                    rows.append({"check": n, "text": text})
            except Exception as e:  # 하나가 고장 나도 나머지는 본다
                rows.append({"check": n, "text": f"{n} 점검을 끝내지 못했습니다: {type(e).__name__}: {e}"})
    return rows
