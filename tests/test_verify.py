import contextlib
import json
import shutil
from pathlib import Path
from unittest import mock

from harness import config, decisions, github, tasks, verify
from harness.store import HarnessError, Refused, file_lock
from tests.helpers import git
from tests.test_tasks import QUESTION, TaskCase, spec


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


class WaitForMergeTest(VerifyCase):
    def test_same_files_wait_until_the_pull_request_is_merged(self):
        self.round()
        self.assertEqual(self.task()["status"], "passed")
        self.add(owned_paths=["src/order/pay.ts"])
        self.add(owned_paths=["docs/"])
        with self.assertRaisesRegex(Refused, r"PR #12가 같은 파일.*\n병합하고 harness task done sample T1.*\n.*cancel sample T1로 그만두고 PR #12를 닫으세요"):
            self.start("T2")
        self.assertEqual((self.task("T2")["status"], self.task("T2")["runs"]), ("todo", []))
        self.start("T3")  # 겹치지 않으면 기다리지 않는다
        with self.info(state="MERGED", mergedAt="2027-01-05T00:00:00Z"):
            tasks.done(self.store, "sample", "T1", self.runner)
        self.start("T2")
        self.assertEqual(self.task("T2")["status"], "running")

    def test_blocked_pull_request_also_holds_its_files(self):
        self.round()
        decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        self.assertEqual(self.task()["status"], "blocked")
        self.add()
        with self.assertRaisesRegex(Refused, "막혀 있습니다. harness status"):
            self.start("T2")

    def test_blocked_before_the_pull_request_is_recorded(self):
        self.add(owned_paths=["docs/"])
        self.start("T2")
        self.runner.set_status(self.worker("T2")["handle"], "finished")
        decisions.ask(self.store, "sample", QUESTION, "T2", self.runner)
        with tasks.edit(self.store, "sample", "T2", "끝난 워커") as t:
            t["runs"][-1]["state"] = "finished"
        self.assertEqual((self.task("T2")["status"], self.task("T2")["pr"]), ("blocked", None))
        self.add(owned_paths=["docs/a.md"])
        with self.assertRaisesRegex(Refused, "막혀 있습니다. harness status"):
            self.start("T3")
        tasks.cancel(self.store, "sample", "T2", self.runner, "그만둠")
        self.start("T3")

    def test_reports_and_other_projects_do_not_wait(self):
        self.round()
        report = self.add(kind="report")
        self.start(report)
        with tasks.edit(self.store, "sample", report, "끝난 보고서") as t:
            t["status"] = "passed"
        self.ok("project", "add", "other", "--repo", "owner/other", "--local-path", self.repo)
        tasks.add(self.store, "other", spec(branch="work/other-1"))
        tasks.start(self.store, "other", tasks.add(self.store, "other", spec(branch="work/other-2")), self.runner)  # T1과 번호가 다르다
        with self.info(state="MERGED", mergedAt="2027-01-05T00:00:00Z"):
            tasks.done(self.store, "sample", "T1", self.runner)
        self.start(self.add())  # 끝난 보고서도 막지 않는다

    def test_started_task_is_not_stopped_by_a_waiting_one(self):
        """이 규칙이 없던 때 함께 시작한 작업. 서로 기다리다 둘 다 멈추면 안 된다."""
        self.add(owned_paths=["docs/"])
        self.start("T2")
        self.round()
        with tasks.edit(self.store, "sample", "T2", "예전 기록") as t:
            t["owned_paths"] = ["src/order/"]
        did = decisions.ask(self.store, "sample", QUESTION, "T2", self.runner)
        decisions.answer(self.store, "sample", did, "1", "resume", self.runner)
        self.assertEqual(self.task("T2")["status"], "running")

    def test_waiting_task_leaves_room_for_others(self):
        self.round()
        for n in range(tasks.MAX_ACTIVE):
            self.start(self.add(owned_paths=[f"p{n}/"]))

    def test_old_problem_does_not_fail_the_review(self):
        self.round(findings=[{**FINDING, "severity": "low", "summary": "전부터 있던 문제: 중복"}])
        self.assertEqual(self.task()["status"], "passed")
        with self.info():
            self.assertIn("  - 전부터 있던 문제: 중복, a.ts:1", self.ok("report", "sample"))

    def test_old_problem_cannot_fail_the_review(self):
        self.verify()
        for severity in ("high", "medium"):
            self.review(findings=[{**FINDING, "severity": severity, "summary": "전부터 있던 문제: 중복"}])
            with self.subTest(severity), self.assertRaisesRegex(HarnessError, "low로 적습니다"):
                self.record()
            self.assertEqual((self.task()["status"], self.task()["fix_rounds"]), ("verifying", 0))

    def report_shows(self, **info):
        with self.info(**info):
            self.assertIn("  - 전부터 있던 문제: 중복, a.ts:1", out := self.ok("report", "sample"))
        return out

    def test_report_shows_old_problems_in_every_state(self):
        old = {**FINDING, "severity": "low", "summary": "전부터 있던 문제: 중복"}
        self.round(findings=[old], diagram="flowchart LR\n  A --> B")
        out = self.report_shows()
        self.assertLess(out.index("전부터 있던 문제"), out.index("구조:"))  # 그림 뒤에 두면 작업 항목에서 떨어진다
        self.report_shows(state="CLOSED")
        with mock.patch.object(github, "pull_request", side_effect=HarnessError("연결 실패")):
            self.assertIn("전부터 있던 문제: 중복", self.ok("report", "sample"))
        decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        self.report_shows()

    def test_verifier_must_prove_the_problem_is_old(self):
        self.verify()
        text = (Path(self.worker()["path"]) / ".harness/brief.md").read_text(encoding="utf-8")
        for part in ("`low`로 적고 `summary`를 `전부터 있던 문제:`로", "구현 전 코드에서도 똑같이 나는지 직접 확인하고", "PR은 #12이고 기준 브랜치는 `main`",
                     "git merge-base origin/main HEAD", "PR 본문에 적힌 `전부터 있던 문제:`도"):
            self.assertIn(part, text)

    def test_fix_request_leaves_old_problems_alone(self):
        self.round(findings=[FINDING, {**FINDING, "severity": "low", "summary": "전부터 있던 문제: 중복"}])
        text = tasks.request_text(self.store, "sample", self.task())
        self.assertIn("`전부터 있던 문제:`로 시작하는 지적은", text)
        self.assertIn("그 문제 때문에 재는 방법을 채울 수 없으면 멈추고 묻는다", text)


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

    def test_replaced_start_folder_is_cleaned_later(self):
        real, folders = self.runner.prepare, []

        def prepare(*args):
            self.runner.prepare = real
            folders.append(Path(real(*args)))
            self.verify(replace=True)
            return str(folders[0])
        self.runner.prepare = prepare
        with self.assertRaises(HarnessError):
            self.verify()
        self.assertEqual(self.runner.status(self.worker()["handle"]), "working")
        self.review()
        self.record()
        self.assertFalse(folders[0].exists())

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
        line = next(x for x in text.splitlines() if x.strip().startswith('`{"severity"'))
        self.review(findings=[json.loads(line.strip().strip("`"))])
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

    def test_other_case_is_refused(self):
        def folder(p):
            p.with_name(".Harness").mkdir()
            (p.with_name(".Harness") / "brief.md").write_text("x", encoding="utf-8")
            git(p.parent, "add", "-f", ".Harness")
            (p.parent / ".harness").mkdir(exist_ok=True)
        with self.assertRaisesRegex(Refused, "커밋돼"):
            self.commit(folder)()

    def test_link_to_a_file_outside_is_not_followed(self):
        self.add()
        self.start()
        folder, outside = Path(self.worker()["path"]), self.tmp / "outside.md"
        (folder / ".harness/brief.md").unlink()
        try:
            (folder / ".harness/brief.md").symlink_to(outside)
        except OSError:
            self.skipTest("링크를 만들 수 없는 기기")
        self.start(replace=True)
        self.assertFalse(outside.exists())

    def test_verifier_folder_is_checked_too(self):
        self.add()
        self.start()
        self.finish()
        with mock.patch.object(github, "pull_request", return_value={
                "number": 12, "state": "OPEN", "headRefName": self.task()["branch"], "baseRefName": "main", "headRefOid": self.task()["head"]}):
            verify.start(self.store, "sample", "T1", self.runner)
            w = self.worker()
            self.runner.set_status(w["handle"], "finished")
            git(w["path"], "add", "-f", ".harness/brief.md")
            with self.assertRaisesRegex(Refused, "커밋돼"):
                verify.record(self.store, "sample", "T1", self.runner)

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

    def brief(self):
        return (Path(self.worker()["path"]) / ".harness/brief.md").read_text(encoding="utf-8")

    def ask(self, answer, effect, send=True):
        did = decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        with contextlib.nullcontext() if send else mock.patch.object(self.runner, "send", side_effect=HarnessError("x")):
            decisions.answer(self.store, "sample", did, answer, effect, self.runner)

    def test_findings_reach_new_worker_with_unsent_answer(self):
        self.fail()
        tasks.deliver(self.store, "sample", "T1", self.runner)
        self.ask("키 이름은 order-key", "resume", send=False)
        self.start(replace=True)
        self.assertIn("중복", self.brief())
        self.assertIn("order-key", self.brief())

    def test_verifier_knows_what_was_dismissed(self):
        for _ in range(3):
            self.fail()
            self.fix()
        self.fail()
        self.ok("decision", "answer", "sample", "D1", "--answer", "2")
        self.verify()
        self.assertIn("틀렸다고 정했다", self.brief())
        self.assertIn(FINDING["scenario"], self.brief())

    def test_new_worker_does_not_fix_dismissed_findings(self):
        self.fail()
        tasks.deliver(self.store, "sample", "T1", self.runner)
        self.ask("지적이 틀렸다", "dismiss")
        self.start(replace=True)
        self.assertNotIn("# 수정 요청", self.brief())

    def test_dismiss_keeps_unsent_answer(self):
        self.fail()
        self.ask("키 이름은 order-key", "resume", send=False)
        self.ask("지적이 틀렸다", "dismiss")
        sent = self.runner._load(self.worker("T1", "implement")["handle"])["sent"][-1]
        self.assertIn("order-key", sent)
        self.assertNotIn("# 수정 요청", sent)

    def test_any_rejected_commit_stays_rejected(self):
        first = self.task()["head"]
        self.fail()
        self.fix()
        self.fail()
        tasks.deliver(self.store, "sample", "T1", self.runner)
        w = self.worker("T1", "implement")
        self.runner.set_status(w["handle"], "finished")
        git(w["path"], "reset", "-q", "--hard", first)
        with self.info(headRefOid=first), self.assertRaisesRegex(Refused, "떨어진 커밋"):
            tasks.finish(self.store, "sample", "T1", self.runner, pr=12)
        self.finish()
        with self.assertRaisesRegex(Refused, "떨어진 커밋"):
            self.verify(info={"headRefOid": first})

    def test_user_rejected_commit_stays_rejected(self):
        self.round()
        self.ask("다시", "reject")
        self.runner.set_status(self.worker("T1", "implement")["handle"], "finished")
        with self.info(), self.assertRaisesRegex(Refused, "떨어진 커밋"):
            tasks.finish(self.store, "sample", "T1", self.runner, pr=12)

    def test_request_changed_while_sending_is_kept(self):
        self.fail()
        real = self.runner.send

        def send(*args):
            with tasks.edit(self.store, "sample", "T1", "그사이") as task:
                task["request"]["note"] = "새 답"
            return real(*args)
        with mock.patch.object(self.runner, "send", send):
            tasks.deliver(self.store, "sample", "T1", self.runner)
        self.assertEqual(self.task()["request"]["note"], "새 답")

    def test_stop_after_send_does_not_hold_the_lock(self):
        self.fail()
        real, free = self.runner.send, []

        def send(*args):
            handle = real(*args)
            tasks.cancel(self.store, "sample", "T1", self.runner, "그만", gone=True)
            return handle

        def stop(handle):
            with file_lock(self.store.lock_path, 1):
                free.append(handle)
            return True
        with mock.patch.object(self.runner, "send", send), mock.patch.object(self.runner, "stop", stop), self.assertRaises(Refused):
            tasks.deliver(self.store, "sample", "T1", self.runner)
        self.assertEqual(len(free), 1)

    def test_clean_keeps_folder_of_worker_that_may_be_alive(self):
        self.round()
        self.assertEqual(self.task()["runs"][0]["state"], "finished")
        with mock.patch.object(self.runner, "stop", return_value=False), self.info(state="MERGED"):
            status, notes = tasks.done(self.store, "sample", "T1", self.runner)
        self.assertEqual((status, len(notes)), ("done", 1))
        self.assertTrue(Path(self.worker("T1", "implement")["path"]).is_dir())
        self.assertEqual(tasks.clean(self.store, "sample", "T1", self.runner), [])
        self.assertEqual(config.workers(), {})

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
        self.assertEqual(self.task()["report_file"], "reports/T1-2.json")
        self.round("fail")
        tasks.deliver(self.store, "sample", "T1", self.runner)
        self.write("첫 보고서")
        with self.assertRaises(Refused):
            tasks.finish(self.store, "sample", "T1", self.runner)
        self.write("다시 고친 보고서")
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
