"""사용자에게 보고할 글. 한 일, 테스트 결과, 남은 일, 정할 것 순서로 짧게 쓴다."""
from harness import brief, decisions, learn, projects, tasks
from harness.risk import MARKS

STATUS = {"todo": "시작 전", "running": "하는 중", "verifying": "검증 중", "blocked": "결정 기다림", "passed": "검증 통과, 병합 기다림",
          "done": "끝남", "merged_unverified": "검증 없이 병합됨", "cancelled": "그만둠"}
NUMBERS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣")


def decision(d):
    """결정 요청 형식. 글이 아니라 한눈에 고르는 화면으로 쓴다."""
    best = d["recommended"]
    top = d["options"][best - 1]
    options = "\n\n".join(f"{NUMBERS[n]} **{o['title']}**{' ⭐ 추천' if n + 1 == best else ''}\n{o['how']}\n💰 {o['cost']} · {MARKS[o['risk']]}"
                          for n, o in enumerate(d["options"]))
    why_not = "\n\n".join(f"❌ **왜 {NUMBERS[n]}은 아님?**\n- {o['why_not']}" for n, o in enumerate(d["options"]) if n + 1 != best)
    if d["answer"] is None:
        end = f"👉 **답:** {' / '.join(NUMBERS[:len(d['options'])])} / 다른 방법"
    else:
        o = decisions.picked(d, d["answer"])
        end = f"고른 답: {o['title'] if o else d['answer']}"
    return "\n\n---\n\n".join([
        f"## 🔧 결정 요청: {d['problem']}\n\n⭐ **추천: {NUMBERS[best - 1]} {top['title']}** · {top['cost']} · {MARKS[top['risk']]}",
        f"🐛 **무슨 문제**\n{d['problem']}\n\n🔍 **원인**\n{d['cause']}\n\n📉 **영향**\n{d['impact']}",
        options,
        f"✅ **왜 {NUMBERS[best - 1]}?**\n{brief.bullets(d['reasons'])}\n\n{why_not}",
        f"🛠️ **고르면**\n{d['after']}\n\n↩️ **되돌리기**\n{d['undo']}",
        end])


def big(verdict):
    """그림으로 보여 줄 만큼 큰 변경인지. 위험도가 크기 점수를 매긴 것과 같은 기준을 쓴다."""
    texts = [why for _, why in (verdict["risk"] or {"reasons": []})["reasons"]]
    return any(t.startswith(("바뀐 줄", "바뀐 파일")) for t in texts)


def picture(review, verdict):
    if review.get("diagram"):
        return f"```mermaid\n{review['diagram']}\n```"
    return "큰 변경인데 그림이 없습니다. 구조 설명으로 대신합니다." if big(verdict) else None


def project(store, slug):
    projects.get(store, slug)
    rows = [t for _, t in tasks.all_tasks(store, slug)]
    done, tests, left = [], [], []
    for t in rows:
        v = t["verdict"]
        if t["status"] in ("passed", "done", "merged_unverified"):
            line = f"- {t['id']} {t['title']}: {STATUS[t['status']]}" + (f" {MARKS[v['grade']]}" if v else "") + (f", PR #{t['pr']}" if t["pr"] else "")
            if v:
                review = store.read(f"projects/{slug}/{v['review']['file']}")
                line += f"\n  {review['intent']}"
                if big(v) or review.get("diagram"):
                    line += f"\n\n{picture(review, v)}\n"
                tests += [(t["id"], c["id"], c["result"], c["evidence"]) for c in review["checks"]]
            done.append(line)
        elif t["status"] != "cancelled":
            left.append(f"- {t['id']} {t['title']}: {STATUS[t['status']]}" + (f", {t['fix_rounds']}번 고침" if t["fix_rounds"] else ""))
    ask = [f"- {d['id']} {d['problem']}. 추천은 {d['options'][d['recommended'] - 1]['title']}"
           for _, d in decisions.all_decisions(store, slug) if d["answer"] is None]
    ask += [f"- {r['id']} 규칙으로 남길지: {r['rule']}" for r in learn.lessons(store, slug) if r["status"] == "proposed"]
    ask += [f"- {t['id']} PR #{t['pr']} 병합" for t in rows if t["status"] == "passed" and t["pr"]]
    return "\n\n".join([f"# {slug} 보고", "## 한 일\n" + ("\n".join(done) or "없음"),
                        "## 테스트 결과\n" + (brief.table(("작업", "번호", "결과", "근거"), tests) if tests else "없음"),
                        "## 남은 일\n" + ("\n".join(left) or "없음"), "## 정할 것\n" + ("\n".join(ask) or "없음")])
