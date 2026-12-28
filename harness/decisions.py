"""사용자가 정할 결정. 묻는 동안 작업을 막고, 답에 맞게 푼다."""
import re

from harness import brief, projects, tasks
from harness.store import HarnessError, Refused, SCHEMA

EFFECTS = {
    "resume": "작업을 이어 간다",
    "extra_round": "수정 기회를 한 번 더 준다",
    "accept_skip": "확인하지 못한 검사를 받아들인다",
    "dismiss": "지적이 틀렸다고 보고 같은 결과를 다시 검증한다",
    "reject": "통과한 작업을 다시 고치게 한다",
    "cancel": "작업을 그만둔다",
}
RISKS = ("green", "orange", "red")
TEXTS = ("problem", "cause", "impact", "after", "undo")


def rel(slug, did):
    if not re.fullmatch(r"D[1-9]\d*", did):
        raise HarnessError(f"결정 번호는 D1처럼 적습니다: {did}")
    projects.rel(slug)
    return f"projects/{slug}/decisions/{did}.json"


def get(store, slug, did):
    d = store.read(rel(slug, did))
    if not d:
        raise Refused(f"없는 결정입니다: {did}")
    return d


def all_decisions(store, slug=None):
    rows = [(f.split("/")[1], store.read(f)) for f in store.files(f"{slug or '*'}/decisions/D*.json")]
    return sorted(rows, key=lambda r: (r[0], int(r[1]["id"][1:])))


def _filled(value):
    return isinstance(value, str) and value.strip()


def build(data):
    if not isinstance(data, dict) or set(data) != {*TEXTS, "options", "recommended", "reasons"}:
        raise HarnessError("결정에는 problem, cause, impact, options, recommended, reasons, after, undo를 모두 적습니다.")
    if not all(_filled(data[k]) for k in TEXTS):
        raise HarnessError("결정에 빈칸이 있습니다.")
    options, best = data["options"], data["recommended"]
    if not isinstance(options, list) or not 2 <= len(options) <= 4 or not isinstance(best, int) or not 1 <= best <= len(options):
        raise HarnessError("선택지는 2개에서 4개, 추천은 그 번호 중 하나입니다.")
    for n, o in enumerate(options, 1):
        need = {"title", "how", "cost", "risk"} | ({"why_not"} if n != best else set())
        if not isinstance(o, dict) or set(o) - {"effect"} != need or not all(map(_filled, o.values())) or o["risk"] not in RISKS:
            raise HarnessError(f"{n}번 선택지에는 {', '.join(sorted(need))}를 적습니다. risk는 {', '.join(RISKS)} 중 하나입니다.")
        if o.get("effect", "resume") not in EFFECTS:
            raise HarnessError(f"{n}번 선택지의 effect는 {', '.join(EFFECTS)} 중 하나입니다.")
    if not isinstance(data["reasons"], list) or not data["reasons"] or not all(map(_filled, data["reasons"])):
        raise HarnessError("추천한 이유가 하나 이상 필요합니다.")
    return data


def simple(problem, cause, impact, options, reason):
    """첫 선택지를 추천하는 짧은 결정. options는 (이름, 방법, 위험, effect) 목록이다."""
    rows = [{"title": t, "how": h, "cost": "추가 비용 없음", "risk": r, "effect": e, **({"why_not": reason} if n else {})}
            for n, (t, h, r, e) in enumerate(options)]
    return {"problem": problem, "cause": cause, "impact": impact, "options": rows, "recommended": 1, "reasons": [reason],
            "after": "답대로 진행하고 결과를 보고한다", "undo": "쉬움. 다시 정할 수 있다"}


def create(store, slug, tx, data, tid):
    did = f"D{max([int(d['id'][1:]) for _, d in all_decisions(store, slug)], default=0) + 1}"
    tx.write(rel(slug, did), {"schema": SCHEMA, "id": did, "task": tid, **build(data), "asked_at": tasks.now(),
                              "answer": None, "effect": None, "answered_at": None})
    return did


NUMBERED = re.compile(r"([1-9]\d*)(?:\ufe0f?\u20e3|번|[.):](?!\d))?")  # 1, 1️⃣, 1번, 1), 1.
AGREE = re.compile(r"(으?로)?\s*(할게요?|하자|해\s?줘요?|해\s?주세요|가자|갈게요?|진행해?\s?(줘|주세요)?|부탁(해요?|드려요|합니다|드립니다)|선택|좋아요?)?\s*[.!]*")


def picked(d, text):
    """답이 가리키는 선택지. 번호, 번호와 이름, 이름만 쓴 답을 읽는다. 확실하지 않으면 없다고 본다."""
    text = " ".join(text.split())
    m = NUMBERED.match(text)
    options = d["options"] if not m else [d["options"][int(m[1]) - 1]] if int(m[1]) <= len(d["options"]) else []
    rest = text[m.end():].strip() if m else text
    found = [o for o in options if (m and AGREE.fullmatch(rest)) or (rest.startswith(o["title"]) and AGREE.fullmatch(rest[len(o["title"]):].strip()))]
    return found[0] if len(found) == 1 else None


def text_of(d):
    """워커가 읽을 결정. 답이 선택지 번호면 내용을 풀어 준다."""
    o = picked(d, d["answer"])
    a = f"{o['title']}. {o['how']}" if o else d["answer"]
    return f"- 문제: {d['problem']}\n- 사용자의 답: {a}"


def settled(store, slug, tid):
    texts = []
    for _, d in all_decisions(store, slug):
        if d["task"] == tid and d["answer"] is not None:
            texts.append(text_of(d))
            if d.get("dismissed"):
                wrong = brief.problems(store.read(f"projects/{slug}/{d['dismissed']}"))
                texts.append("\n\n".join(["사용자가 아래 지적은 틀렸다고 정했다. 새 근거 없이 다시 지적하거나 고치지 않는다.", *wrong]))
    return texts


def ask(store, slug, data, tid=None, runner=None):
    data, ended = build(data), None
    if tid and runner:
        run = tasks.last_run(tasks.get(store, slug, tid), "implement")
        if run and run["state"] == "running" and tasks.worker_status(slug, tid, run, runner) == "finished":
            ended = run["id"]
    with store.transaction(f"decision: {slug} 결정 요청") as tx:
        projects.require(tx.read(projects.rel(slug)), slug)
        did = create(store, slug, tx, data, tid)
        if tid:
            block(store, slug, tx, tid, did, ended)
    return did


def block(store, slug, tx, tid, did, ended=None):
    """ended는 일을 마치고 쉬는 실행이다. 그 세션은 파일을 고치지 않으므로 자리를 비운다."""
    task = tasks._require(tx.read(tasks.rel(slug, tid)), tid)
    if ended:
        tasks.find_run(task, ended)["state"] = "finished"
    before = task["status"]
    tasks.move(store, slug, task, "blocked", f"사용자 결정 기다림 {did}")
    task["blocked_by"] = {"decision": did, "from": before}
    tx.write(tasks.rel(slug, tid), task)


def answer(store, slug, did, text, effect, runner):
    """effect가 없으면 고른 선택지의 것을 쓴다. 답을 먼저 남긴다. 지금 이어 갈 자리가 없으면 작업은 막힌 채로 두고 이유를 돌려준다."""
    if effect not in (None, *EFFECTS):
        raise HarnessError(f"effect는 {', '.join(EFFECTS)} 중 하나입니다.")
    if not text.strip():
        raise HarnessError("답을 적으세요.")
    with store.transaction(f"decision: {slug} {did} 답") as tx:
        d = tx.read(rel(slug, did))
        if not d:
            raise Refused(f"없는 결정입니다: {did}")
        if d["answer"] is not None:
            raise Refused(f"이미 답한 결정입니다: {did}")
        if not effect and not picked(d, text) and NUMBERED.match(text.strip()):
            raise HarnessError("몇 번을 골랐는지 확실하지 않아 기록하지 않았습니다. 번호만 적거나 --effect를 함께 적으세요.")
        effect = effect or (picked(d, text) or {}).get("effect", "resume")
        if d["task"]:
            task = tasks._require(tx.read(tasks.rel(slug, d["task"])), d["task"])
            check_effect(task, effect)
            if effect == "dismiss":  # 틀린 지적을 규칙으로 배우지 않게 한다
                d["dismissed"] = task["verdict"]["review"]["file"]
        d.update(answer=text.strip(), effect=effect, answered_at=tasks.now())
        tx.write(rel(slug, did), d)
    if not d["task"] or effect == "cancel":
        return []
    try:
        text = resume(store, slug, d["task"], runner)
    except HarnessError as e:
        return [f"답은 기록했지만 아직 이어 갈 수 없습니다. 나중에 harness task resume {slug} {d['task']}\n{e}"]
    return [f"PR을 올린 세션에 아래 글을 전하세요.\n\n{text}"] if text else []


def check_effect(task, effect):
    before = (task["blocked_by"] or {}).get("from")
    if effect == "reject" and before != "passed":
        raise HarnessError("reject는 통과한 작업에만 쓸 수 있습니다.")
    v, failed = task["verdict"], tasks.failed(task)
    if effect == "accept_skip" and (before != "verifying" or not v or failed):
        raise HarnessError("accept_skip은 확인하지 못한 검사만 남은 작업에 쓸 수 있습니다.")
    if effect == "extra_round" and before != "running" and not failed:
        raise HarnessError("extra_round는 검증에서 떨어진 작업에 씁니다. 통과한 작업을 고치려면 reject를 쓰세요.")
    if effect == "dismiss" and not failed:
        raise HarnessError("dismiss는 검증에서 떨어진 작업에 씁니다.")
    if effect == "resume" and before == "verifying" and failed:
        raise HarnessError("검증에서 떨어진 작업입니다. effect는 extra_round, dismiss, cancel 중 하나여야 합니다.")


def resume(store, slug, tid, runner):
    """막힌 작업을 풀고, 워커가 알아야 할 답이 있으면 보낸다. 풀었는데 못 보냈으면 다시 부르면 보낸다.
    직접 연 세션이 맡은 작업이면 전할 글을 돌려준다."""
    task = tasks.get(store, slug, tid)
    if task["status"] != "running" or not task["request"]:
        unblock(store, slug, tid)
    if tasks.get(store, slug, tid)["request"]:
        return tasks.deliver(store, slug, tid, runner)


def unblock(store, slug, tid):
    with store.transaction(f"task: {slug} {tid} 이어 가기") as tx:
        task = tasks._require(tx.read(tasks.rel(slug, tid)), tid)
        if task["status"] != "blocked":
            raise Refused(f"{tid}는 막힌 작업이 아닙니다: {task['status']}")
        d = tx.read(rel(slug, task["blocked_by"]["decision"]))
        if d["answer"] is None:
            raise Refused(f"아직 답이 없습니다: {d['id']}")
        if d["effect"] == "cancel":
            raise Refused("그만두기로 한 작업입니다. harness task cancel을 실행하세요.")
        apply(store, slug, tx, task, d)
        if task["status"] == "running" and d["effect"] != "dismiss" and d["id"] not in (task["request"] or {}).get("decisions", []):
            old = task["request"] or {"kind": "answer", "note": None, "decisions": []}
            task["request"] = {**old, "note": "\n\n".join(filter(None, [old["note"], text_of(d)])),
                               "decisions": [*old["decisions"], d["id"]]}
        task["blocked_by"] = None
        tx.write(tasks.rel(slug, tid), task)


def apply(store, slug, tx, task, d):
    effect, target, verdict = d["effect"], task["blocked_by"]["from"], task["verdict"]
    if effect == "extra_round":
        task["extra_rounds"] += 1
        if target == "verifying":
            tasks.request_fix(task)
        target = "running"
    elif effect == "dismiss":  # 떨어진 결과 그대로 다시 낼 수 있게 한다
        task["rejected"] = [r for r in tasks.rejected(task) if r != tasks.result_of(task)]
        verdict["dismissed"] = True
        old = task["request"]  # 아직 전하지 않은 다른 답은 남긴다
        task["request"] = {**old, "kind": "answer"} if old and old["note"] else None
    elif effect == "reject":
        target = "running"
        if not tasks.fixes_left(task):
            task["extra_rounds"] += 1
        tasks.reject(task)
        tasks.request_fix(task)
    elif effect == "accept_skip":
        target = "passed"
        review = tx.read(f"projects/{slug}/{verdict['review']['file']}")
        verdict["accepted_skips"] = [c["id"] for c in review["checks"] if c["result"] == "skip"]
    tasks.move(store, slug, task, target, f"결정 {d['id']} 반영: {EFFECTS[effect]}")
