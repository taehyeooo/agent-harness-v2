"""지난 실수에서 규칙을 배운다. 사용자가 승인한 것만 지시문에 넣는다."""
import re

from harness import decisions, projects, tasks
from harness.store import HarnessError, Refused, SCHEMA

CAUSES = {"red": "검증에서 떨어짐", "reject": "사용자가 되돌려 보냄", "issue": "사용자가 문제를 제기함"}
ANSWERS = {"approve": "approved", "drop": "dropped"}


def rel(slug, lid):
    if not re.fullmatch(r"L[1-9]\d*", lid):
        raise HarnessError(f"규칙 번호는 L1처럼 적습니다: {lid}")
    projects.rel(slug)
    return f"projects/{slug}/lessons/{lid}.json"


def lessons(store, slug):
    return sorted((store.read(f) for f in store.files(f"{slug}/lessons/L*.json")), key=lambda x: int(x["id"][1:]))


def propose(store, slug, data):
    """cause, task, evidence, rule, where를 받는다. where는 나중에 규칙을 옮겨 적을 레포 문서다."""
    if not isinstance(data, dict) or set(data) - {"task"} != {"cause", "evidence", "rule", "where"}:
        raise HarnessError("규칙 초안에는 cause, evidence, rule, where를 적습니다. 작업에서 나왔으면 task도 적습니다.")
    if not all(isinstance(data[k], str) and data[k].strip() for k in data):
        raise HarnessError("규칙 초안에 빈칸이 있습니다.")
    if data["cause"] not in CAUSES:
        raise HarnessError(f"cause는 {', '.join(CAUSES)} 중 하나입니다.")
    where = projects.clean_path(data["where"])
    if data.get("task"):
        tasks.get(store, slug, data["task"])
    with store.transaction(f"lesson: {slug} 규칙 초안") as tx:
        projects.require(tx.read(projects.rel(slug)), slug)
        rows = lessons(store, slug)
        if same := next((r for r in rows if r["rule"] == data["rule"].strip()), None):
            raise Refused(f"이미 있는 규칙입니다: {same['id']} {same['status']}")
        lid = f"L{max([int(r['id'][1:]) for r in rows], default=0) + 1}"
        tx.write(rel(slug, lid), {"schema": SCHEMA, "id": lid, "status": "proposed", "cause": data["cause"], "task": data.get("task"),
                                  "evidence": data["evidence"].strip(), "rule": data["rule"].strip(), "where": where,
                                  "at": tasks.now(), "pr": None})
    return lid


def _change(store, slug, lid, need, message, **fields):
    with store.transaction(f"lesson: {slug} {lid} {message}") as tx:
        row = tx.read(rel(slug, lid))
        if not row:
            raise Refused(f"없는 규칙입니다: {lid}")
        if row["status"] != need:
            raise Refused(f"{lid}는 {row['status']} 상태입니다.")
        tx.write(rel(slug, lid), {**row, **fields})


def answer(store, slug, lid, text):
    if text not in ANSWERS:
        raise HarnessError(f"답은 {', '.join(ANSWERS)} 중 하나입니다.")
    _change(store, slug, lid, "proposed", "답", status=ANSWERS[text])


def applied(store, slug, lid, pr):
    """레포 문서에 옮겨 적었다. 이제 워커가 문서에서 읽으므로 지시문에는 넣지 않는다."""
    _change(store, slug, lid, "approved", "문서에 반영", status="applied", pr=pr)


def approved(store, slug):
    return [r["rule"] for r in lessons(store, slug) if r["status"] == "approved"]


def candidates(store, slug):
    """아직 규칙 초안을 만들지 않은 실패. 초안은 매니저가 쓰고 사용자가 정한다."""
    done = {(r["task"], r["cause"]) for r in lessons(store, slug)}
    rows = []
    for file in store.files(f"{slug}/reviews/T*.json"):
        review = store.read(file)
        rows += [{"task": review["task"], "cause": "red", "evidence": f["summary"]} for f in review["findings"] if f["severity"] == "high"]
        if not any(f["severity"] == "high" for f in review["findings"]):
            rows += [{"task": review["task"], "cause": "red", "evidence": f"{c['id']}: {c['evidence']}"}
                     for c in review["checks"] if c["result"] == "fail"]
    rows += [{"task": d["task"], "cause": "reject", "evidence": d["answer"]}
             for _, d in decisions.all_decisions(store, slug) if d["effect"] == "reject"]
    return [r for r in rows if (r["task"], r["cause"]) not in done]
