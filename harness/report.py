"""사용자에게 보고할 글. 한 일, 테스트 결과, 남은 일, 정할 것 순서로 짧게 쓴다."""
from concurrent.futures import ThreadPoolExecutor

from harness import brief, decisions, learn, projects, tasks, verify
from harness.risk import MARKS

STATUS = {"todo": "시작 전", "running": "하는 중", "verifying": "검증 중", "blocked": "결정 기다림", "passed": "검증 통과, 병합 기다림",
          "done": "끝남", "merged_unverified": "검증 없이 병합됨", "cancelled": "그만둠"}
RISK = {"green": "🟢 낮음", "orange": "🟠 중간", "red": "🔴 높음"}
NUMBERS = ("1️⃣", "2️⃣", "3️⃣", "4️⃣")


def decision(d):
    """결정 요청 형식. 글이 아니라 한눈에 고르는 화면으로 쓴다."""
    best = d["recommended"]
    top = d["options"][best - 1]
    options = "\n\n".join(f"{NUMBERS[n]} **{o['title']}**{' ⭐ 추천' if n + 1 == best else ''}\n{o['how']}\n💰 {o['cost']} · {RISK[o['risk']]}"
                          for n, o in enumerate(d["options"]))
    why_not = "\n\n".join(f"❌ **왜 {NUMBERS[n]}은 아님?**\n- {o['why_not']}" for n, o in enumerate(d["options"]) if n + 1 != best)
    if d["answer"] is None:
        end = f"👉 **답:** {' / '.join(NUMBERS[:len(d['options'])])} / 다른 방법"
    else:
        o = decisions.picked(d, d["answer"])
        end = f"고른 답: {o['title'] if o else d['answer']}"
    return "\n\n---\n\n".join([
        f"## 🔧 결정 요청: {line(d['problem'])}\n\n⭐ **추천: {NUMBERS[best - 1]} {top['title']}** · {top['cost']} · {RISK[top['risk']]}",
        f"🐛 **무슨 문제**\n{d['problem']}\n\n🔍 **원인**\n{d['cause']}\n\n📉 **영향**\n{d['impact']}",
        options,
        f"✅ **왜 {NUMBERS[best - 1]}?**\n{brief.bullets(d['reasons'])}\n\n{why_not}",
        f"🛠️ **고르면**\n{d['after']}\n\n↩️ **되돌리기**\n{d['undo']}",
        end])


def line(text):
    """목록과 제목에 들어갈 글. 줄바꿈과 코드 울타리가 보고의 모양을 깨지 않게 한 줄로 쓴다."""
    return " ".join(text.split()).replace("```", "`")


def project(store, slug):
    p = projects.get(store, slug)
    rows = [t for _, t in tasks.all_tasks(store, slug) if t["status"] != "cancelled"]
    with ThreadPoolExecutor(8) as pool:
        fresh = list(pool.map(lambda t: verify.freshness(p, t), rows))
    done, tests, left, ask = [], [], [], []
    for t, (stale, note, over) in zip(rows, fresh):
        name, v, old = f"{t['id']} {line(t['title'])}", t["verdict"], ""
        good = v and stale is False and t["status"] != "merged_unverified"
        shown = good or v and t["status"] not in ("passed", *tasks.CLOSED)
        if shown or v and stale is None:
            review = store.read(f"projects/{slug}/{v['review']['file']}")
            old = "".join(f"\n  - {line(f['summary'])}, {line(f['location'])}" for f in review["findings"] if f["summary"].strip().startswith(verify.OLD))
        if shown:
            name_in_table = t["id"] + (" 지난 커밋" if stale else " 커밋 확인 못 함" if stale is None else "")
            tests += [(name_in_table, c["id"], c["result"], c["evidence"]) for c in review["checks"]]
        if over:
            left.append(f"- {name}: {note}{old}")
        elif t["status"] in ("done", "merged_unverified") or t["status"] == "passed" and stale is not True:
            text = f"- {name}: " + ("검증 통과, 전달 기다림" if t["status"] == "passed" and not t["pr"] else STATUS[t["status"]])
            text += (f" {MARKS[v['grade']]}" if good else "") + (f", PR #{t['pr']}" if t["pr"] else "") + (f". {note}" if note else "")
            if good:
                if v["accepted_skips"]:
                    text += f". 확인하지 못한 {', '.join(v['accepted_skips'])}은 사용자가 받아들임"
                text += f"\n  {line(review['intent'])}{old}"
                if review.get("diagram") or verify.big(v):
                    text += f"\n\n{verify.picture(review, v)}\n\n구조: {line(review['architecture'])}\n"
            done.append(text if good else text + old)
        elif t["status"] == "passed":
            left.append(f"- {name}: 판정 뒤 커밋이 바뀌어 다시 검증해야 함")
        else:
            left.append(f"- {name}: {STATUS[t['status']]}" + (f", {t['fix_rounds']}번 고침" if t["fix_rounds"] else "")
                        + (f", 지난 검증 {MARKS[v['grade']]}" if v else "") + (f". {note}" if note else "") + old)
        if t["status"] == "merged_unverified":
            ask.append(f"- {name} 사후 검증을 할지")
        elif t["status"] == "passed" and stale is False and not over:
            ask.append(f"- {t['id']} PR #{t['pr']} 병합" if t["pr"] else f"- {t['id']} 보고서 확인")
    ask = [f"- {d['id']} {line(d['problem'])}. 추천은 {line(d['options'][d['recommended'] - 1]['title'])}"
           for _, d in decisions.all_decisions(store, slug) if d["answer"] is None] + ask
    ask += [f"- {r['id']} 규칙으로 남길지: {line(r['rule'])}" for r in learn.lessons(store, slug) if r["status"] == "proposed"]
    return "\n\n".join([f"# {slug} 보고", "## 한 일\n" + ("\n".join(done) or "없음"),
                        "## 테스트 결과\n" + (brief.table(("작업", "번호", "결과", "근거"), tests) if tests else "없음"),
                        "## 남은 일\n" + ("\n".join(left) or "없음"), "## 정할 것\n" + ("\n".join(ask) or "없음")])
