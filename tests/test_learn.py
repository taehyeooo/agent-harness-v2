import json
from pathlib import Path
from unittest import mock

from harness import checks, config, decisions, github, learn, report, tasks
from harness.store import HarnessError, Refused
from tests.test_tasks import QUESTION, TaskCase
from tests.test_verify import FINDING, VerifyCase

DRAFT = {"cause": "red", "task": "T1", "evidence": "중복 요청을 막는 키가 없었다", "rule": "주문을 만드는 요청에는 중복 방지 키를 넣는다", "where": "CLAUDE.md"}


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
        with self.assertRaises(Refused):
            learn.applied(self.store, "sample", "L1", 7)
        learn.answer(self.store, "sample", "L1", "approve")
        learn.applied(self.store, "sample", "L1", 7)
        self.assertNotIn(DRAFT["rule"], self.brief())

    def test_bad_drafts(self):
        for bad in ({"rule": " "}, {"cause": "기분"}, {"task": "T9"}, {"where": "../x"}, {"status": "approved"}):
            with self.subTest(bad), self.assertRaises(HarnessError):
                self.propose(**bad)

    def test_same_rule_twice_is_refused(self):
        self.propose()
        with self.assertRaises(Refused):
            self.propose(evidence="또 나옴")

    def test_candidates_come_from_red_and_reject(self):
        self.assertEqual(learn.candidates(self.store, "sample"), [])
        self.verify()
        self.review(findings=[FINDING, {**FINDING, "severity": "low", "summary": "이름"}])
        self.record()
        rows = learn.candidates(self.store, "sample")
        self.assertEqual([(r["task"], r["cause"], r["evidence"]) for r in rows], [("T1", "red", "중복")])
        self.fix()
        self.round()
        self.assertEqual(len(learn.candidates(self.store, "sample")), 1)  # 고친 뒤에도 남는다
        did = decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        decisions.answer(self.store, "sample", did, "이름을 바꿔 주세요", "reject", self.runner)
        self.assertEqual({r["cause"] for r in learn.candidates(self.store, "sample")}, {"red", "reject"})
        self.assertIn("learn", self.ok("learn", "list", "sample"))
        self.propose()
        self.propose(cause="reject", rule="이름 규칙")
        self.assertEqual(learn.candidates(self.store, "sample"), [])

    def test_cli(self):
        f = self.tmp / "l.json"
        f.write_text(json.dumps(DRAFT), encoding="utf-8")
        self.assertIn("L1", self.ok("learn", "propose", "sample", "--file", f))
        self.ok("learn", "answer", "sample", "L1", "--answer", "approve")
        self.ok("learn", "applied", "sample", "L1", "--pr", "7")
        self.assertIn("applied", self.ok("learn", "list", "sample"))


class DecisionShowTest(TaskCase):
    def test_format(self):
        decisions.ask(self.store, "sample", QUESTION)
        out = self.ok("decision", "show", "sample", "D1")
        for part in ("## 🔧 결정 요청: 주문이 두 번 생긴다", "⭐ **추천: 1️⃣ 요청 키** · 낮음 · 🟢", "🐛 **무슨 문제**", "🔍 **원인**", "📉 **영향**",
                     "1️⃣ **요청 키** ⭐ 추천", "2️⃣ **락**", "💰 중간 · 🟠", "✅ **왜 1️⃣?**", "❌ **왜 2️⃣은 아님?**", "느려진다", "🛠️ **고르면**",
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


class ReportTest(VerifyCase):
    DIAGRAM = "flowchart LR\n  A[버튼] --> B[주문]"

    def test_order_and_content(self):
        self.round()
        self.add(owned_paths=["x/"], title="다음 일")
        decisions.ask(self.store, "sample", QUESTION)
        out = self.ok("report", "sample")
        parts = ["## 한 일", "## 테스트 결과", "## 남은 일", "## 정할 것"]
        self.assertEqual(sorted(parts, key=out.index), parts)
        for text in ("중복 주문 막기", "M1", "다음 일", "주문이 두 번 생긴다", "🟢"):
            self.assertIn(text, out)

    def test_empty_project(self):
        self.ok("project", "add", "other", "--repo", "o/other")
        self.assertIn("없음", self.ok("report", "other"))

    def test_big_change_needs_a_picture(self):
        self.files = [{"filename": "src/order/a.md", "additions": 400, "deletions": 0}]
        self.round()
        self.assertIn("그림이 없습니다", self.ok("verify", "show", "sample", "T1"))
        self.fix_by_reject()
        self.verify()
        self.review(diagram=self.DIAGRAM)
        self.record()
        self.assertIn("```mermaid\n" + self.DIAGRAM, self.ok("report", "sample"))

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
        self.assertEqual(self.names("folders"), ["folders"])

    def test_network_failure_is_reported_not_hidden(self):
        self.round()
        with mock.patch.object(github, "pull_request", side_effect=HarnessError("연결 안 됨")):
            rows = checks.run(self.store, self.runner, "prs")
        self.assertIn("확인하지 못", rows[0]["text"])

    def test_exit_code_and_unknown_name(self):
        self.verify()
        with self.info():
            self.assertEqual(self.cli("check", "run")[0], 0)
            self.runner.set_status(self.worker()["handle"], "failed")
            self.assertEqual(self.cli("check", "run", "workers")[0], 1)
        before = config.workers()
        self.assertEqual(before, config.workers())
        with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
            self.cli("check", "run", "없는것")
