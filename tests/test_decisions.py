import json

from harness import decisions, tasks
from harness.store import HarnessError, Refused
from tests.test_tasks import TaskCase


def question(**changes):
    return {"problem": "주문이 두 번 생긴다", "cause": "중복 요청을 막지 않는다", "impact": "하루 3건",
            "options": [{"title": "요청 키", "how": "키를 저장한다", "cost": "낮음", "risk": "green"},
                        {"title": "락", "how": "행을 잠근다", "cost": "중간", "risk": "orange", "why_not": "느려진다"}],
            "recommended": 1, "reasons": ["간단하다"], "after": "구현한다", "undo": "쉬움", **changes}


class DecisionTest(TaskCase):
    def setUp(self):
        super().setUp()
        self.add()
        self.start()

    def ask(self, tid="T1", **changes):
        return decisions.ask(self.store, "sample", question(**changes), tid)

    def answer(self, effect, did="D1"):
        return decisions.answer(self.store, "sample", did, "1", effect)

    def test_ask_blocks_and_resume_returns(self):
        self.ask()
        self.assertEqual(self.task()["status"], "blocked")
        self.assertEqual(self.task()["blocked_by"], {"decision": "D1", "from": "running"})
        self.answer("resume")
        self.assertEqual((self.task()["status"], self.task()["blocked_by"]), ("running", None))

    def test_answer_twice_is_refused(self):
        self.ask()
        self.answer("resume")
        with self.assertRaises(Refused):
            self.answer("resume")

    def test_answer_is_kept_when_there_is_no_room(self):
        self.ask()
        self.add()  # 같은 경로
        self.start("T2")
        notes = self.answer("resume")
        self.assertEqual(self.task()["status"], "blocked")
        self.assertEqual(decisions.get(self.store, "sample", "D1")["answer"], "1")
        self.assertTrue(notes)
        tasks.cancel(self.store, "sample", "T2", self.runner, "그만")
        self.ok("task", "resume", "sample", "T1")
        self.assertEqual(self.task()["status"], "running")

    def test_extra_round(self):
        self.ask()
        self.answer("extra_round")
        self.assertEqual((self.task()["status"], self.task()["extra_rounds"]), ("running", 1))

    def test_reject_only_from_passed(self):
        self.ask()
        with self.assertRaises(HarnessError):
            self.answer("reject")
        self.assertIsNone(decisions.get(self.store, "sample", "D1")["answer"])

    def test_cancel_effect_cancels(self):
        self.ask()
        self.answer("cancel")
        self.assertIn("task cancel", self.ok("status", "sample"))
        tasks.cancel(self.store, "sample", "T1", self.runner, "사용자 결정")
        self.assertEqual(self.task()["status"], "cancelled")

    def test_blocked_task_does_not_take_a_slot(self):
        self.ask()
        self.add()
        self.start("T2")

    def test_question_must_be_complete(self):
        for bad in ({"cause": ""}, {"options": []}, {"recommended": 3}, {"reasons": []},
                    {"options": [{"title": "a"}, {"title": "b"}]}):
            with self.subTest(bad), self.assertRaises(HarnessError):
                self.ask(**bad)
        self.assertEqual(self.task()["status"], "running")

    def test_project_question_without_task(self):
        self.ask(tid=None)
        self.assertEqual(self.task()["status"], "running")
        rows = json.loads(self.ok("decision", "list", "sample", "--json"))
        self.assertEqual([r["id"] for r in rows], ["D1"])
