import json
import shutil
from pathlib import Path
from unittest import mock

from harness import config, decisions, github, tasks, verify
from harness.store import HarnessError, Refused
from tests.helpers import git
from tests.test_tasks import QUESTION, TaskCase


class VerifyCase(TaskCase):
    files = [{"filename": "src/order/a.md", "additions": 1, "deletions": 0}]

    def setUp(self):
        super().setUp()
        self.add()
        self.start()
        self.finish()

    def info(self, tid="T1", **changes):
        t = self.task(tid)
        return mock.patch.object(github, "pull_request", return_value={
            "number": 12, "state": "OPEN", "headRefName": t["branch"], "baseRefName": "main", "headRefOid": t["head"],
            "mergedAt": None, "labels": [], **changes})

    def verify(self, tid="T1", info=None, **kw):
        with self.info(tid, **(info or {})):
            return verify.start(self.store, "sample", tid, self.runner, **kw)

    def review(self, tid="T1", results=None, findings=(), **changes):
        t = self.task(tid)
        run = tasks.last_run(t, "verify")
        results = results or {}
        data = {"schema": 1, "task": tid, "run": run["id"], "head": run["head"], "intent": "의도", "architecture": "구조",
                "checks": [{"id": i["id"], "result": results.get(i["id"], "pass"), "evidence": "확인함"}
                           for i in t["measures"] + t["scenarios"]],
                "findings": list(findings), **changes}
        w = config.workers()[tasks.key("sample", tid, run)]
        (Path(w["path"]) / ".harness/review.json").write_text(json.dumps(data), encoding="utf-8")
        self.runner.set_status(w["handle"], "finished")

    def record(self, tid="T1", info=None):
        with self.info(tid, **(info or {})), mock.patch.object(github, "pull_files", return_value=self.files):
            return verify.record(self.store, "sample", tid, self.runner)

    def round(self, **kw):
        """검증 한 번. 결과를 적고 기록한다."""
        self.verify()
        self.review(**kw)
        return self.record()

    def fix(self):
        """수정 요청을 받은 워커가 새 커밋을 올린 것처럼 만든다."""
        tasks.deliver(self.store, "sample", "T1", self.runner)
        self.finish()


class VerifyAgentTest(VerifyCase):
    def test_agent_without_a_guard_does_not_verify(self):
        with self.assertRaises(Refused):
            self.verify(agent="codex")
        with config.edit() as data:
            data["verify_agent"] = "codex"
        with self.assertRaises(Refused):
            self.verify()
        self.assertIsNone(tasks.last_run(self.task(), "verify"))

    def test_refused_agent_does_not_stop_the_old_verifier(self):
        self.verify()
        with self.assertRaises(Refused):
            self.verify(replace=True, agent="codex")
        self.assertEqual(self.runner.status(self.worker(role="verify")["handle"]), "working")

    def test_old_run_of_a_refused_agent_gets_no_more_work(self):
        self.round(findings=[FINDING])
        with tasks.edit(self.store, "sample", "T1", "예전 기록") as task:
            tasks.last_run(task, "implement")["agent"] = "codex"
        with self.assertRaises(Refused):
            tasks.deliver(self.store, "sample", "T1", self.runner)
        self.assertIsNotNone(self.task()["request"])


FINDING = {"severity": "high", "area": "correctness", "location": "a.ts:1", "summary": "중복", "scenario": "두 번 누름"}


class VerifyStartTest(VerifyCase):
    def test_other_session_and_folder(self):
        implement = config.workers()["sample/T1/run-1"]
        self.verify()
        w = self.worker()
        self.assertEqual(w["role"], "verify")
        self.assertNotIn(w["path"], (implement["path"],))
        self.assertNotEqual(w["handle"], implement["handle"])
        self.assertEqual(git(w["path"], "rev-parse", "HEAD"), self.task()["head"])
        text = (Path(w["path"]) / ".harness/brief.md").read_text(encoding="utf-8")
        for part in ("코드를 고치지 않는다", "S2", "M1", self.task()["head"], "run-2", "review.json"):
            self.assertIn(part, text)

    def test_twice_needs_replace(self):
        self.verify()
        with self.assertRaises(Refused):
            self.verify()
        self.verify(replace=True)
        self.assertEqual([r["state"] for r in self.task()["runs"]], ["finished", "replaced", "running"])

    def test_failed_start_can_be_retried(self):
        with mock.patch.object(self.runner, "start", side_effect=HarnessError("고장")), self.assertRaises(HarnessError):
            self.verify()
        self.assertEqual(self.task()["status"], "verifying")
        self.verify()

    def test_new_commit_before_start_is_used(self):
        path = config.workers()["sample/T1/run-1"]["path"]
        (Path(path) / "more.txt").write_text("x", encoding="utf-8")
        git(path, "add", ".")
        git(path, "commit", "-q", "-m", "more")
        head = git(path, "rev-parse", "HEAD")
        self.verify(info={"headRefOid": head})
        self.assertEqual((self.task()["head"], self.task()["runs"][-1]["head"]), (head, head))

    def test_only_verifying_tasks(self):
        self.add(owned_paths=["x/"])
        with self.assertRaises(Refused):
            self.verify("T2")


class VerifyRecordTest(VerifyCase):
    def test_pass(self):
        path = None
        self.verify()
        path = self.worker()["path"]
        self.review()
        self.record()
        t = self.task()
        self.assertEqual((t["status"], t["verdict"]["grade"], t["verdict"]["head"]), ("passed", "green", t["head"]))
        self.assertTrue(self.store.read(f"projects/sample/{t['verdict']['review']['file']}"))
        self.assertFalse(Path(path).exists())

    def test_bad_reviews_are_refused(self):
        self.verify()
        cases = [dict(checks=[]), dict(run="run-1"), dict(task="T9"), dict(head="0" * 40), dict(intent=""),
                 dict(checks=[{"id": "M1", "result": "pass", "evidence": "x"}]),
                 dict(findings=[{**FINDING, "severity": "critical"}]), dict(findings=[{**FINDING, "area": "style"}]),
                 dict(findings=[{"severity": "high"}]), dict(schema=2), dict(findings="없음")]
        for case in cases:
            self.review(**case)
            with self.subTest(case), self.assertRaises(HarnessError):
                self.record()
        self.review()
        data = self.worker()["path"] + "/.harness/review.json"
        text = json.loads(Path(data).read_text(encoding="utf-8"))
        for change in ({"evidence": " "}, {"result": "ok"}, {"id": "M1"}):
            bad = json.loads(json.dumps(text))
            bad["checks"][1].update(change)
            Path(data).write_text(json.dumps(bad), encoding="utf-8")
            with self.subTest(change), self.assertRaises(HarnessError):
                self.record()
        self.assertEqual(self.task()["status"], "verifying")

    def test_missing_file_or_working_verifier(self):
        self.verify()
        with self.assertRaises(Refused):
            self.record()
        self.runner.set_status(self.worker()["handle"], "finished")
        with self.assertRaises(Refused):
            self.record()

    def test_implementer_cannot_review_itself(self):
        # 구현 워커가 자기 폴더에 검증 결과를 써도 읽지 않는다
        own = Path(config.workers()["sample/T1/run-1"]["path"])
        self.verify()
        self.review()
        theirs = Path(self.worker()["path"]) / ".harness/review.json"
        (own / ".harness/review.json").write_text(theirs.read_text(encoding="utf-8"), encoding="utf-8")
        theirs.unlink()
        with self.assertRaises(Refused):
            self.record()

    def test_verifier_that_changed_code_is_refused(self):
        self.verify()
        self.review()
        (Path(self.worker()["path"]) / "a.txt").write_text("고침", encoding="utf-8")
        with self.assertRaises(Refused):
            self.record()

    def test_commit_during_verification_is_refused(self):
        self.verify()
        self.review()
        with self.assertRaises(Refused):
            self.record(info={"headRefOid": "1" * 40})
        self.assertEqual(self.task()["status"], "verifying")
        self.assertEqual(self.task()["fix_rounds"], 0)

    def test_medium_is_orange_low_is_green(self):
        self.round(findings=[{**FINDING, "severity": "low"}])
        self.assertEqual(self.task()["verdict"]["grade"], "green")

    def test_medium(self):
        self.round(findings=[{**FINDING, "severity": "medium"}])
        self.assertEqual((self.task()["status"], self.task()["verdict"]["grade"]), ("passed", "orange"))


    def test_example_is_not_a_result(self):
        self.verify()
        w = self.worker()
        text = (Path(w["path"]) / ".harness/brief.md").read_text(encoding="utf-8")
        example = text.split("```json\n")[1].split("```")[0]
        self.review()
        (Path(w["path"]) / ".harness/review.json").write_text(example, encoding="utf-8")
        with self.assertRaises(HarnessError):
            self.record()
        self.review(intent=json.loads(example)["intent"])
        with self.assertRaises(HarnessError):
            self.record()

    def test_only_finished_verifier_is_recorded(self):
        self.verify()
        self.review()
        for status in ("unknown", "failed"):
            self.runner.set_status(self.worker()["handle"], status)
            with self.subTest(status), self.assertRaises(Refused):
                self.record()
        with self.info(), mock.patch.object(github, "pull_files", return_value=self.files):
            verify.record(self.store, "sample", "T1", self.runner, gone=True)

    def test_strange_types_are_format_errors(self):
        self.verify()
        for case in (dict(findings=[{**FINDING, "severity": ["high"]}]), dict(checks=[{"id": ["M1"], "result": "pass", "evidence": "x"}])):
            self.review(**case)
            with self.subTest(case), self.assertRaises(HarnessError):
                self.record()


class HarnessFolderTest(TaskCase):
    def commit(self, make):
        self.add()
        self.start()
        path = Path(self.worker()["path"])
        shutil.rmtree(path / ".harness")
        make(path / ".harness")
        git(path, "add", "-f", ".harness")
        return self.finish

    def test_tracked_folder_is_refused(self):
        def folder(p):
            p.mkdir()
            (p / "brief.md").write_text("x", encoding="utf-8")
        with self.assertRaises(HarnessError):
            self.commit(folder)()

    def test_link_is_refused(self):
        shared = self.tmp / "shared"
        shared.mkdir()
        try:
            (self.tmp / "try").symlink_to(shared, target_is_directory=True)
        except OSError:
            self.skipTest("링크를 만들 수 없는 기기")
        with self.assertRaises(HarnessError):
            self.commit(lambda p: p.symlink_to(shared, target_is_directory=True))()
        self.assertEqual(list(shared.iterdir()), [])


class FixLoopTest(VerifyCase):
    def fail(self):
        return self.round(results={"S2": "fail"}, findings=[FINDING])

    def test_fail_sends_findings_to_same_worker(self):
        self.fail()
        t = self.task()
        self.assertEqual((t["status"], t["fix_rounds"], t["verdict"]["grade"]), ("running", 1, "red"))
        handle = config.workers()["sample/T1/run-1"]["handle"]
        tasks.deliver(self.store, "sample", "T1", self.runner)
        sent = self.runner._load(handle)["sent"][0]
        self.assertIn("중복", sent)
        self.assertIn("S2", sent)
        with self.assertRaises(Refused):
            tasks.deliver(self.store, "sample", "T1", self.runner)

    def test_finish_without_new_commit_is_refused(self):
        self.fail()
        tasks.deliver(self.store, "sample", "T1", self.runner)
        self.runner.set_status(config.workers()["sample/T1/run-1"]["handle"], "finished")
        with self.info(), self.assertRaises(Refused):
            tasks.finish(self.store, "sample", "T1", self.runner, pr=12)

    def test_failed_send_can_be_repeated(self):
        self.fail()
        with mock.patch.object(self.runner, "send", side_effect=HarnessError("x")), self.assertRaises(HarnessError):
            tasks.deliver(self.store, "sample", "T1", self.runner)
        tasks.deliver(self.store, "sample", "T1", self.runner)

    def test_replaced_worker_gets_findings(self):
        self.fail()
        self.start(replace=True)
        text = (Path(self.worker()["path"]) / ".harness/brief.md").read_text(encoding="utf-8")
        self.assertIn("중복", text)
        self.finish()

    def test_three_fixes_then_stop(self):
        for _ in range(3):
            self.fail()
            self.fix()
        self.fail()
        t = self.task()
        self.assertEqual((t["status"], t["fix_rounds"]), ("blocked", 3))
        d = decisions.get(self.store, "sample", t["blocked_by"]["decision"])
        self.assertIsNone(d["answer"])
        with self.assertRaises(Refused):
            tasks.deliver(self.store, "sample", "T1", self.runner)
        with self.assertRaises(HarnessError):
            decisions.answer(self.store, "sample", d["id"], "통과", "accept_skip", self.runner)
        decisions.answer(self.store, "sample", d["id"], "한 번 더", "extra_round", self.runner)
        self.assertIn("한 번 더", self.runner._load(self.worker("T1", "implement")["handle"])["sent"][-1])
        self.finish()
        self.fail()
        self.assertEqual((self.task()["status"], self.task()["fix_rounds"]), ("blocked", 4))

    def test_skip_waits_for_user(self):
        self.round(results={"S2": "skip"})
        t = self.task()
        self.assertEqual((t["status"], t["fix_rounds"]), ("blocked", 0))
        decisions.answer(self.store, "sample", t["blocked_by"]["decision"], "받아들임", "accept_skip", self.runner)
        t = self.task()
        self.assertEqual((t["status"], t["verdict"]["accepted_skips"]), ("passed", ["S2"]))

    def test_skip_can_be_verified_again(self):
        self.round(results={"S2": "skip"})
        decisions.answer(self.store, "sample", self.task()["blocked_by"]["decision"], "다시", "resume", self.runner)
        self.round()
        self.assertEqual(self.task()["status"], "passed")

    def test_user_rejects_passed_task(self):
        self.round()
        did = decisions.ask(self.store, "sample", decisions.simple(
            "병합할까", "검증 통과", "없음", [("병합", "합친다", "green", "resume"), ("다시", "고친다", "green", "reject")], "통과했다"), "T1")
        decisions.answer(self.store, "sample", did, "이름을 바꿔 주세요", "reject", self.runner)
        sent = self.runner._load(config.workers()["sample/T1/run-1"]["handle"])["sent"][0]
        self.assertIn("이름을 바꿔 주세요", sent)


    def test_stuck_task_cannot_go_around_the_fix(self):
        for _ in range(3):
            self.fail()
            self.fix()
        self.fail()
        with self.assertRaises(HarnessError):
            decisions.answer(self.store, "sample", "D1", "다시", "resume", self.runner)
        self.ok("decision", "answer", "sample", "D1", "--answer", "1")  # 추천안의 효과를 그대로 쓴다
        self.assertEqual((self.task()["status"], self.task()["extra_rounds"]), ("running", 1))
        self.assertIn("방향을 바꿔", self.runner._load(self.worker("T1", "implement")["handle"])["sent"][-1])

    def test_wrong_finding_can_be_dismissed(self):
        self.fail()
        tasks.deliver(self.store, "sample", "T1", self.runner)
        self.runner.set_status(self.worker("T1", "implement")["handle"], "finished")
        did = decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        decisions.answer(self.store, "sample", did, "지적이 틀렸다", "dismiss", self.runner)
        with self.info():
            tasks.finish(self.store, "sample", "T1", self.runner, pr=12)
        self.verify()
        self.assertIn("지적이 틀렸다", (Path(self.worker()["path"]) / ".harness/brief.md").read_text(encoding="utf-8"))
        self.review()
        self.record()
        self.assertEqual(self.task()["status"], "passed")

    def test_findings_reach_worker_replaced_after_delivery(self):
        self.fail()
        tasks.deliver(self.store, "sample", "T1", self.runner)
        self.start(replace=True)
        self.assertIn("중복", (Path(self.worker()["path"]) / ".harness/brief.md").read_text(encoding="utf-8"))

    def test_answer_joins_waiting_fix(self):
        self.fail()
        did = decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        decisions.answer(self.store, "sample", did, "키 이름은 order-key", "resume", self.runner)
        sent = self.runner._load(self.worker("T1", "implement")["handle"])["sent"][-1]
        self.assertIn("중복", sent)
        self.assertIn("order-key", sent)

    def test_cancel_while_sending(self):
        self.fail()
        original = self.runner.send

        def send(*a):
            handle = original(*a)
            tasks.cancel(self.store, "sample", "T1", self.runner, "그만", gone=True)
            return handle
        with mock.patch.object(self.runner, "send", send), self.assertRaises(Refused):
            tasks.deliver(self.store, "sample", "T1", self.runner)
        self.assertNotIn("running", [r["state"] for r in self.task()["runs"]])
        self.assertEqual([f for f in self.runner._dir().glob("*.json") if self.runner.status(f.stem) == "working"], [])
        self.cli("task", "clean", "sample", "T1")
        self.assertNotIn(None, [w.get("path") for w in config.workers().values()])


class ReportFlowTest(TaskCase):
    def write(self, text):
        w = self.worker("T1", "implement")
        (Path(w["path"]) / ".harness/report.md").write_text(text, encoding="utf-8")
        self.runner.set_status(w["handle"], "finished")

    def round(self, result):
        verify.start(self.store, "sample", "T1", self.runner)
        VerifyCase.review(self, results={"S2": result})
        return verify.record(self.store, "sample", "T1", self.runner)

    def setUp(self):
        super().setUp()
        self.add(kind="report", owned_paths=None)
        self.start()
        self.write("첫 보고서")
        tasks.finish(self.store, "sample", "T1", self.runner)

    def test_fix_and_pass(self):
        self.round("fail")
        tasks.deliver(self.store, "sample", "T1", self.runner)
        sent = self.runner._load(self.worker("T1", "implement")["handle"])["sent"][-1]
        self.assertIn("report.md", sent)
        self.assertNotIn("PR", sent)
        self.write("첫 보고서")
        with self.assertRaises(Refused):
            tasks.finish(self.store, "sample", "T1", self.runner)
        self.write("고친 보고서")
        tasks.finish(self.store, "sample", "T1", self.runner)
        self.round("pass")
        self.assertEqual(self.task()["status"], "passed")
        self.assertEqual(tasks.done(self.store, "sample", "T1", self.runner), ("done", []))

    def test_old_review_does_not_pass_new_report(self):
        verify.start(self.store, "sample", "T1", self.runner)
        VerifyCase.review(self)
        did = decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        with self.assertRaises(HarnessError):  # 판정이 없으면 고칠 것도 없다
            decisions.answer(self.store, "sample", did, "고치자", "extra_round", self.runner)
        with tasks.edit(self.store, "sample", "T1", "시험") as t:
            t.update(status="verifying", report_file="reports/T1-2.json")
        with self.assertRaises(Refused):
            verify.record(self.store, "sample", "T1", self.runner)


class DoneTest(VerifyCase):
    def done(self, **info):
        with self.info(**info):
            return tasks.done(self.store, "sample", "T1", self.runner)

    def test_merged_same_head(self):
        self.round()
        self.done(state="MERGED")
        self.assertEqual(self.task()["status"], "done")
        self.assertEqual(config.workers(), {})
        self.assertEqual(len(git(self.repo, "worktree", "list").splitlines()), 1)

    def test_not_merged_yet(self):
        self.round()
        with self.assertRaises(Refused):
            self.done()
        self.assertEqual(self.task()["status"], "passed")

    def test_new_commit_invalidates_verdict(self):
        self.round()
        self.done(headRefOid="1" * 40)
        t = self.task()
        self.assertEqual((t["status"], t["verdict"], t["head"]), ("verifying", None, "1" * 40))

    def test_merged_with_other_head_is_marked(self):
        self.round()
        self.done(state="MERGED", headRefOid="1" * 40)
        self.assertEqual(self.task()["status"], "merged_unverified")
        self.assertIn("검증 없이 병합", self.ok("status"))

    def test_merged_before_verdict_is_marked(self):
        self.done(state="MERGED")
        self.assertEqual(self.task()["status"], "merged_unverified")

    def test_merged_while_asking_about_merge(self):
        self.round()
        decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        self.done(state="MERGED")
        self.assertEqual((self.task()["status"], self.task()["blocked_by"]), ("done", None))

    def test_clean_does_not_remove_folder_of_living_session(self):
        self.verify()
        path = Path(self.worker()["path"])
        with mock.patch.object(self.runner, "stop", return_value=False):
            self.done(state="MERGED")
            self.assertTrue(tasks.clean(self.store, "sample", "T1", self.runner))
            self.assertTrue(path.exists())
            self.assertEqual(tasks.clean(self.store, "sample", "T1", self.runner, gone=True), [])
        self.assertFalse(path.exists())
        self.assertNotIn("running", [r["state"] for r in self.task()["runs"]])

    def test_closed_pr(self):
        self.round()
        with self.assertRaises(Refused):
            self.done(state="CLOSED")
