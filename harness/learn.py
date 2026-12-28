"""지난 실수에서 규칙을 배운다. 사용자가 승인한 것만 지시문에 넣는다."""
import re

from harness import decisions, github, projects, tasks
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
    """evidence, rule, where와 나온 곳을 받는다. 나온 곳은 learn list가 보여 준 source이고, 사용자가 말한 문제면 없다."""
    need = {"evidence", "rule", "where"}
    if not isinstance(data, dict) or not need <= set(data) <= need | {"source", "task"}:
        raise HarnessError("규칙 초안에는 evidence, rule, where를 적습니다. learn list에서 나온 것이면 source를, 작업이 있으면 task를 적습니다.")
    if not all(isinstance(v, str) and v.strip() for v in data.values()):
        raise HarnessError("규칙 초안에 빈칸이 있습니다.")
    where, found = projects.clean_path(data["where"]), {}
    with store.transaction(f"lesson: {slug} 규칙 초안") as tx:
        projects.require(tx.read(projects.rel(slug)), slug)
        if data.get("source"):  # 다른 컴퓨터가 먼저 만든 초안을 받은 뒤에 본다
            found = next((c for c in candidates(store, slug) if c["source"] == data["source"]), None)
            if not found:
                raise HarnessError(f"learn list에 없는 source입니다: {data['source']}")
        elif data.get("task"):
            tasks.get(store, slug, data["task"])
        rows = lessons(store, slug)
        if same := next((r for r in rows if r["rule"] == data["rule"].strip()), None):
            raise Refused(f"이미 있는 규칙입니다: {same['id']} {same['status']}")
        lid = f"L{max([int(r['id'][1:]) for r in rows], default=0) + 1}"
        tx.write(rel(slug, lid), {"schema": SCHEMA, "id": lid, "status": "proposed", "cause": found.get("cause", "issue"),
                                  "source": data.get("source"), "task": found.get("task", data.get("task")),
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
    """레포 문서에 옮겨 적은 PR이 병합됐다. 이제 워커가 문서에서 읽으므로 지시문에는 넣지 않는다."""
    state = github.pull_request(projects.get(store, slug)["repo"], pr)["state"]
    if state != "MERGED":
        raise Refused(f"PR #{pr}이 아직 병합되지 않았습니다: {state}. 병합 전에는 지시문에 계속 넣습니다.")
    _change(store, slug, lid, "approved", "문서에 반영", status="applied", pr=pr)


def approved(store, slug):
    return [r["rule"] for r in lessons(store, slug) if r["status"] == "approved"]


def candidates(store, slug):
    """아직 규칙 초안을 만들지 않은 실패. 초안은 매니저가 쓰고 사용자가 정한다. 사용자가 틀렸다고 한 지적은 앞뒤 회차에서도 뺀다.
    같은 작업에서 되풀이된 지적은 하나로 묶는다."""
    answers = [d for _, d in decisions.all_decisions(store, slug)]
    done, wrong = {r.get("source") for r in lessons(store, slug)}, {d.get("dismissed") for d in answers}
    rows, skip = [], set()
    for file in store.files(f"{slug}/reviews/T*.json"):
        name = file.split(f"projects/{slug}/", 1)[1]
        review, key = store.read(file), name.rsplit("/", 1)[-1].removesuffix(".json")
        high = [(f"{key}#{n}", f["summary"]) for n, f in enumerate(review["findings"], 1) if f["severity"] == "high"]
        failed = [(f"{key}#{c['id']}", f"{c['id']}: {c['evidence']}") for c in review["checks"] if c["result"] == "fail"]
        for source, text in high + failed:
            same = (review["task"], " ".join(text.split()))
            if name in wrong or source in done:
                skip.add(same)
            rows.append((same, {"source": source, "task": review["task"], "cause": "red", "evidence": text}))
    rows = list({same: r for same, r in reversed(rows) if same not in skip}.values())[::-1]
    rows += [{"source": d["id"], "task": d["task"], "cause": "reject", "evidence": d["answer"] if not decisions.picked(d, d["answer"]) else d["problem"]}
             for d in answers if d["effect"] == "reject"]
    return [r for r in rows if r["source"] not in done]
