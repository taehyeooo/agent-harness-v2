import json
from pathlib import Path
from unittest import mock

from harness import decisions, tasks
from harness.store import HarnessError, Refused
from tests.test_tasks import QUESTION, TaskCase


def question(**changes):
    return {**QUESTION, **changes}


class DecisionTest(TaskCase):
    def setUp(self):
        super().setUp()
        self.add()
        self.start()

    def ask(self, tid="T1", **changes):
        return decisions.ask(self.store, "sample", question(**changes), tid, self.runner)

    def answer(self, effect, did="D1"):
        return decisions.answer(self.store, "sample", did, "1", effect, self.runner)

    def end_worker(self):
        self.runner.set_status(self.worker()["handle"], "finished")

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

    def test_answer_reaches_the_worker(self):
        self.ask()
        self.answer("resume")
        sent = self.runner._load(self.worker()["handle"])["sent"]
        self.assertEqual(len(sent), 1)
        self.assertIn("키를 저장한다", sent[0])

    def test_answer_can_be_sent_again(self):
        self.ask()
        with mock.patch.object(self.runner, "send", side_effect=HarnessError("고장")):
            self.assertTrue(self.answer("resume"))
        self.assertIn("task resume", self.ok("status"))
        self.end_worker()
        with self.assertRaises(Refused):
            tasks.finish(self.store, "sample", "T1", self.runner, pr=12)
        self.ok("task", "resume", "sample", "T1")
        self.assertEqual(len(self.runner._load(self.worker()["handle"])["sent"]), 1)

    def send_during(self, action):
        """답을 보내는 동안 action이 일어난다."""
        self.runner.set_status(self.worker()["handle"], "finished")
        decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        real = self.runner.send

        def send(*args):
            self.runner.send = real
            handle = real(*args)
            action()
            return handle
        self.runner.send = send
        decisions.answer(self.store, "sample", "D1", "1", "resume", self.runner)

    def working(self):
        return [f.stem for f in self.runner._dir().glob("*.json") if self.runner.status(f.stem) == "working"]

    def test_replace_during_send_leaves_one_worker(self):
        self.send_during(lambda: self.start(replace=True))
        self.assertEqual(self.working(), [self.worker()["handle"]])
        self.assertEqual(self.task()["runs"][-1]["state"], "running")
        tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        self.assertEqual(self.working(), [])

    def test_cancel_stops_worker_after_unclear_send(self):
        def fail():
            raise HarnessError("응답 없음")
        self.send_during(fail)
        self.assertEqual(len(self.working()), 1)
        tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        self.assertEqual(self.working(), [])

    def test_new_worker_takes_over_the_answer(self):
        def fail():
            raise HarnessError("응답 없음")
        self.send_during(fail)
        self.assertTrue(self.task()["request"])
        self.start(replace=True)
        self.assertIsNone(self.task()["request"])

    def test_new_worker_reads_past_answers(self):
        self.ask()
        self.answer("resume")
        self.start(replace=True)
        self.assertIn("키를 저장한다", (Path(self.worker()["path"]) / ".harness/brief.md").read_text(encoding="utf-8"))

    def test_living_worker_keeps_its_files(self):
        self.ask()
        self.add()
        with self.assertRaises(Refused):
            self.start("T2")

    def test_answer_is_kept_when_there_is_no_room(self):
        self.end_worker()
        self.ask()
        for n in range(tasks.MAX_ACTIVE):  # 쉬는 동안 다른 작업이 자리를 모두 채운다
            self.start(self.add(owned_paths=[f"p{n}/"]))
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
        self.end_worker()
        self.ask()
        for n in range(tasks.MAX_ACTIVE):
            self.start(self.add(owned_paths=[f"p{n}/"]))

    def test_blocked_task_still_holds_its_files(self):
        self.end_worker()
        self.ask()
        self.add()
        with self.assertRaisesRegex(Refused, "막혀 있습니다"):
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
