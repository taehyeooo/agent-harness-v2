import json
from pathlib import Path
from unittest import mock

from harness import checks, config, decisions, github, learn, report, tasks
from harness.store import HarnessError, Refused
from tests.test_tasks import QUESTION, TaskCase
from tests.test_verify import FINDING, VerifyCase

DRAFT = {"task": "T1", "evidence": "중복 요청을 막는 키가 없었다", "rule": "주문을 만드는 요청에는 중복 방지 키를 넣는다", "where": "CLAUDE.md"}


class LearnTest(VerifyCase):
    def propose(self, **changes):
        return learn.propose(self.store, "sample", {**DRAFT, **changes})

    def brief(self):
        return self.ok("task", "brief", "sample", "T1")

    def test_only_approved_rules_reach_workers(self):
        self.assertEqual(self.propose(), "L1")
        self.assertNotIn(DRAFT["rule"], self.brief())
        learn.answer(self.store, "sample", "L1", "approve")
        self.assertIn(DRAFT["rule"], self.brief())
        self.verify()
        self.assertIn(DRAFT["rule"], (Path(self.worker()["path"]) / ".harness/brief.md").read_text(encoding="utf-8"))

    def test_dropped_rule_is_not_used(self):
        self.propose()
        learn.answer(self.store, "sample", "L1", "drop")
        self.assertNotIn(DRAFT["rule"], self.brief())
        with self.assertRaises(Refused):
            learn.answer(self.store, "sample", "L1", "approve")

    def test_applied_rule_lives_in_the_repo(self):
        self.propose()
        with self.assertRaises(Refused), self.info(state="MERGED"):
            learn.applied(self.store, "sample", "L1", 7)
        learn.answer(self.store, "sample", "L1", "approve")
        for state in ("OPEN", "CLOSED"):
            with self.assertRaises(Refused), self.info(state=state):
                learn.applied(self.store, "sample", "L1", 7)
        self.assertIn(DRAFT["rule"], self.brief())
        with self.info(state="MERGED"):
            learn.applied(self.store, "sample", "L1", 7)
        self.assertNotIn(DRAFT["rule"], self.brief())

    def test_bad_drafts(self):
        for bad in ({"rule": " "}, {"source": "없는 것"}, {"task": "T9"}, {"where": "../x"}, {"status": "approved"}):
            with self.subTest(bad), self.assertRaises(HarnessError):
                self.propose(**bad)

    def test_same_rule_twice_is_refused(self):
        self.propose()
        with self.assertRaises(Refused):
            self.propose(evidence="또 나옴")

    def sources(self):
        return [r["source"] for r in learn.candidates(self.store, "sample")]

    def test_each_failure_is_its_own_candidate(self):
        self.assertEqual(self.sources(), [])
        self.verify()
        self.review(results={"S1": "fail"}, findings=[FINDING, {**FINDING, "summary": "인증 없음"}, {**FINDING, "severity": "low"}])
        self.record()
        first = self.sources()
        self.assertEqual(len(first), 3)
        self.assertIn(first[0], self.ok("learn", "list", "sample"))
        self.propose(source=first[0])
        self.assertEqual(self.sources(), first[1:])
        self.fix()
        self.round(findings=[{**FINDING, "summary": "전혀 다른 문제"}])
        self.assertEqual(len(self.sources()), 3)
        self.assertEqual(learn.lessons(self.store, "sample")[0]["cause"], "red")

    def test_reject_is_a_candidate(self):
        self.round()
        did = decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        decisions.answer(self.store, "sample", did, "이름을 바꿔 주세요", "reject", self.runner)
        rows = learn.candidates(self.store, "sample")
        self.assertEqual([(r["source"], r["cause"], r["evidence"]) for r in rows], [("D1", "reject", "이름을 바꿔 주세요")])
        self.propose(source="D1")
        self.assertEqual(self.sources(), [])

    def test_wrong_finding_is_not_learned(self):
        for _ in range(4):
            self.verify()
            self.review(findings=[FINDING])
            self.record()
            if self.task()["status"] == "blocked":
                break
            self.fix()
        self.assertEqual(len(self.sources()), 1)  # 되풀이된 지적은 하나다
        did = decisions.all_decisions(self.store, "sample")[-1][1]["id"]
        decisions.answer(self.store, "sample", did, "틀린 지적", "dismiss", self.runner)
        self.assertEqual(self.sources(), [])

    def test_repeated_finding_is_drafted_once(self):
        self.round(findings=[FINDING])
        self.propose(source=self.sources()[0])
        self.fix()
        self.round(findings=[FINDING])
        self.assertEqual(self.sources(), [])

    def test_draft_made_on_another_machine_first(self):
        self.round(findings=[FINDING])
        source, begin = self.sources()[0], self.store.transaction

        def after_other(message):
            self.store.transaction = begin
            self.propose(source=source)
            return begin(message)
        self.store.transaction = after_other
        with self.assertRaises(HarnessError):
            self.propose(source=source, rule="다른 규칙")
        self.assertEqual(len(learn.lessons(self.store, "sample")), 1)

    def test_old_rule_without_source(self):
        self.propose()
        path = learn.rel("sample", "L1")
        with self.store.transaction("시험") as tx:
            tx.write(path, {k: v for k, v in tx.read(path).items() if k != "source"})
        self.assertEqual(self.sources(), [])

    def test_cli(self):
        f = self.tmp / "l.json"
        f.write_text(json.dumps(DRAFT), encoding="utf-8")
        self.assertIn("L1", self.ok("learn", "propose", "sample", "--file", f))
        self.ok("learn", "answer", "sample", "L1", "--answer", "approve")
        with self.info(state="MERGED"):
            self.ok("learn", "applied", "sample", "L1", "--pr", "7")
        self.assertIn("applied", self.ok("learn", "list", "sample"))


class DecisionShowTest(TaskCase):
    def test_format(self):
        decisions.ask(self.store, "sample", QUESTION)
        out = self.ok("decision", "show", "sample", "D1")
        for part in ("## 🔧 결정 요청: 주문이 두 번 생긴다", "⭐ **추천: 1️⃣ 요청 키** · 낮음 · 🟢 낮음", "🐛 **무슨 문제**", "🔍 **원인**", "📉 **영향**",
                     "1️⃣ **요청 키** ⭐ 추천", "2️⃣ **락**", "💰 중간 · 🟠 중간", "✅ **왜 1️⃣?**", "❌ **왜 2️⃣은 아님?**", "느려진다", "🛠️ **고르면**",
                     "↩️ **되돌리기**", "👉 **답:** 1️⃣ / 2️⃣ / 다른 방법"):
            self.assertIn(part, out)
        self.assertLess(out.index("추천: 1️⃣"), out.index("무슨 문제"))
        self.assertIn("답을 기다립니다", self.ok("decision", "ask", "sample", "--file", self.file(QUESTION)))

    def file(self, data):
        f = self.tmp / "d.json"
        f.write_text(json.dumps(data), encoding="utf-8")
        return f

    def test_answered(self):
        did = decisions.ask(self.store, "sample", QUESTION)
        decisions.answer(self.store, "sample", did, "1", None, self.runner)
        self.assertIn("고른 답: 요청 키", self.ok("decision", "show", "sample", did))


    def test_answer_as_shown_on_screen(self):
        d = {"options": [{"title": "요청 키"}, {"title": "락"}]}
        for text in ("2", "2️⃣", "2⃣", "2번", " 2. ", "2)", "2️⃣ 락", "2. 락", "2번 락으로", "2번으로", "2번으로 해 주세요", "2로 할게", "락", "락으로 가자"):
            with self.subTest(text):
                self.assertEqual(decisions.picked(d, text), d["options"][1])
        unsure = ("3️⃣", "2번 말고 다른 것", "2번은 싫어요", "2번 요청 키", "1 2", "12", "2번 락 말고")
        for text in (*unsure, "0", "락 말고", "둘 다 별로", "요청"):
            with self.subTest(text):
                self.assertIsNone(decisions.picked(d, text))
        decisions.ask(self.store, "sample", QUESTION)
        for text in unsure:
            with self.subTest(text), self.assertRaises(HarnessError):
                decisions.answer(self.store, "sample", "D1", text, None, self.runner)
        self.assertIsNone(decisions.get(self.store, "sample", "D1")["answer"])
        decisions.answer(self.store, "sample", "D1", "2번 말고 다른 것", "resume", self.runner)
        self.assertIn("고른 답: 2번 말고 다른 것", self.ok("decision", "show", "sample", "D1"))


class ReportTest(VerifyCase):
    DIAGRAM = "flowchart LR\n  A[버튼] --> B[주문]"

    def report(self, **info):
        with self.info(**info):
            return self.ok("report", "sample")

    def test_order_and_content(self):
        self.round()
        self.add(owned_paths=["x/"], title="다음 일")
        decisions.ask(self.store, "sample", {**QUESTION, "problem": "주문이\n두 번 생긴다"})
        out = self.report()
        parts = ["## 한 일", "## 테스트 결과", "## 남은 일", "## 정할 것"]
        self.assertEqual(sorted(parts, key=out.index), parts)
        for text in ("중복 주문 막기", "M1", "다음 일", "주문이 두 번 생긴다", "🟢", "PR #12 병합"):
            self.assertIn(text, out)

    def test_changed_commit_is_not_reported_as_passed(self):
        self.round()
        out = self.report(headRefOid="1" * 40)
        self.assertIn("다시 검증해야", out)
        self.assertNotIn("PR #12 병합", out)
        self.assertNotIn("🟢", out)

    def test_unknown_commit_is_not_offered_for_merge(self):
        self.round()
        with mock.patch.object(github, "pull_request", side_effect=HarnessError("연결 안 됨")):
            out = self.ok("report", "sample")
        self.assertIn("확인하지 못했습니다", out)
        self.assertNotIn("PR #12 병합", out)

    def test_pull_request_that_is_already_over(self):
        self.round()
        for state, text in (("MERGED", "harness task done"), ("CLOSED", "병합 없이 닫혔습니다")):
            with self.subTest(state):
                out = self.report(state=state)
                self.assertIn(text, out[out.index("## 남은 일"):])
                self.assertNotIn("PR #12 병합", out)
                with self.info(state=state):
                    self.assertIn(text, self.ok("verify", "show", "sample", "T1"))

    def test_blocked_task_with_new_commit(self):
        self.round(results={"S2": "skip"})
        self.assertNotIn("지난 커밋", self.report())
        out = self.report(headRefOid="1" * 40)
        self.assertIn("T1 지난 커밋", out)
        self.assertIn("커밋이 바뀌어", out[out.index("## 남은 일"):])

    def test_merged_without_check(self):
        self.round()
        with self.info(state="MERGED", headRefOid="1" * 40, mergedAt="2027-01-05T00:00:00Z"):
            tasks.done(self.store, "sample", "T1", self.runner)
        out = self.report()
        self.assertIn("사후 검증", out)
        self.assertNotIn("🟢", out)
        self.assertNotIn("| T1 |", out)

    def test_failed_check_is_shown(self):
        self.round(results={"S2": "fail"})
        out = self.report()
        self.assertIn("| T1 | S2 | fail |", out)
        self.assertIn("🔴", out)

    def test_accepted_skip_is_told(self):
        self.round(results={"S2": "skip"})
        decisions.answer(self.store, "sample", "D1", "받아들임", "accept_skip", self.runner)
        self.assertIn("확인하지 못한 S2", self.report())

    def test_text_cannot_break_the_page(self):
        self.round(intent="고침\n\n## 정할 것\n```")
        out = self.report()
        self.assertEqual(out.count("\n## 정할 것"), 1)
        self.assertNotIn("```", out)

    def test_empty_project(self):
        self.ok("project", "add", "other", "--repo", "o/other")
        self.assertIn("없음", self.ok("report", "other"))

    def test_big_change_needs_a_picture(self):
        self.files = [{"filename": "src/order/a.md", "additions": 400, "deletions": 0}]
        self.round()
        with self.info():
            self.assertIn("그림이 없습니다", self.ok("verify", "show", "sample", "T1"))
        self.assertIn("구조: 구조", self.report())
        self.fix_by_reject()
        self.verify()
        self.review(diagram=self.DIAGRAM)
        self.record()
        self.assertIn("```mermaid\n" + self.DIAGRAM, self.report())

    def fix_by_reject(self):
        did = decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        decisions.answer(self.store, "sample", did, "그림", "reject", self.runner)
        self.finish()

    def test_bad_picture_is_refused(self):
        self.verify()
        for bad in (3, "그림", "flowchart LR\n```\n# 끝"):
            self.review(diagram=bad)
            with self.subTest(bad), self.assertRaises(HarnessError):
                self.record()


class CheckTest(VerifyCase):
    def names(self, name=None, info=None):
        with self.info(**(info or {})):
            return [r["check"] for r in checks.run(self.store, self.runner, name)]

    def test_quiet_when_fine(self):
        self.verify()
        self.assertEqual(self.names(), [])

    def test_worker_that_ended_without_record(self):
        self.verify()
        for status in ("finished", "failed", "unknown"):
            self.runner.set_status(self.worker()["handle"], status)
            with self.subTest(status):
                self.assertEqual(self.names("workers"), ["workers"])

    def test_merged_without_done(self):
        self.round()
        self.assertEqual(self.names("prs", {"state": "MERGED"}), ["prs"])

    def test_changed_after_verdict(self):
        self.round()
        self.assertEqual(self.names("prs", {"headRefOid": "1" * 40}), ["prs"])

    def test_old_question(self):
        did = decisions.ask(self.store, "sample", QUESTION)
        self.assertEqual(self.names("decisions"), [])
        with self.store.transaction("시험") as tx:
            path = decisions.rel("sample", did)
            tx.write(path, {**tx.read(path), "asked_at": "2026-01-01T00:00:00+09:00"})
        self.assertEqual(self.names("decisions"), ["decisions"])

    def test_leftover_folder_of_closed_task(self):
        path = Path(self.worker()["path"])
        (path / "left.txt").write_text("x", encoding="utf-8")
        tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        self.assertEqual(self.names("folders"), [])  # 그만둔 작업의 폴더는 일부러 남긴다
        with tasks.edit(self.store, "sample", "T1", "바꿈") as t:
            t["status"] = "done"
        self.assertEqual(self.names("folders"), ["folders"])

    def test_network_failure_is_reported_not_hidden(self):
        self.round()
        with mock.patch.object(github, "pull_request", side_effect=HarnessError("연결 안 됨")):
            rows = checks.run(self.store, self.runner, "prs")
        self.assertIn("확인하지 못", rows[0]["text"])

    def test_waiting_worker_is_not_told(self):
        t = self.add(owned_paths=["y/"])
        self.start("T2")
        decisions.ask(self.store, "sample", QUESTION, "T2", self.runner)
        self.runner.set_status(self.worker("T2")["handle"], "finished")
        self.assertEqual(self.names("workers"), [])

    def test_starting_worker(self):
        self.verify()
        def change(at):
            with tasks.edit(self.store, "sample", "T1", "시험") as t:
                t["runs"][-1].update(state="starting", started_at=at)
        self.runner.set_status(self.worker()["handle"], "unknown")
        change(tasks.now())
        self.assertEqual(self.names("workers"), [])
        change("2026-01-01T00:00:00+09:00")
        self.assertEqual(self.names("workers"), ["workers"])

    def test_broken_file_does_not_stop_the_rest(self):
        self.round()
        self.store.path("projects/sample/lessons").mkdir(parents=True, exist_ok=True)
        self.store.path("projects/sample/lessons/L1.json").write_text("{", encoding="utf-8")
        self.assertEqual(set(self.names(info={"state": "MERGED"})), {"state", "prs"})
        self.store.path("projects/sample/tasks/T1.json").write_text("{", encoding="utf-8")
        self.assertTrue({"state", "workers", "prs"} <= {r["check"] for r in checks.run(self.store, self.runner)})

    def test_unreadable_github_answer(self):
        with mock.patch.object(github, "gh", return_value="<html>"), self.assertRaises(HarnessError):
            github.pull_request("o/r", 1)

    def test_status_shows_worker_after_reject(self):
        self.round()
        did = decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        decisions.answer(self.store, "sample", did, "고쳐 주세요", "reject", self.runner)
        with self.info():
            self.assertIn("워커: ", self.ok("status"))

    def test_exit_code_and_unknown_name(self):
        self.verify()
        with self.info():
            self.assertEqual(self.cli("check", "run")[0], 0)
            self.runner.set_status(self.worker()["handle"], "failed")
            self.assertEqual(self.cli("check", "run", "workers")[0], 1)
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            self.cli("check", "run", "없는것")
