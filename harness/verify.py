"""검증 워커 시작, 결과 검사, 판정."""
import json
from pathlib import Path

from harness import brief, config, decisions, github, guard_hook, learn, projects, risk, tasks
from harness.risk import MARKS, worst
from harness.store import HarnessError, Refused, SCHEMA, read_json, run_git

SEVERITIES = {"high": "red", "medium": "orange", "low": "green"}
AREAS = ("correctness", "tests", "security", "rules")
RESULTS = ("pass", "fail", "skip")


EXAMPLE = {"result": "pass, fail, skip 중 하나", "evidence": "실행한 것과 나온 결과",
           "intent": "이 작업이 하려는 일 두세 문장", "architecture": "구조가 어떻게 바뀌는지"}


OLD = "전부터 있던 문제:"  # 맡은 일과 상관없는 지적의 시작 글
FINDING = {"severity": "high", "area": "correctness", "location": "파일:줄", "summary": "무엇이 문제인지",
           "scenario": "어떤 상황에서 어떻게 잘못되는지"}
SAMPLE_TEXTS = ("", *EXAMPLE.values(), *(FINDING[k] for k in ("location", "summary", "scenario")))


def instructions(project, task, run, settled, rules):
    example = {"schema": SCHEMA, "task": task["id"], "run": run["id"], "head": run["head"],
               "intent": EXAMPLE["intent"], "architecture": EXAMPLE["architecture"],
               "checks": [{"id": i["id"], "result": EXAMPLE["result"], "evidence": EXAMPLE["evidence"]}
                          for i in task["measures"] + task["scenarios"]],
               "findings": []}
    target = f"커밋 `{run['head']}`" if run["head"] else "`.harness/report.md`에 있는 보고서"
    before = ("PR이 없는 보고서 작업이다. 이런 문제는 기준 브랜치의 지금 코드에서 확인한다." if task["kind"] == "report" else
              f"PR은 #{task['pr']}이고 기준 브랜치는 `{project['base_branch']}`다. 구현 전 코드는 `git merge-base origin/{project['base_branch']} HEAD`의 커밋을 "
              f"`git archive`로 임시 폴더에 풀어서 본다. 이 폴더에서 다른 커밋으로 옮기지 않는다. PR 본문에 적힌 `{OLD}`도 확인해서 맞으면 적는다.")
    paths = "PR이 바꾼 파일 모두" if task.get("adopted") else ", ".join(f"`{p}`" for p in task["owned_paths"]) or "없음"
    return brief.fill("verify.md", before=before, title=task["title"], goal=task["goal"], target=target,
                      constraints=brief.bullets(task["constraints"]),
                      paths=paths,
                      measures=brief.measures(task), scenarios=brief.scenarios(task),
                      context=brief.context(settled, False, rules), references=brief.bullets(task["references"]),
                      example=json.dumps(example, ensure_ascii=False, indent=2),
                      finding=json.dumps(FINDING, ensure_ascii=False), common=brief.template(brief.COMMON))


def start(store, slug, tid, runner, replace=False, gone=False, agent=None):
    agent = tasks.check_agent(agent or config.verify_agent())
    project, repo, task = projects.get(store, slug), config.local_path(slug), tasks.get(store, slug, tid)
    if task["status"] != "verifying":
        raise Refused(f"검증할 작업이 아닙니다: {task['status']}")
    old = tasks.last_run(task, "verify")
    if old and old["state"] in tasks.LIVE:
        if not replace:
            raise Refused(f"이미 검증하고 있습니다. 새로 시작하려면 harness verify start {slug} {tid} --replace")
        guard_hook.check(slug)  # 새 검증자를 못 띄울 상태면 돌던 검증자를 멈추지 않는다
        tasks.stop_run(slug, tid, old, runner, gone)
    head = None
    if task["kind"] == "change":
        info = github.pull_request(project["repo"], task["pr"])
        tasks.check_pr(project, task, info)
        head = info["headRefOid"]
        if head in tasks.rejected(task):
            raise Refused("검증에서 떨어진 커밋 그대로입니다. 고친 커밋이 필요합니다.")
    with tasks.edit(store, slug, tid, "검증 시작") as task:
        if task["status"] != "verifying" or tasks.last_run(task, "verify") != old:
            raise Refused("그사이 작업 상태가 바뀌었습니다. 다시 확인하세요.")
        if old and old["state"] in tasks.LIVE:
            tasks.last_run(task, "verify")["state"] = "replaced"
        task.update(head=head, verdict=None)
        run = tasks.new_run(task, "verify", runner, agent, head)
        run["report_file"] = task["report_file"]
        tasks.log(task, f"검증 시작 {run['id']}")

    def folder():
        base = head
        if head and not run_git(repo, "remote", "get-url", "origin", check=False).returncode:
            run_git(repo, "fetch", "-q", "origin", f"refs/heads/{task['branch']}")  # 이름이 옵션으로 읽히지 않게 한다
        elif not head:
            base = tasks.base_ref(repo, project["base_branch"])
        name = f"{slug}-{tid.lower()}-{run['id']}"
        return runner.prepare(repo, name, f"verify/{name}", base)
    extra = {}
    if task["report_file"]:
        extra["report.md"] = store.read(f"projects/{slug}/{task['report_file']}")["text"]
    tasks.launch(store, slug, task, run, runner, instructions(project, task, run, decisions.settled(store, slug, tid), learn.approved(store, slug)), folder, extra)
    return run["id"]


def pull_request(store, slug, number, runner, data=None):
    """이미 올린 PR을 등록하고 바로 검증한다. 고친 뒤 다시 부르면 새 커밋을 검증한다. (작업, 실행)을 돌려준다."""
    tasks.check_agent(config.verify_agent())  # 등록한 뒤에 시작하지 못하는 일을 줄인다
    config.local_path(slug)
    repo = projects.get(store, slug)["repo"]
    files = github.pull_files(repo, number)
    tid = tasks.adopt(store, slug, github.pull_request(repo, number), risk.paths(files), data)
    return tid, start(store, slug, tid, runner)


def _text(value):
    return isinstance(value, str) and value.strip() not in SAMPLE_TEXTS


def check(data, task, run):
    """형식과 대상을 검사한다. 이유를 알 수 있게 첫 문제에서 멈춘다."""
    for key, expected in (("task", task["id"]), ("run", run["id"]), ("head", run["head"])):
        if data.get(key) != expected:
            raise HarnessError(f"검증 결과의 {key}가 이 검증과 다릅니다: {data.get(key)}")
    if not _text(data.get("intent")) or not _text(data.get("architecture")):
        raise HarnessError("intent와 architecture를 적어야 합니다.")
    checks, need = data.get("checks"), [i["id"] for i in task["measures"] + task["scenarios"]]
    if not isinstance(checks, list) or not all(isinstance(c, dict) for c in checks):
        raise HarnessError("checks는 목록이어야 합니다.")
    if sorted(str(c.get("id")) for c in checks) != sorted(need):
        raise HarnessError(f"모든 번호에 답이 하나씩 있어야 합니다: {', '.join(need)}")
    for c in checks:
        if c.get("result") not in RESULTS or not _text(c.get("evidence")):
            raise HarnessError(f"{c['id']}의 result나 evidence가 잘못됐습니다.")
    diagram = data.get("diagram")
    if diagram is not None and not (isinstance(diagram, str) and "```" not in diagram
                                    and diagram.strip().startswith(("flowchart", "graph", "sequenceDiagram", "stateDiagram", "erDiagram"))):
        raise HarnessError("diagram은 flowchart 같은 Mermaid 그림이어야 합니다.")
    if not isinstance(data.get("findings"), list):
        raise HarnessError("findings는 목록이어야 합니다.")
    for n, f in enumerate(data["findings"], 1):
        if (not isinstance(f, dict) or f.get("severity") not in list(SEVERITIES) or f.get("area") not in AREAS
                or not all(_text(f.get(k)) for k in ("location", "summary", "scenario"))):
            raise HarnessError(f"findings {n}번째 항목의 형식이 잘못됐습니다.")
        if f["summary"].strip().startswith(OLD) and f["severity"] != "low":
            raise HarnessError(f"findings {n}번째: 전부터 있던 문제는 low로 적습니다. 이번 작업 때문에 생겼으면 '{OLD}'를 빼세요.")
    return data


def grade_of(review):
    failed = "red" if any(c["result"] == "fail" for c in review["checks"]) else None
    return worst(failed, *(SEVERITIES[f["severity"]] for f in review["findings"]))


def read_review(slug, task, run, runner, gone):
    tasks.check_machine(run)
    w = config.workers().get(tasks.key(slug, task["id"], run))
    if not w or not Path(w["path"]).is_dir():
        raise Refused("검증 워커의 작업 폴더를 찾지 못했습니다. harness verify start --replace로 다시 시작하세요.")
    if run["report_file"] != task["report_file"]:
        raise Refused("그사이 보고서가 바뀌었습니다. harness verify start --replace로 다시 시작하세요.")
    tasks.require_finished(slug, task["id"], run, runner, gone)
    file = tasks.local_folder(w["path"]) / "review.json"
    if file.is_symlink() or not (data := read_json(file)):
        raise Refused("검증 결과가 없습니다. 워커가 .harness/review.json에 써야 합니다.")
    if run_git(w["path"], "status", "--porcelain", "-uno").stdout.strip() or (
            run["head"] and run_git(w["path"], "rev-parse", "HEAD").stdout.strip() != run["head"]):
        raise Refused("검증 워커가 코드를 바꿨습니다. harness verify start --replace로 다시 시작하세요.")
    return check(data, task, run)


def record(store, slug, tid, runner, gone=False):
    project, task = projects.get(store, slug), tasks.get(store, slug, tid)
    run = tasks.last_run(task, "verify")
    if task["status"] != "verifying" or not run or run["state"] not in tasks.LIVE:
        raise Refused("기록할 검증이 없습니다.")
    review, found = read_review(slug, task, run, runner, gone), None
    if task["kind"] == "change":
        files, info = risk.look(project, task)
        tasks.check_pr(project, task, info)
        if info["headRefOid"] != run["head"]:
            raise Refused("검증하는 동안 커밋이 바뀌었습니다. harness verify start --replace로 다시 시작하세요.")
        if task.get("adopted"):  # 맡긴 경로가 따로 없다. 바뀐 파일이 맡은 파일이다
            task["owned_paths"] = risk.paths(files)
        found, owned = risk.judge(project, task, files, info), task["owned_paths"]
    with store.transaction(f"task: {slug} {tid} 검증 기록") as tx:
        task = tasks._require(tx.read(tasks.rel(slug, tid)), tid)
        if task["status"] != "verifying" or tasks.last_run(task, "verify")["id"] != run["id"]:
            raise Refused("그사이 작업 상태가 바뀌었습니다. 다시 확인하세요.")
        tasks.find_run(task, run["id"])["state"] = "finished"
        if task.get("adopted"):
            task["owned_paths"] = owned
        file = f"reviews/{tid}-{run['id']}.json"
        tx.write(f"projects/{slug}/{file}", {k: review[k] for k in ("schema", "task", "run", "head", "intent",
                                                                    "architecture", "checks", "findings", "diagram") if k in review})
        judge(store, slug, tx, task, review, file, found)
        tx.write(tasks.rel(slug, tid), task)
    return task, tasks.clean_up(store, slug, task, runner, role="verify")


def judge(store, slug, tx, task, review, file, found):
    """검증이 떨어지면 고치게 하고, 위험 점수만 높으면 통과시키되 사용자가 보고 정하게 한다."""
    found = found or {"risk": None, "outside": [], "actions_grade": None}
    grades = {"review": grade_of(review), "risk": found["risk"] and found["risk"]["grade"],
              "actions": found["actions_grade"], "outside": "orange" if found["outside"] else None}
    grade = worst(*grades.values())
    task["verdict"] = {"schema": SCHEMA, "grade": grade, "cause": next(k for k, g in grades.items() if g == grade),
                       "head": review["head"], **found, "review": {"grade": grades["review"], "file": file, "run": review["run"]},
                       "accepted_skips": [], "at": tasks.now()}
    skips = [c["id"] for c in review["checks"] if c["result"] == "skip"]
    if grades["review"] == "red":
        tasks.reject(task)
        if tasks.fixes_left(task):
            tasks.move(store, slug, task, "running", "검증 실패")
            tasks.request_fix(task)
        else:
            stop_for_user(store, slug, tx, task, decisions.simple(
                f"{task['id']} {task['title']}: {task['fix_rounds']}번 고쳐도 검증을 통과하지 못했다",
                first_problem(review), "이 작업이 끝나지 않는다",
                [("방향을 바꿔 한 번 더", "답에 적은 방향으로 고친다", "orange", "extra_round"),
                 ("지적을 기각하고 다시 검증", "지적이 틀렸다고 보고 같은 결과를 다시 검증한다", "orange", "dismiss"),
                 ("그만두기", "작업을 닫고 목표를 나눠 다시 등록한다", "green", "cancel")],
                "남은 지적을 보고 방향을 정해 주면 이어서 할 수 있다"))
    elif skips:
        reasons = "; ".join(f"{c['id']}: {c['evidence']}" for c in review["checks"] if c["result"] == "skip")
        stop_for_user(store, slug, tx, task, decisions.simple(
            f"{task['id']} {task['title']}: 확인하지 못한 검사가 있다", reasons,
            f"그 상황에서 되는지 모른다. 지금 판정은 {summary(task['verdict'])}",
            [("다시 검증", "확인할 수 있게 준비한 뒤 다시 검증한다", "green", "resume"),
             ("그대로 받아들이기", "확인하지 못한 채 통과시킨다", worst("orange", grade), "accept_skip")],
            "확인하지 못한 것은 통과가 아니다"))
    else:
        tasks.move(store, slug, task, "passed", f"검증 통과 {MARKS[grade]}")


def freshness(project, task):
    """(판정이 무효인지, 알려 줄 말, PR이 이미 끝났는지). 확인하지 못하면 무효 여부는 None이다."""
    if not task["pr"] or task["status"] in tasks.CLOSED:
        return False, None, False
    try:
        info = github.pull_request(project["repo"], task["pr"])
    except HarnessError:
        return None, "지금 PR의 커밋을 확인하지 못했습니다. 판정이 아직 맞는지 모릅니다.", False
    stale = bool(task["verdict"]) and info["headRefOid"] != task["verdict"]["head"]
    if info["state"] == "MERGED":
        return stale, f"PR이 병합됐습니다. 마무리하려면 harness task done {project['slug']} {task['id']}", True
    if info["state"] == "CLOSED":
        return stale, f"PR이 병합 없이 닫혔습니다. 다시 열거나, 그만두려면 harness task cancel {project['slug']} {task['id']}", True
    if stale:
        command = {"passed": "harness task done", "verifying": "harness verify start"}.get(task["status"])
        do = f"다시 검증하려면 {command} {project['slug']} {task['id']}" if command else "다음 할 일은 harness status에서 봅니다."
        return True, f"⚠️  판정 뒤 커밋이 바뀌어 이 판정은 무효입니다. {do}", False
    return False, None, False


def summary(v):
    """등급과 가장 큰 이유 한 줄."""
    why = {"review": "검증 지적", "actions": "서비스 레포 Actions 등급", "outside": "맡은 경로 밖 수정",
           "risk": v["risk"] and v["risk"]["reasons"][0][1]}[v["cause"]]
    return f"{MARKS[v['grade']]}" + (f" {why}" if v["grade"] != "green" else "")


def first_problem(review):
    rows = [f["summary"] for f in review["findings"] if f["severity"] == "high"]
    rows += [f"{c['id']}: {c['evidence']}" for c in review["checks"] if c["result"] == "fail"]
    return rows[0]


def stop_for_user(store, slug, tx, task, question):
    did = decisions.create(store, slug, tx, question, task["id"])
    before = task["status"]
    tasks.move(store, slug, task, "blocked", f"사용자 결정 기다림 {did}")
    task["blocked_by"] = {"decision": did, "from": before}


def big(verdict):
    """그림으로 보여 줄 만큼 큰 변경인지. 위험도가 크기 점수를 매긴 것과 같은 기준을 쓴다."""
    texts = [why for _, why in (verdict["risk"] or {"reasons": []})["reasons"]]
    return any(t.startswith(("바뀐 줄", "바뀐 파일")) for t in texts)


def picture(review, verdict):
    if review.get("diagram"):
        return f"```mermaid\n{review['diagram']}\n```"
    return "큰 변경인데 그림이 없습니다. 구조 설명을 보세요." if big(verdict) else None


def show(store, slug, tid):
    """검증 결과를 사람이 읽게 쓴다."""
    task = tasks.get(store, slug, tid)
    v = task["verdict"]
    if not v:
        raise Refused(f"{tid}에는 판정이 없습니다.")
    review = store.read(f"projects/{slug}/{v['review']['file']}")
    parts = [f"## {MARKS[v['grade']]} {tid} {task['title']}", f"### 의도\n{review['intent']}", f"### 구조\n{review['architecture']}", picture(review, v),
             "### 확인한 것\n" + brief.table(("번호", "결과", "근거"), [(c["id"], c["result"], c["evidence"]) for c in review["checks"]])]
    if review["findings"]:
        parts.append("### 지적\n" + brief.findings(review["findings"]))
    if v["risk"]:
        parts.append("### 위험도\n" + risk.text(v))
    parts.append(f"수정 {task['fix_rounds']}번 · 판정한 커밋 {(v['head'] or '없음')[:7]}")
    return "\n\n".join(filter(None, parts))


def problems_text(store, slug, task):
    """수정 요청에 넣을 글. 사용자가 되돌려 보냈으면 그 답을 쓴다."""
    parts = []
    if task["request"] and task["request"]["note"]:
        parts.append(task["request"]["note"])
    if task["verdict"]:
        review = store.read(f"projects/{slug}/{task['verdict']['review']['file']}")
        parts += brief.problems(review)
    return "\n\n".join(parts) or "없음"
