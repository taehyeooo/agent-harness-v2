"""작업 등록, 상태 전이, 워커 시작과 완료."""
import re
from datetime import datetime
from pathlib import Path, PurePosixPath

from harness import brief, config, decisions, github, guard_hook, learn, projects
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
    "blocked": {"running", "verifying", "passed", "done"},  # done은 묻는 사이에 병합됐을 때
}
AGENTS = ("claude",)  # 실행 전 검사가 막을 수 있는 것을 확인한 에이전트만 둔다
LIVE = {"starting", "running"}
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9/_.#+-]*")
FIELDS = {"title": str, "goal": str, "kind": str, "constraints": list, "owned_paths": list, "measures": list,
          "references": list, "scenarios": list, "no_scenario_reason": str, "agent": str, "branch": str}
PRIVATE = re.compile(r"\.env.*|.*\.(pem|key|p8|p12|jks|keystore)", re.I)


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


def check_agent(agent):
    if agent not in AGENTS:
        raise Refused(f"{agent}에는 일을 맡길 수 없습니다. 실행 전 검사를 확인한 에이전트만 씁니다: {', '.join(AGENTS)}")
    return agent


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
    if agent := data.get("agent"):
        check_agent(agent)
    branch = data.get("branch")
    if branch and (not BRANCH.fullmatch(branch) or ".." in branch or branch.endswith((".lock", "/", "."))
                   or branch in ("main", project["base_branch"])):
        raise HarnessError(f"쓸 수 없는 브랜치 이름입니다: {branch}")
    return {
        "schema": SCHEMA, "id": None, "title": data["title"].strip(), "kind": kind, "status": "todo",
        "goal": data["goal"].strip(), "constraints": _texts(data, "constraints"),
        "owned_paths": [projects.clean_path(p) for p in _texts(data, "owned_paths", need=kind == "change")],
        "measures": measures, "references": _texts(data, "references"), "scenarios": scenarios,
        "no_scenario_reason": reason or None, "agent": agent, "branch": branch, "runs": [], "request": None, "pr": None, "head": None,
        "report_file": None, "fix_rounds": 0, "extra_rounds": 0, "rejected": [], "blocked_by": None, "verdict": None, "history": [],
    }


def next_id(store, slug):
    return f"T{max([int(t['id'][1:]) for _, t in all_tasks(store, slug)], default=0) + 1}"


def add(store, slug, data):
    with store.transaction(f"task: {slug} 작업 등록") as tx:
        project = projects.require(tx.read(projects.rel(slug)), slug)
        task = build(data, project)
        task["id"] = next_id(store, slug)
        task["branch"] = task["branch"] or f"work/{slug}-{task['id'].lower()}"
        if any(t["branch"] == task["branch"] for _, t in all_tasks(store, slug)):
            raise HarnessError(f"다른 작업이 쓰는 브랜치입니다: {task['branch']}")
        log(task, "등록")
        tx.write(rel(slug, task["id"]), task)
    return task["id"]


ADOPT_FIELDS = {"title", "goal", "constraints", "measures", "references", "scenarios", "no_scenario_reason"}


def adopt(store, slug, info, paths, data=None):
    """직접 연 세션이 올린 PR을 검증할 작업으로 등록한다. 이미 등록한 PR이면 새 커밋을 다시 검증하게 한다."""
    pr, head = info["number"], info["headRefOid"]
    if info["state"] != "OPEN":
        raise Refused(f"열린 PR이 아닙니다: {info['state']}")
    if info.get("isCrossRepository"):
        raise Refused("다른 레포에서 온 PR입니다. 모르는 코드를 이 기기에서 실행하게 되므로 검증하지 않습니다.")
    if data is not None and (not isinstance(data, dict) or set(data) - ADOPT_FIELDS):
        raise HarnessError(f"PR 검증 파일에는 {', '.join(sorted(ADOPT_FIELDS))}만 적습니다.")
    with store.transaction(f"task: {slug} PR #{pr} 검증 등록") as tx:
        project = projects.require(tx.read(projects.rel(slug)), slug)
        if info["baseRefName"] != project["base_branch"]:
            raise Refused(f"{info['baseRefName']} 위에 쌓은 PR입니다. 앞 PR이 병합된 뒤 기준을 {project['base_branch']}로 바꾸고 검증하세요.")
        rows = [t for _, t in all_tasks(store, slug)]
        live = [t for t in rows if t["status"] not in CLOSED]
        task = next((t for t in live if t["pr"] == pr), None) or next((t for t in live if t["branch"] == info["headRefName"]), None)
        if task:
            check_again(slug, task, pr, head, data)
            task["branch"] = info["headRefName"]
            if task["status"] != "verifying":
                move(store, slug, task, "verifying", "고친 커밋을 다시 검증")
                task.update(head=head, verdict=None, request=None, owned_paths=paths)
        else:
            task = build({**adopted_defaults(project, info, data or {}), **(data or {}), "owned_paths": ["."]}, project)
            task.update(id=next_id(store, slug), adopted=True, branch=info["headRefName"], pr=pr, head=head, owned_paths=paths)
            # 그만두고 다시 등록해도 떨어진 커밋과 고친 횟수는 남는다. 마지막 작업만 봐야 그 뒤에 기각한 것이 되살아나지 않는다
            if old := [t for t in rows if t["pr"] == pr or t["head"] == head or head in rejected(t)]:
                task.update({k: old[-1][k] for k in ("fix_rounds", "extra_rounds")}, rejected=rejected(old[-1]))
                if head in task["rejected"]:
                    first = next(t["id"] for t in rows if head in rejected(t))
                    raise Refused(f"{first}에서 이미 검증에 떨어진 커밋입니다. 고친 커밋을 올려야 합니다. 지적은 harness verify show {slug} {first}로 봅니다.")
            check_room(store, slug, task)
            task["status"] = "verifying"
            log(task, f"직접 연 세션의 PR #{pr} 등록")
        tx.write(rel(slug, task["id"]), task)
    return task["id"]


def adopted_defaults(project, info, data):
    """재는 방법을 따로 주지 않으면 프로젝트의 테스트와, 검증 워커가 고르는 문제 상황으로 잰다."""
    out = {"title": " ".join(info["title"].split()), "goal": f"PR #{info['number']}의 제목과 본문이 약속한 것이 실제로 된다."}
    if "measures" not in data:
        if not project["test_command"]:
            raise HarnessError(f"테스트 명령이 없어 잴 수 없습니다. harness project set {project['slug']} --test-command <명령>으로 적거나 --file에 measures를 적으세요.")
        out["measures"] = [{"command": project["test_command"], "target": "모두 통과"}]
    if "scenarios" not in data and "no_scenario_reason" not in data:
        out["scenarios"] = [{"kind": "문제", "do": "이 PR이 바꾼 동작이 가장 잘못되기 쉬운 상황을 하나 이상 골라 직접 만든다. 고른 상황과 이유를 evidence에 적는다",
                             "expect": "잘못된 결과가 나오지 않는다"}]
    return out


def check_again(slug, task, pr, head, data):
    tid = task["id"]
    if not task.get("adopted"):
        raise Refused(f"하네스가 맡긴 {tid}의 브랜치입니다. harness status {slug}가 알려 주는 대로 하세요.")
    if task["pr"] != pr:
        raise Refused(f"{tid}가 같은 브랜치의 PR #{task['pr']}로 등록돼 있습니다. 그 PR을 병합했으면 harness task done {slug} {tid}, 아니면 harness task cancel {slug} {tid}로 끝낸 뒤 다시 하세요.")
    if task["status"] != "blocked" and head in rejected(task):
        raise Refused(f"검증에서 떨어진 커밋 그대로입니다. 고친 커밋을 올려야 합니다. 지적은 harness task retry {slug} {tid}로 봅니다.\n"
                      f"지적이나 재는 방법이 틀렸으면 그만두지 말고 harness decision ask {slug} --task {tid}로 사용자에게 기각할지 먼저 물으세요.")
    if data is not None:
        raise Refused(f"이미 {tid}로 등록했습니다. 재는 방법을 바꾸려면 harness task cancel {slug} {tid}로 그만둔 뒤 다시 하세요.")
    if task["status"] == "blocked":
        raise Refused(f"{tid}는 결정을 기다립니다. harness status {slug}가 알려 주는 대로 하세요.")
    if task["status"] == "passed" and task["head"] == head:
        raise Refused(f"{tid}는 이 커밋으로 이미 검증을 통과했습니다.")


# 상태 전이

def log(task, event):
    task["history"].append({"at": now(), "event": event})


def overlaps(a, b):
    """한쪽 경로가 다른 쪽을 품으면 겹친다. macOS와 Windows를 생각해 대소문자는 구분하지 않는다."""
    a, b = (PurePosixPath(p.casefold()).parts for p in (a, b))
    n = min(len(a), len(b))
    return a[:n] == b[:n]


def busy(task):
    """결정을 기다려도 세션이 살아 있으면 파일을 고칠 수 있으므로 자리를 차지한다."""
    return task["status"] in ACTIVE or (task["status"] == "blocked" and any(r["state"] in LIVE for r in task["runs"]))


def check_merged(store, slug, task):
    """앞 작업의 코드가 아직 기준 브랜치에 없으면 새로 시작하지 않는다. 막힌 작업은 PR 번호를 적기 전일 수도 있다.
    처음 시작할 때만 본다. 하던 작업까지 막으면 서로 기다리다 둘 다 멈출 수 있다."""
    if task["kind"] != "change":
        return
    for _, t in all_tasks(store, slug):
        if t["id"] == task["id"] or t["kind"] != "change" or t["status"] not in ("passed", "blocked"):
            continue
        for a in task["owned_paths"]:
            for b in t["owned_paths"]:
                if overlaps(a, b):
                    pr, close = (f" PR #{t['pr']}", f"고 PR #{t['pr']}를 닫으세요") if t["pr"] else ("", "세요")
                    how = (f"{t['id']}는 막혀 있습니다. harness status가 알려 주는 대로 풀어서 끝내세요. PR을 이미 병합했으면" if t["status"] == "blocked"
                           else "병합하고") + f" harness task done {slug} {t['id']}로 마무리한 뒤 시작하세요."
                    raise Refused(f"{t['id']}{pr}가 같은 파일을 맡았고 아직 끝나지 않았습니다: {a}, {b}\n"
                                  f"{how}\n병합하지 않을 거면 harness task cancel {slug} {t['id']}로 그만두{close}.")


def check_room(store, slug, task):
    active = [(s, t) for s, t in all_tasks(store) if busy(t) and (s, t["id"]) != (slug, task["id"])]
    if len(active) >= MAX_ACTIVE:
        raise Refused(f"이미 {len(active)}개를 하고 있습니다. 동시에 최대 {MAX_ACTIVE}개까지 합니다.")
    for s, t in active:
        for a in task["owned_paths"]:
            for b in t["owned_paths"]:
                # 이미 올린 PR은 겹쳐도 검증한다. 그 PR 때문에 새 작업은 기다리지만 하던 작업은 멈추지 않는다
                free = task.get("adopted") or (t.get("adopted") and task["status"] != "todo")
                if s == slug and not free and overlaps(a, b):
                    raise Refused(f"{t['id']}가 같은 파일을 맡고 있습니다: {a}, {b}")


def move(store, slug, task, status, event):
    """잠금 안에서만 부른다."""
    if task["status"] in CLOSED or status not in MOVES[task["status"]] | {"cancelled", "merged_unverified"}:
        raise Refused(f"{task['id']}는 {task['status']}에서 {status}로 바꿀 수 없습니다.")
    if status in ACTIVE and task["status"] not in ACTIVE:
        check_room(store, slug, task)
        if task["status"] == "todo":
            check_merged(store, slug, task)
    task["status"] = status
    if status in CLOSED:
        task["blocked_by"] = task["request"] = None
    log(task, event)


def fixes_left(task):
    return MAX_FIXES + task["extra_rounds"] - task["fix_rounds"]


def request_fix(task):
    """워커가 고쳐야 한다고 적는다. 실제로 보내는 것은 deliver나 새 워커다."""
    task.update(fix_rounds=task["fix_rounds"] + 1, request={"kind": "fix", "note": None, "decisions": []})


def failed(task):
    """검증에서 떨어진 판정이 남아 있다. 사용자가 기각한 것은 빼고 본다."""
    return bool(task["verdict"]) and task["verdict"]["review"]["grade"] == "red" and not task["verdict"].get("dismissed")


def rejected(task):
    """떨어진 커밋이나 보고서 모두. 예전에는 마지막 하나만 글자로 적었다."""
    old = task["rejected"] or []
    return [old] if isinstance(old, str) else old


def reject(task):
    task["rejected"] = [*rejected(task), result_of(task)]


def result_of(task):
    """검증 대상. 커밋이나 보고서 파일이다."""
    return task["head"] or task["report_file"]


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
           "runner": runner.name, "agent": agent, "head": head, "started_at": now()}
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
    if gone or (not w and run["state"] not in LIVE):
        return
    if not w or not end_session(w, runner):
        raise Refused("워커가 멈췄는지 확인하지 못했습니다. 직접 확인한 뒤 --gone을 붙이세요.")


def end_session(w, runner):
    """세션이 없거나 멈춘 것을 확인하면 참."""
    if not w["path"]:  # 폴더를 만들기 전이라 세션도 없다
        return True
    try:
        handle = w["handle"] or runner.find(w["path"])
        return not handle or runner.stop(handle)
    except HarnessError:
        return False


def open_runs(slug, task, here=False):
    """세션이 남아 있을 수 있는 실행. 답을 보내다가 꺼지면 끝났다고 적혀 있어도 세션은 다시 일하고 있다. here면 이 기기의 것만이다."""
    known = config.workers()
    return [r for r in task["runs"] if (r["state"] in LIVE or key(slug, task["id"], r) in known) and not (here and r["machine"] != config.machine())]


def orphans(slug, task):
    """이 작업이 만들었지만 기록에 없는 작업 폴더. 시작하다 실패하면 남는다. 이름과 브랜치가 모두 하네스가 지은 모양일 때만이다."""
    try:
        repo = config.local_path(slug)
    except Refused:
        return []
    name, found, path = f"{slug}-{task['id'].lower()}", [], None
    known = {Path(w["path"]).resolve() for w in config.workers().values() if w["path"]}
    for line in run_git(repo, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            path = Path(line[9:])
        elif line.startswith("branch refs/heads/") and path.is_dir() and path.resolve() not in {*known, Path(repo).resolve()}:
            branch = line[18:]
            if (re.fullmatch(rf"{re.escape(name)}(-\d+)?", path.name) and re.fullmatch(rf"{re.escape(task['branch'])}(-\d+)?", branch)
                    or re.fullmatch(rf"{re.escape(name)}-run-\d+(-\d+)?", path.name) and re.fullmatch(rf"verify/{re.escape(name)}-run-\d+(-\d+)?", branch)):
                found.append(str(path))
    return found


def branch_folder(repo, branch):
    """이 브랜치를 이미 펼쳐 둔 작업 폴더. 시작하다 실패한 폴더를 이어 쓴다."""
    path = None
    for line in run_git(repo, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            path = str(Path(line[9:]))  # Windows에서 git은 /로 적는다
        elif line == f"branch refs/heads/{branch}":
            if Path(path).resolve() == Path(repo).resolve():
                raise Refused(f"원본 폴더가 {branch} 브랜치를 쓰고 있습니다. 다른 브랜치로 바꾼 뒤 다시 하세요.")
            if Path(path).is_dir():
                return path
            run_git(repo, "worktree", "remove", path)  # 폴더가 이미 사라졌다. git 기록만 지운다
    return None


def base_ref(repo, base):
    """원격이 있으면 최신 원격 브랜치에서 시작한다."""
    if run_git(repo, "remote", "get-url", "origin", check=False).returncode:
        return base
    run_git(repo, "fetch", "-q", "origin", base)
    return f"origin/{base}"


def local_folder(path):
    """작업 폴더의 .harness. 브랜치에 커밋된 것이면 다른 워커가 내용을 바꿔치기할 수 있으므로 쓰지 않는다."""
    d = Path(path) / ".harness"
    if d.is_symlink() or run_git(path, "ls-files", "--", ":(icase).harness").stdout.strip():
        raise Refused("브랜치에 .harness가 커밋돼 있습니다. 하네스가 쓰는 폴더이니 git에서 빼세요.")
    return d


def write_local(path, name, text):
    """작업 폴더의 .harness/에 쓴다. git이 무시하게 한다."""
    d = local_folder(path)
    exclude = Path(path, run_git(path, "rev-parse", "--git-path", "info/exclude").stdout.strip())
    exclude.parent.mkdir(parents=True, exist_ok=True)
    old = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if "/.harness/" not in old.splitlines():
        exclude.write_text(old + ("" if old.endswith("\n") or not old else "\n") + "/.harness/\n", encoding="utf-8")
    f = d / name
    d.mkdir(exist_ok=True)
    if f.is_symlink():  # 링크를 따라가 폴더 밖에 쓰지 않는다
        f.unlink()
    f.write_text(text, encoding="utf-8", newline="\n")
    return f


def launch(store, slug, task, run, runner, text, folder, extra=None):
    """작업 폴더, 워커 목록, 지시문을 준비한 뒤 세션을 띄운다. folder()는 작업 폴더 경로를 준다.

    준비하는 동안 다른 명령이 이 실행을 바꾸거나 그만두게 할 수 있다. 그러면 자기 세션을 멈추고 물러난다.
    """
    tid, k = task["id"], key(slug, task["id"], run)
    w = {"path": None, "role": run["role"], "runner": runner.name, "handle": None}

    def check_mine():
        if find_run(get(store, slug, tid), run["id"])["state"] != "starting":
            raise Refused("시작하는 동안 다른 명령이 이 작업을 바꿨습니다.")
    config.set_worker(k, w)
    tried = False
    try:
        path = w["path"] = folder()
        config.set_worker(k, w)
        check_mine()  # 같은 폴더를 새 워커가 쓰고 있으면 건드리지 않는다
        report = local_folder(path) / "report.md"
        if report.exists():  # 예전 워커의 보고서를 새 결과로 착각하지 않게 한다
            report.replace(report.with_name(f"report-before-{run['id']}.md"))
        for name, content in (extra or {}).items():
            write_local(path, name, content)
        file = write_local(path, "brief.md", text)
        guard_hook.prepare(slug, path)
        check_mine()
        tried = True
        w["handle"] = runner.start(path, file, f"{slug} {tid} {task['title']}", run["agent"])
        config.set_worker(k, w)
        with edit(store, slug, tid, "워커 실행 중") as task:
            mine = find_run(task, run["id"])
            if mine["state"] != "starting":
                raise Refused("시작하는 동안 다른 명령이 이 작업을 바꿨습니다.")
            mine["state"] = "running"
    except Exception as e:
        now_task = get(store, slug, tid)
        # 번호를 모르면 폴더로 찾는데, 새 워커가 그 폴더를 쓰면 누구의 세션인지 알 수 없다
        taken = run["role"] == "implement" and not w["handle"] and any(r["state"] in LIVE and r["id"] != run["id"] and r["role"] == run["role"] for r in now_task["runs"])
        stopped = not tried or (not taken and end_session(w, runner))
        with edit(store, slug, tid, "시작 실패") as task:
            mine, was_mine = find_run(task, run["id"]), False
            if mine["state"] == "starting" and stopped:
                mine["state"], was_mine = "failed", True
            log(task, f"{run['id']} 시작 실패")
            if was_mine and task["status"] == "running" and not any(r["state"] in ("replaced", "finished") for r in task["runs"]):
                move(store, slug, task, "todo", "다시 시작할 수 있음")
        if not stopped:
            raise Refused(f"워커를 시작하다 실패했고 세션이 남았는지 확인하지 못했습니다. 직접 확인한 뒤 --replace로 다시 시작하세요.\n{e}") from e
        if not was_mine:  # 다른 명령이 이 작업을 맡았다
            if task["status"] not in CLOSED:
                if run["role"] == "implement":  # 폴더는 새 워커가 이어 쓴다. 검증 폴더는 따로라 기록을 남겨 두고 나중에 지운다
                    config.drop_worker(k)
                raise
            # 그만둔 쪽은 이 폴더를 몰랐다. 방금 만든 폴더만 지우고, 이어 쓰던 폴더는 그만둔 작업이면 남긴다
            fresh = run["role"] == "verify" or sum(r["role"] == "implement" for r in task["runs"]) == 1
            notes = clean_up(store, slug, task, runner, role=run["role"], folders=fresh or task["status"] != "cancelled")
            raise Refused("\n".join([str(e), *notes])) from e
        raise HarnessError(f"워커를 시작하지 못했습니다. 작업 폴더는 다음 시작 때 이어 씁니다.\n{e}") from e


def start(store, slug, tid, runner, replace=False, gone=False):
    project = projects.get(store, slug)
    repo = config.local_path(slug)
    task = get(store, slug, tid)
    agent = check_agent(task["agent"] or config.default_agent())  # 예전 워커를 멈추기 전에 확인한다
    old = last_run(task, "implement")
    if task.get("adopted"):
        raise Refused(f"직접 연 세션의 PR입니다. 그 세션이 고친 뒤 harness verify pr {slug} {task['pr']}")
    if replace:
        if task["status"] != "running" or not old:
            raise Refused("하고 있는 작업만 새 워커로 바꿀 수 있습니다.")
        guard_hook.check(slug)  # 새 워커를 못 띄울 상태면 돌던 워커를 멈추지 않는다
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
        run = new_run(task, "implement", runner, agent)

    def folder():
        return branch_folder(repo, task["branch"]) or runner.prepare(
            repo, f"{slug}-{tid.lower()}", task["branch"], base_ref(repo, project["base_branch"]))
    text = brief.implement(project, task, decisions.settled(store, slug, tid), continued=len(task["runs"]) > 1,
                           rules=learn.approved(store, slug))
    if failed(task) or (task["request"] and task["request"]["kind"] == "fix"):
        text += "\n" + fix_text(store, slug, task)
    launch(store, slug, task, run, runner, text, folder)
    if replace:
        config.drop_worker(key(slug, tid, old))
    if task["request"]:
        with edit(store, slug, tid, "요청 전달") as task:
            task["request"] = None  # 새 지시문에 들어 있다
    return run["id"]


def request_text(store, slug, task):
    if task["request"]["kind"] == "fix":
        return fix_text(store, slug, task)
    return f"# 결정이 났다: {task['title']}\n\n아래 답대로 이어서 진행한다.\n\n{task['request']['note']}\n"


def fix_text(store, slug, task):
    from harness import verify  # verify가 이 모듈을 쓴다
    if task.get("adopted"):
        return brief.fill("fix.md", title=task["title"], problems=verify.problems_text(store, slug, task), where="PR 본문에 적는다.",
                          again=f"고친 뒤 아래를 모두 다시 확인한다.\n\n{brief.measures(task)}\n\n{brief.scenarios(task)}",
                          end=f"같은 브랜치에 커밋을 더해 올린 뒤 `harness verify pr {slug} {task['pr']}`를 다시 실행한다. 새 PR을 만들지 않는다.")
    end = ("`.harness/report.md`를 고쳐 쓴다." if task["kind"] == "report" else
           "같은 브랜치에 커밋을 더해 올린다. 새 PR을 만들지 않는다.")
    return brief.fill("fix.md", title=task["title"], problems=verify.problems_text(store, slug, task), end=end, where="적는 곳은 처음 지시문과 같다.",
                      again="목표와 조건은 처음 지시문과 같다. 고친 뒤 처음 지시문의 재는 방법과 상황을 모두 다시 확인한다.")


def deliver(store, slug, tid, runner):
    """답이나 수정 요청을 같은 워커에 보낸다. 보낸 뒤에 기록하므로 중간에 꺼지면 한 번 더 보낼 뿐이다.
    직접 연 세션에는 보낼 수 없으므로 글을 돌려준다."""
    task = get(store, slug, tid)
    if task["status"] != "running" or not task["request"]:
        raise Refused("보낼 것이 없습니다.")
    if task.get("adopted"):
        return request_text(store, slug, task)
    run = last_run(task, "implement")
    check_machine(run)
    check_agent(run["agent"])
    k = key(slug, tid, run)
    w = config.workers().get(k)
    if not w or not w["handle"] or not Path(w["path"]).is_dir():
        raise Refused(f"예전 워커가 없습니다. harness task start {slug} {tid} --replace로 새 워커에게 맡기세요.")
    guard_hook.prepare(slug, w["path"])
    file = write_local(w["path"], "request.md", request_text(store, slug, task))
    sent, handle = task["request"], runner.send(w["handle"], f"{slug} {tid} 이어서 할 일", file)
    with edit(store, slug, tid, "요청 전달") as task:
        if mine := task["status"] == "running" and last_run(task, "implement")["id"] == run["id"]:
            config.set_worker(k, {**w, "handle": handle})
            find_run(task, run["id"])["state"] = "running"
            task["request"] = None if task["request"] == sent else task["request"]
            log(task, "워커에 전달")
    if not mine:  # 멈춤은 오래 걸릴 수 있어 잠금 밖에서 한다
        raise Refused("보내는 동안 다른 명령이 이 작업을 바꿨습니다." + ("" if runner.stop(handle) else " 워커가 멈췄는지 직접 확인하세요."))


def require_finished(slug, tid, run, runner, gone):
    check_machine(run)
    status = "finished" if gone else worker_status(slug, tid, run, runner)
    if status in ("working", "unknown"):
        raise Refused("워커가 아직 일하고 있습니다." if status == "working" else
                      "워커가 끝났는지 확인하지 못했습니다. 직접 확인한 뒤 --gone을 붙이세요.")
    if status == "failed":
        command = "verify" if run["role"] == "verify" else "task"
        raise Refused(f"워커가 일을 끝내지 못했습니다. harness {command} start {slug} {tid} --replace로 이어 가세요.")


def check_pr(project, task, info):
    if info["state"] != "OPEN":
        raise Refused(f"열린 PR이 아닙니다: {info['state']}")
    if info["headRefName"] != task["branch"] or info["baseRefName"] != project["base_branch"]:
        raise Refused(f"이 작업의 PR이 아닙니다. {task['branch']}에서 {project['base_branch']}로 가는 PR이어야 합니다.")


def finish(store, slug, tid, runner, pr=None, gone=False):
    project, task = projects.get(store, slug), get(store, slug, tid)
    if task["status"] != "running":
        raise Refused(f"{tid}는 하고 있는 작업이 아닙니다: {task['status']}")
    if task.get("adopted"):
        raise Refused(f"직접 연 세션의 PR입니다. 고친 뒤에는 harness verify pr {slug} {task['pr']}")
    if task["request"]:
        raise Refused(f"아직 워커에 전달하지 않은 것이 있습니다. harness task {'retry' if task['request']['kind'] == 'fix' else 'resume'} {slug} {tid}")
    run = last_run(task, "implement")
    require_finished(slug, tid, run, runner, gone)
    path = (config.workers().get(key(slug, tid, run)) or {}).get("path")
    if not path or not Path(path).is_dir():
        raise Refused("워커의 작업 폴더를 찾지 못했습니다.")
    report, head, folder = None, None, local_folder(path)
    if task["kind"] == "report":
        f = folder / "report.md"
        if not f.exists() or not f.read_text(encoding="utf-8").strip():
            raise Refused("보고서가 없습니다. 워커가 .harness/report.md에 써야 합니다.")
        report = f.read_text(encoding="utf-8")
        if any(report == store.read(f"projects/{slug}/{old}")["text"] for old in rejected(task)):
            raise Refused("검증에서 떨어진 보고서 그대로입니다.")
    else:
        if pr is None:
            raise HarnessError("--pr <번호>가 필요합니다.")
        info = github.pull_request(project["repo"], pr)
        check_pr(project, task, info)
        head = info["headRefOid"]
        if head in rejected(task):
            raise Refused("검증에서 떨어진 커밋 그대로입니다. 고친 커밋을 올려야 합니다.")
        if run_git(path, "status", "--porcelain").stdout.strip():
            raise Refused(f"커밋하지 않은 변경이 있습니다: {path}")
        if run_git(path, "rev-parse", "HEAD").stdout.strip() != head:
            raise Refused("작업 폴더와 PR의 커밋이 다릅니다. 올리지 않은 커밋이 있는지 확인하세요.")
    with store.transaction(f"task: {slug} {tid} 완료 기록") as tx:
        task = _require(tx.read(rel(slug, tid)), tid)
        if task["status"] != "running" or task["request"] or last_run(task, "implement")["id"] != run["id"]:
            raise Refused("그사이 작업 상태가 바뀌었습니다. 다시 확인하세요.")
        find_run(task, run["id"])["state"] = "finished"
        if report is not None:
            number = 1 + int(task["report_file"].rsplit("-", 1)[1][:-5]) if task["report_file"] else 1
            task["report_file"] = f"reports/{tid}-{number}.json"
            tx.write(f"projects/{slug}/{task['report_file']}", {"schema": SCHEMA, "task": tid, "text": report})
        task.update(pr=pr, head=head, verdict=None)
        move(store, slug, task, "verifying", "구현 완료")
        tx.write(rel(slug, tid), task)


def private_files(repo, path):
    """git이 무시하는 설정과 열쇠 파일 가운데 원본 레포 폴더에 같은 내용이 없는 것. 지우면 되찾을 수 없다."""
    found = []
    for line in run_git(path, "status", "--porcelain", "-z", "--ignored").stdout.split("\0"):
        name = line[3:]
        if line.startswith("!! ") and PRIVATE.fullmatch(PurePosixPath(name).name) and (f := Path(path, name)).is_file():
            same = Path(repo, name)
            if not same.is_file() or same.read_bytes() != f.read_bytes():
                found.append(name)
    return found


def unsaved(store, slug, task, path):
    """이 폴더를 지우면 사라지거나 찾기 어려워지는 것."""
    if run_git(path, "status", "--porcelain", "-unormal").stdout.strip():
        return "커밋하지 않은 변경이"
    if found := private_files(config.local_path(slug), path):
        return f"원본 폴더에 없는 설정 파일({', '.join(found)})이"
    known = [projects.get(store, slug)["base_branch"], *filter(None, [task["head"]])]  # head는 GitHub에서 확인한 커밋이다
    known = [c for c in known if not run_git(path, "rev-parse", "-q", "--verify", f"{c}^{{commit}}", check=False).returncode]
    if run_git(path, "rev-list", "-n1", "HEAD", "--not", "--remotes", *known).stdout.strip():
        return "올리지 않은 커밋이"
    saved = {store.read(f)["text"] for f in store.files(f"{slug}/reports/{task['id']}-*.json")}
    for report in Path(path, ".harness").glob("report*.md"):  # 새 워커로 바꿀 때 이름을 바꾼 보고서도 본다
        if (text := report.read_text(encoding="utf-8")).strip() and text not in saved:
            return "기록하지 않은 보고서가"
    return None


def merged(repo, head, project, task):
    """이 커밋까지 모두 기준 브랜치나 병합된 PR에 들어갔는지."""
    known = [base_ref(repo, project["base_branch"]), *filter(None, [task["head"]])]
    return any(not run_git(repo, "merge-base", "--is-ancestor", head, c, check=False).returncode for c in known)


def remove_folder(store, slug, task, runner, path):
    """작업 폴더를 지운다. 남겨야 하면 그 이유를 돌려준다."""
    try:
        repo, project, branch = config.local_path(slug), projects.get(store, slug), run_git(path, "branch", "--show-current").stdout.strip()
        head = run_git(path, "rev-parse", "HEAD").stdout.strip()
        ended = task["status"] in ("done", "merged_unverified")
        reason = unsaved(store, slug, task, path)
        if not reason and ended and not merged(repo, head, project, task):
            reason = "병합되지 않은 커밋이"
        if reason:
            left = close_terminals(runner, path)  # 폴더를 남겨도 빈 터미널은 쌓아 두지 않는다
            return "\n".join(filter(None, [f"{reason} 있어 남겨 둡니다: {path}", left]))
        if busy := runner.close_idle(path):
            return f"무언가 돌고 있을 수 있는 터미널이 있어 남겨 둡니다: {path} ({', '.join(busy)})"
        runner.remove(repo, path)
        # 작업 브랜치는 병합된 것만 지운다
        made = re.fullmatch(rf"verify/{re.escape(slug)}-{re.escape(task['id'].lower())}-run-\d+(-\d+)?", branch)
        if made or ended and re.fullmatch(rf"{re.escape(task['branch'])}(-\d+)?", branch) and branch != project["base_branch"]:
            if run_git(repo, "rev-parse", f"refs/heads/{branch}").stdout.strip() != head:
                return f"확인하는 사이에 커밋이 생겨 브랜치를 남겨 둡니다: {branch}"
            run_git(repo, "branch", "-D", branch, check=False)
    except HarnessError as e:
        return f"작업 폴더를 지우지 못했습니다: {path}: {e}"
    return ""


def halt(store, slug, tid, runner):
    """이 기기에서 도는 세션만 멈춘다. 다른 기기에서 작업을 그만둘 때 쓴다. 기록은 부른 쪽이 고친다."""
    task, notes = get(store, slug, tid), []
    for run in open_runs(slug, task, here=True):
        try:
            stop_run(slug, tid, run, runner, False)
        except Refused as e:
            notes.append(f"{run['id']}: {e}")
    return notes


def clean(store, slug, tid, runner, gone=False, folders=True, cleaned=None):
    """닫힌 작업의 이 기기에 있는 세션을 멈추고 폴더를 정리한다. 하지 못한 것은 이유를 돌려준다. folders가 거짓이면 터미널만 닫는다."""
    task = get(store, slug, tid)
    if task["status"] not in CLOSED:
        raise Refused("끝난 작업만 정리합니다.")
    notes, ended, alive = [], [], []
    for run in open_runs(slug, task, here=True):
        try:
            stop_run(slug, tid, run, runner, gone)
            ended += [run["id"]] if run["state"] in LIVE else []
        except Refused as e:
            alive.append(run["id"])
            notes.append(f"{run['id']}: {e}")
    if ended:
        with edit(store, slug, tid, "세션 정리") as task:
            for run_id in ended:
                find_run(task, run_id)["state"] = "failed"
    notes += clean_up(store, slug, task, runner, keep=alive, folders=folders, cleaned=cleaned, stop=gone)
    for path in orphans(slug, task):
        if reason := remove_folder(store, slug, task, runner, path) if folders else close_terminals(runner, path):
            notes.append(reason)
        elif folders and cleaned is not None:
            cleaned.append(path)
    return notes


def close_terminals(runner, path):
    """폴더는 두고 빈 터미널만 닫는다. 남긴 것이 있으면 이유를 돌려준다."""
    try:
        busy = runner.close_idle(path)
    except HarnessError as e:
        return f"터미널을 닫지 못했습니다: {path}: {e}"
    return f"무언가 돌고 있을 수 있는 터미널은 닫지 않았습니다: {path} ({', '.join(busy)})" if busy else ""


def clean_up(store, slug, task, runner, role=None, keep=(), folders=True, cleaned=None, stop=True):
    """끝난 워커의 폴더를 정리한다. keep은 세션이 살아 있을 수 있는 실행이다. stop이 거짓이면 세션이 멈춘 것을 이미 확인했다. 지우지 못한 것은 이유를 돌려준다."""
    notes, done = [], set()
    for run in task["runs"]:
        if role not in (None, run["role"]) or run["machine"] != config.machine() or run["state"] in LIVE or run["id"] in keep:
            continue
        k = key(slug, task["id"], run)
        w = config.workers().get(k)
        if not w:
            continue
        if w["path"] and w["path"] not in done and Path(w["path"]).is_dir():
            if stop:
                end_session(w, runner)  # 끝난 워커의 터미널은 스스로 닫히지 않는다. 닫히지 않으면 아래에서 남긴다
            if reason := remove_folder(store, slug, task, runner, w["path"]) if folders else close_terminals(runner, w["path"]):
                notes.append(reason)
                continue
            if not folders:
                continue  # 나중에 정리할 수 있게 기록을 남긴다
            if cleaned is not None:
                cleaned.append(w["path"])
        done.add(w["path"])
        config.drop_worker(k)
    return notes


def cancel(store, slug, tid, runner, reason, gone=False, stopped=()):
    """작업을 그만둔다. stopped는 다른 기기에서 멈춘 것을 확인한 실행이다."""
    if not reason.strip():
        raise HarnessError("그만두는 이유를 적으세요.")
    task = get(store, slug, tid)
    if task["status"] in CLOSED:
        raise Refused(f"이미 끝난 작업입니다: {task['status']}. 남은 폴더는 harness task clean {slug} {tid}로 정리합니다.")
    for run in open_runs(slug, task):
        if run["id"] not in stopped:
            stop_run(slug, tid, run, runner, gone)
    with edit(store, slug, tid, "그만둠") as task:
        for run in task["runs"]:
            run["state"] = "failed" if run["state"] in LIVE else run["state"]
        move(store, slug, task, "cancelled", f"그만둠: {reason.strip()}")
    notes = clean(store, slug, tid, runner, gone, folders=False)
    left = {w["path"] for r in task["runs"] if (w := config.workers().get(key(slug, tid, r))) and w["path"] and Path(w["path"]).is_dir()}
    return notes + [f"작업 폴더는 남겨 두었습니다: {p}. 지우려면 harness task clean {slug} {tid}" for p in sorted(left)]


def done(store, slug, tid, runner, gone=False, cleaned=None):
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
        # 통과한 뒤 병합할지 묻는 사이에 사용자가 바로 병합할 수 있다
        passed = "passed" in (task["status"], (task["blocked_by"] or {}).get("from"))
        judged = passed and task["verdict"]
        if not info:
            if task["status"] != "passed":
                raise Refused("검증을 통과한 뒤에 마무리할 수 있습니다.")
            move(store, slug, task, "done", "보고서 전달")
        elif info["state"] == "MERGED":
            same = judged and task["verdict"]["head"] == info["headRefOid"]
            move(store, slug, task, "done" if same else "merged_unverified", "병합 확인" if same else "검증 없이 병합됨")
            task["head"] = info["headRefOid"]
        elif task["status"] == "passed" and task["verdict"]["head"] != info["headRefOid"]:
            move(store, slug, task, "verifying", "판정 뒤 커밋이 바뀜")
            task.update(head=info["headRefOid"], verdict=None)
        else:
            raise Refused("아직 병합되지 않았습니다. 병합은 사용자가 합니다.")
    if task["status"] not in CLOSED:
        return task["status"], []
    return task["status"], clean(store, slug, tid, runner, gone, cleaned=cleaned)
