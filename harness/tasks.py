"""작업 등록, 상태 전이, 워커 시작과 완료."""
import re
from datetime import datetime
from pathlib import Path, PurePosixPath

from harness import brief, config, github, projects
from harness.store import HarnessError, Refused, SCHEMA, run_git

MAX_ACTIVE = 5
MAX_FIXES = 3
ACTIVE = {"running", "verifying"}
CLOSED = {"done", "cancelled", "merged_unverified"}
MOVES = {
    "todo": {"running"},
    "running": {"verifying", "blocked", "todo"},  # todo는 시작에 실패했을 때
    "verifying": {"passed", "running", "blocked"},
    "passed": {"verifying", "running", "done", "blocked"},
    "blocked": {"running", "verifying", "passed"},
}
AGENTS = ("claude", "codex")
LIVE = {"starting", "running"}
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9/_.#+-]*")
FIELDS = {"title": str, "goal": str, "kind": str, "constraints": list, "owned_paths": list, "measures": list,
          "references": list, "scenarios": list, "no_scenario_reason": str, "agent": str, "branch": str}


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def rel(slug, tid):
    if not re.fullmatch(r"T[1-9]\d*", tid):
        raise HarnessError(f"작업 번호는 T1처럼 적습니다: {tid}")
    projects.rel(slug)
    return f"projects/{slug}/tasks/{tid}.json"


def get(store, slug, tid):
    projects.get(store, slug)
    return _require(store.read(rel(slug, tid)), tid)


def _require(task, tid):
    if not task:
        raise Refused(f"없는 작업입니다: {tid}")
    return task


def all_tasks(store, slug=None):
    """[(프로젝트, 작업)]"""
    rows = [(f.split("/")[1], store.read(f)) for f in store.files(f"{slug or '*'}/tasks/T*.json")]
    return sorted(rows, key=lambda r: (r[0], int(r[1]["id"][1:])))


# 등록

def _texts(data, key, need=False):
    items = data.get(key) or []
    if not all(isinstance(i, str) and i.strip() for i in items) or (need and not items):
        raise HarnessError(f"{key}에는 빈 칸 없는 글 목록이 필요합니다.")
    return items


def _rows(data, key, keys, prefix):
    rows = []
    for n, item in enumerate(data.get(key) or [], 1):
        if not isinstance(item, dict) or set(item) != set(keys) or not all(isinstance(v, str) and v.strip() for v in item.values()):
            raise HarnessError(f"{key}의 {n}번째에는 {', '.join(keys)}만, 빈칸 없이 적습니다.")
        rows.append({"id": f"{prefix}{n}", **item})
    return rows


def clean_path(text):
    p = PurePosixPath(text)
    if p.is_absolute() or ".." in p.parts or re.search(r"[\\*?\[\]:]", text):
        raise HarnessError(f"맡은 경로는 레포 안의 폴더나 파일로 적습니다: {text}")
    return p.as_posix() + ("/" if text.endswith("/") else "")


def build(data, project):
    if not isinstance(data, dict):
        raise HarnessError("작업 파일은 JSON 객체여야 합니다.")
    if extra := set(data) - set(FIELDS):
        raise HarnessError(f"모르는 칸입니다: {', '.join(sorted(extra))}")
    for key, value in data.items():
        if not isinstance(value, FIELDS[key]):
            raise HarnessError(f"{key}의 형식이 다릅니다.")
    for key in ("title", "goal"):
        if not data.get(key, "").strip():
            raise HarnessError(f"{key}가 비어 있습니다.")
    if "\n" in data["title"]:
        raise HarnessError("title은 한 줄로 적습니다.")
    kind = data.get("kind", "change")
    if kind not in ("change", "report"):
        raise HarnessError("kind는 change나 report입니다.")
    measures = _rows(data, "measures", ("command", "target"), "M")
    if not measures:
        raise HarnessError("재는 방법이 하나 이상 필요합니다.")
    scenarios = _rows(data, "scenarios", ("kind", "do", "expect"), "S")
    if any(s["kind"] not in ("정상", "문제") for s in scenarios):
        raise HarnessError("상황의 kind는 정상이나 문제입니다.")
    reason = data.get("no_scenario_reason", "").strip()
    if not any(s["kind"] == "문제" for s in scenarios) and not reason:
        raise HarnessError("일부러 만드는 문제 상황이 하나 이상 필요합니다. 뺄 이유가 있으면 no_scenario_reason에 적으세요.")
    if (agent := data.get("agent")) not in (None, *AGENTS):
        raise HarnessError(f"agent는 {', '.join(AGENTS)} 중 하나입니다.")
    branch = data.get("branch")
    if branch and (not BRANCH.fullmatch(branch) or ".." in branch or branch.endswith((".lock", "/", "."))
                   or branch in ("main", project["base_branch"])):
        raise HarnessError(f"쓸 수 없는 브랜치 이름입니다: {branch}")
    return {
        "schema": SCHEMA, "id": None, "title": data["title"].strip(), "kind": kind, "status": "todo",
        "goal": data["goal"].strip(), "constraints": _texts(data, "constraints"),
        "owned_paths": [clean_path(p) for p in _texts(data, "owned_paths", need=kind == "change")],
        "measures": measures, "references": _texts(data, "references"), "scenarios": scenarios,
        "no_scenario_reason": reason or None, "agent": agent, "branch": branch, "runs": [], "pr": None, "head": None,
        "report_file": None, "fix_rounds": 0, "extra_rounds": 0, "needs_fix": False, "fix_note": None, "rejected_head": None, "blocked_by": None, "verdict": None, "history": [],
    }


def add(store, slug, data):
    with store.transaction(f"task: {slug} 작업 등록") as tx:
        project = projects.require(tx.read(projects.rel(slug)), slug)
        task = build(data, project)
        task["id"] = f"T{max([int(t['id'][1:]) for _, t in all_tasks(store, slug)], default=0) + 1}"
        task["branch"] = task["branch"] or f"work/{slug}-{task['id'].lower()}"
        if any(t["branch"] == task["branch"] for _, t in all_tasks(store, slug)):
            raise HarnessError(f"다른 작업이 쓰는 브랜치입니다: {task['branch']}")
        log(task, "등록")
        tx.write(rel(slug, task["id"]), task)
    return task["id"]


# 상태 전이

def log(task, event):
    task["history"].append({"at": now(), "event": event})


def overlaps(a, b):
    """한쪽 경로가 다른 쪽을 품으면 겹친다. macOS와 Windows를 생각해 대소문자는 구분하지 않는다."""
    a, b = (PurePosixPath(p.casefold()).parts for p in (a, b))
    n = min(len(a), len(b))
    return a[:n] == b[:n]


def check_room(store, slug, task):
    active = [(s, t) for s, t in all_tasks(store) if t["status"] in ACTIVE and (s, t["id"]) != (slug, task["id"])]
    if len(active) >= MAX_ACTIVE:
        raise Refused(f"이미 {len(active)}개를 하고 있습니다. 동시에 최대 {MAX_ACTIVE}개까지 합니다.")
    for s, t in active:
        for a in task["owned_paths"]:
            for b in t["owned_paths"]:
                if s == slug and overlaps(a, b):
                    raise Refused(f"{t['id']}가 같은 파일을 맡고 있습니다: {a}, {b}")


def move(store, slug, task, status, event):
    """잠금 안에서만 부른다."""
    if task["status"] in CLOSED or status not in MOVES[task["status"]] | {"cancelled", "merged_unverified"}:
        raise Refused(f"{task['id']}는 {task['status']}에서 {status}로 바꿀 수 없습니다.")
    if status in ACTIVE and task["status"] not in ACTIVE:
        check_room(store, slug, task)
    task["status"] = status
    log(task, event)


def fixes_left(task):
    return MAX_FIXES + task["extra_rounds"] - task["fix_rounds"]


def request_fix(task, note=None):
    """워커가 고쳐야 한다고 적는다. 실제로 보내는 것은 retry나 새 워커다."""
    task.update(fix_rounds=task["fix_rounds"] + 1, needs_fix=True, fix_note=note)


def edit(store, slug, tid, message):
    """작업 하나를 고치는 트랜잭션."""
    return _Edit(store, slug, tid, message)


class _Edit:
    def __init__(self, store, slug, tid, message):
        self.store, self.path, self.tid = store, rel(slug, tid), tid
        self.cm = store.transaction(f"task: {slug} {tid} {message}")

    def __enter__(self):
        self.tx = self.cm.__enter__()
        try:
            self.task = _require(self.tx.read(self.path), self.tid)
        except BaseException as e:
            self.cm.__exit__(type(e), e, e.__traceback__)
            raise
        return self.task

    def __exit__(self, kind, value, trace):
        if kind is None:
            try:
                self.tx.write(self.path, self.task)
            except BaseException as e:
                self.cm.__exit__(type(e), e, e.__traceback__)
                raise
        return self.cm.__exit__(kind, value, trace)


# 워커

def key(slug, tid, run):
    return f"{slug}/{tid}/{run['id']}"


def last_run(task, role):
    return next((r for r in reversed(task["runs"]) if r["role"] == role), None)


def find_run(task, run_id):
    return next(r for r in task["runs"] if r["id"] == run_id)


def new_run(task, role, runner, agent, head=None):
    run = {"id": f"run-{len(task['runs']) + 1}", "role": role, "state": "starting", "machine": config.machine(),
           "runner": runner.name, "agent": agent, "head": head}
    task["runs"].append(run)
    return run


def check_machine(run):
    if run["machine"] != config.machine():
        raise Refused(f"다른 기기에서 시작한 워커입니다: {run['machine']}. 그 기기에서 하세요.")


def worker_status(slug, tid, run, runner):
    w = config.workers().get(key(slug, tid, run))
    return runner.status(w["handle"]) if w and w["handle"] else "unknown"


def stop_run(slug, tid, run, runner, gone):
    """이 실행의 세션이 멈췄음을 확인한다. gone은 사용자가 직접 확인했다는 뜻이다."""
    check_machine(run)
    w = config.workers().get(key(slug, tid, run))
    if not w or gone:
        return
    handle = w["handle"] or runner.find(w["path"])
    if handle and not runner.stop(handle):
        raise Refused("워커가 멈췄는지 확인하지 못했습니다. 직접 확인한 뒤 --gone을 붙이세요.")


def branch_folder(repo, branch):
    """이 브랜치를 이미 펼쳐 둔 작업 폴더. 시작하다 실패한 폴더를 이어 쓴다."""
    path = None
    for line in run_git(repo, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            path = line[9:]
        elif line == f"branch refs/heads/{branch}":
            if Path(path).resolve() == Path(repo).resolve():
                raise Refused(f"원본 폴더가 {branch} 브랜치를 쓰고 있습니다. 다른 브랜치로 바꾼 뒤 다시 하세요.")
            return path
    return None


def base_ref(repo, base):
    """원격이 있으면 최신 원격 브랜치에서 시작한다."""
    if run_git(repo, "remote", "get-url", "origin", check=False).returncode:
        return base
    run_git(repo, "fetch", "-q", "origin", base)
    return f"origin/{base}"


def write_local(path, name, text):
    """작업 폴더의 .harness/에 쓴다. git이 무시하게 한다."""
    exclude = Path(path, run_git(path, "rev-parse", "--git-path", "info/exclude").stdout.strip())
    exclude.parent.mkdir(parents=True, exist_ok=True)
    old = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if "/.harness/" not in old.splitlines():
        exclude.write_text(old + ("" if old.endswith("\n") or not old else "\n") + "/.harness/\n", encoding="utf-8")
    f = Path(path) / ".harness" / name
    f.parent.mkdir(exist_ok=True)
    f.write_text(text, encoding="utf-8", newline="\n")
    return f


def launch(slug, task, run, runner, text, folder, extra=None):
    """작업 폴더, 워커 목록, 지시문을 준비한 뒤 세션을 띄운다. folder()는 작업 폴더 경로를 준다."""
    path = folder()
    k = key(slug, task["id"], run)
    config.set_worker(k, {"path": path, "role": run["role"], "runner": runner.name, "handle": None})
    for name, content in (extra or {}).items():
        write_local(path, name, content)
    file = write_local(path, "brief.md", text)
    config.set_worker(k, {"handle": runner.start(path, file, f"{slug} {task['id']} {task['title']}", run["agent"])})


def start(store, slug, tid, runner, replace=False, gone=False):
    project = projects.get(store, slug)
    repo = config.local_path(slug)
    task = get(store, slug, tid)
    old = last_run(task, "implement")
    if replace:
        if task["status"] != "running" or not old:
            raise Refused("하고 있는 작업만 새 워커로 바꿀 수 있습니다.")
        stop_run(slug, tid, old, runner, gone)
    with edit(store, slug, tid, "워커 시작") as task:
        if replace:
            if last_run(task, "implement") != old or task["status"] != "running":
                raise Refused("그사이 작업 상태가 바뀌었습니다. 다시 확인하세요.")
            old = last_run(task, "implement")
            old["state"] = "replaced" if old["state"] in LIVE else old["state"]
            log(task, "새 워커로 바꿈")
        elif task["status"] != "todo":
            raise Refused(f"{tid}는 이미 {task['status']} 상태입니다. 워커를 바꾸려면 --replace를 붙이세요.")
        else:
            move(store, slug, task, "running", "시작")
        run = new_run(task, "implement", runner, task["agent"] or config.default_agent())
    if replace:
        config.drop_worker(key(slug, tid, old))

    def folder():
        return branch_folder(repo, task["branch"]) or runner.prepare(
            repo, f"{slug}-{tid.lower()}", task["branch"], base_ref(repo, project["base_branch"]))
    text = brief.implement(project, task)
    if task["needs_fix"]:
        text += "\n" + fix_text(store, slug, task)
    try:
        launch(slug, task, run, runner, text, folder)
    except Exception as e:
        with edit(store, slug, tid, "시작 실패") as task:
            find_run(task, run["id"])["state"] = "failed"
            if replace:
                log(task, "새 워커 시작 실패")
            else:
                move(store, slug, task, "todo", "시작 실패")
        config.drop_worker(key(slug, tid, run))
        raise HarnessError(f"워커를 시작하지 못했습니다. 작업 폴더는 다음 시작 때 이어 씁니다.\n{e}") from e
    with edit(store, slug, tid, "워커 실행 중") as task:
        find_run(task, run["id"])["state"] = "running"
        task["needs_fix"] = False
    return run["id"]


def fix_text(store, slug, task):
    from harness import verify
    return brief.fill("fix.md", title=task["title"], problems=verify.problems_text(store, slug, task))


def retry(store, slug, tid, runner):
    """검증에서 나온 문제를 같은 워커에 보낸다. 보낸 뒤에 기록하므로 중간에 꺼지면 한 번 더 보낼 뿐이다."""
    task = get(store, slug, tid)
    if task["status"] != "running" or not task["needs_fix"]:
        raise Refused("고칠 것이 없거나 이미 요청했습니다.")
    run = last_run(task, "implement")
    check_machine(run)
    k = key(slug, tid, run)
    w = config.workers().get(k)
    if not w or not w["handle"] or not Path(w["path"]).is_dir():
        raise Refused("예전 워커가 없습니다. harness task start --replace로 새 워커에게 맡기세요.")
    file = write_local(w["path"], "fix.md", fix_text(store, slug, task))
    config.set_worker(k, {"handle": runner.send(w["handle"], f"{slug} {tid} 수정 요청", file)})
    with edit(store, slug, tid, "수정 요청") as task:
        find_run(task, run["id"])["state"] = "running"
        task["needs_fix"] = False
        log(task, f"수정 요청 {task['fix_rounds']}번째")


def require_finished(slug, tid, run, runner, gone):
    check_machine(run)
    status = "finished" if gone else worker_status(slug, tid, run, runner)
    if status in ("working", "unknown"):
        raise Refused("워커가 아직 일하고 있습니다." if status == "working" else
                      "워커가 끝났는지 확인하지 못했습니다. 직접 확인한 뒤 --gone을 붙이세요.")


def check_pr(project, task, info):
    if info["state"] != "OPEN":
        raise Refused(f"열린 PR이 아닙니다: {info['state']}")
    if info["headRefName"] != task["branch"] or info["baseRefName"] != project["base_branch"]:
        raise Refused(f"이 작업의 PR이 아닙니다. {task['branch']}에서 {project['base_branch']}로 가는 PR이어야 합니다.")


def finish(store, slug, tid, runner, pr=None, gone=False):
    project, task = projects.get(store, slug), get(store, slug, tid)
    if task["status"] != "running":
        raise Refused(f"{tid}는 하고 있는 작업이 아닙니다: {task['status']}")
    if task["needs_fix"]:
        raise Refused(f"아직 수정을 요청하지 않았습니다. harness task retry {slug} {tid}")
    run = last_run(task, "implement")
    require_finished(slug, tid, run, runner, gone)
    path = (config.workers().get(key(slug, tid, run)) or {}).get("path")
    if not path or not Path(path).is_dir():
        raise Refused("워커의 작업 폴더를 찾지 못했습니다.")
    report = head = None
    if task["kind"] == "report":
        f = Path(path) / ".harness" / "report.md"
        if not f.exists() or not f.read_text(encoding="utf-8").strip():
            raise Refused("보고서가 없습니다. 워커가 .harness/report.md에 써야 합니다.")
        report = f.read_text(encoding="utf-8")
        if task["fix_note"] is None and task["report_file"] and report == store.read(f"projects/{slug}/{task['report_file']}")["text"]:
            raise Refused("보고서가 바뀌지 않았습니다.")
    else:
        if pr is None:
            raise HarnessError("--pr <번호>가 필요합니다.")
        info = github.pull_request(project["repo"], pr)
        check_pr(project, task, info)
        head = info["headRefOid"]
        if head == task["rejected_head"]:
            raise Refused("검증에서 떨어진 커밋 그대로입니다. 고친 커밋을 올려야 합니다.")
        if run_git(path, "status", "--porcelain").stdout.strip():
            raise Refused(f"커밋하지 않은 변경이 있습니다: {path}")
        if run_git(path, "rev-parse", "HEAD").stdout.strip() != head:
            raise Refused("작업 폴더와 PR의 커밋이 다릅니다. 올리지 않은 커밋이 있는지 확인하세요.")
    with store.transaction(f"task: {slug} {tid} 완료 기록") as tx:
        task = _require(tx.read(rel(slug, tid)), tid)
        if last_run(task, "implement")["id"] != run["id"]:
            raise Refused("그사이 워커가 바뀌었습니다. 다시 확인하세요.")
        find_run(task, run["id"])["state"] = "finished"
        if report is not None:
            task["report_file"] = f"reports/{tid}-{task['fix_rounds'] + 1}.json"
            tx.write(f"projects/{slug}/{task['report_file']}", {"schema": SCHEMA, "task": tid, "text": report})
        task.update(pr=pr, head=head, verdict=None)
        move(store, slug, task, "verifying", "구현 완료")
        tx.write(rel(slug, tid), task)


def clean_up(store, slug, task, runner, role=None):
    """끝난 워커의 폴더를 정리한다. 지우지 못한 것은 이유를 돌려준다."""
    notes, done = [], set()
    for run in task["runs"]:
        if role not in (None, run["role"]) or run["machine"] != config.machine():
            continue
        k = key(slug, task["id"], run)
        w = config.workers().get(k)
        if not w:
            continue
        if w["path"] not in done and Path(w["path"]).is_dir():
            if run_git(w["path"], "status", "--porcelain").stdout.strip():
                notes.append(f"커밋하지 않은 변경이 있어 남겨 둡니다: {w['path']}")
                continue
            repo, branch = config.local_path(slug), run_git(w["path"], "branch", "--show-current").stdout.strip()
            same = run_git(w["path"], "rev-parse", "HEAD").stdout.strip() == run["head"]
            try:
                runner.remove(repo, w["path"])
            except HarnessError as e:
                notes.append(f"작업 폴더를 지우지 못했습니다. 나중에 harness task clean {slug} {task['id']}: {w['path']}: {e}")
                continue
            if run["role"] == "verify" and same and branch.startswith("verify/"):
                run_git(repo, "branch", "-D", branch, check=False)  # 새 커밋이 없는 검증용 이름표
        done.add(w["path"])
        config.drop_worker(k)
    return notes


def cancel(store, slug, tid, runner, reason):
    if not reason.strip():
        raise HarnessError("그만두는 이유를 적으세요.")
    task = get(store, slug, tid)
    if task["status"] in CLOSED:
        raise Refused(f"이미 끝난 작업입니다: {task['status']}")
    for run in task["runs"]:
        if run["state"] in LIVE:
            stop_run(slug, tid, run, runner, gone=False)
    with edit(store, slug, tid, "그만둠") as task:
        for run in task["runs"]:
            run["state"] = "failed" if run["state"] in LIVE else run["state"]
        move(store, slug, task, "cancelled", f"그만둠: {reason.strip()}")
    return clean_up(store, slug, task, runner)


def clean(store, slug, tid, runner):
    task = get(store, slug, tid)
    if task["status"] not in CLOSED:
        raise Refused("끝난 작업만 정리합니다.")
    return clean_up(store, slug, task, runner)


def done(store, slug, tid, runner):
    """병합된 커밋이 판정한 커밋인지 확인하고 닫는다. (새 상태, 안내)를 돌려준다."""
    project, task = projects.get(store, slug), get(store, slug, tid)
    if task["status"] in CLOSED:
        raise Refused(f"이미 끝난 작업입니다: {task['status']}")
    info = None
    if task["kind"] == "change":
        if not task["pr"]:
            raise Refused("아직 PR이 없습니다.")
        info = github.pull_request(project["repo"], task["pr"])
        if info["state"] == "CLOSED":
            raise Refused("병합하지 않고 닫은 PR입니다. 그만두려면 harness task cancel을 쓰세요.")
    with edit(store, slug, tid, "마무리") as task:
        judged = task["status"] == "passed" and task["verdict"]
        if not info:
            if not judged:
                raise Refused("검증을 통과한 뒤에 마무리할 수 있습니다.")
            move(store, slug, task, "done", "보고서 전달")
        elif info["state"] == "MERGED":
            same = judged and task["verdict"]["head"] == info["headRefOid"]
            move(store, slug, task, "done" if same else "merged_unverified", "병합 확인" if same else "검증 없이 병합됨")
            task["head"] = info["headRefOid"]
        elif judged and task["verdict"]["head"] != info["headRefOid"]:
            move(store, slug, task, "verifying", "판정 뒤 커밋이 바뀜")
            task.update(head=info["headRefOid"], verdict=None)
        else:
            raise Refused("아직 병합되지 않았습니다. 병합은 사용자가 합니다.")
    if task["status"] not in CLOSED:
        return task["status"], []
    for run in task["runs"]:
        if run["state"] in LIVE and run["machine"] == config.machine():
            try:
                stop_run(slug, tid, run, runner, gone=False)
            except Refused as e:
                return task["status"], [str(e)]
    return task["status"], clean_up(store, slug, task, runner)
