import json
from pathlib import Path
from unittest import mock

from harness import decisions, github, tasks, verify
from harness.store import HarnessError, Refused
from tests.helpers import git
from tests.test_tasks import QUESTION, TaskCase
from tests.test_verify import FINDING


class VerifyPrTest(TaskCase):
    """하네스로 맡기지 않고 사람이 연 세션에서 올린 PR."""

    def setUp(self):
        super().setUp()
        self.ok("project", "set", "sample", "--test-command", "npm test")
        self.files = [{"filename": "src/pay.ts", "additions": 3, "deletions": 1},
                      {"filename": "src/new [a].ts", "previous_filename": "src/old.ts", "additions": 0, "deletions": 0}]
        git(self.repo, "switch", "-q", "-c", "feat/pay")
        self.push()

    def push(self):
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "work")
        self.head = git(self.repo, "rev-parse", "HEAD")

    def github(self, **changes):
        info = {"number": 7, "state": "OPEN", "headRefName": "feat/pay", "baseRefName": "main", "headRefOid": self.head,
                "mergedAt": None, "labels": [], "title": "결제  추가", "isCrossRepository": False, **changes}
        return mock.patch.multiple(github, pull_request=mock.Mock(return_value=info), pull_files=mock.Mock(return_value=self.files))

    def verify(self, data=None, **changes):
        with self.github(**changes):
            return verify.pull_request(self.store, "sample", changes.get("number", 7), self.runner, data)[0]

    def record(self, findings=(), skip=()):
        t = self.task()
        run = tasks.last_run(t, "verify")
        data = {"schema": 1, "task": "T1", "run": run["id"], "head": run["head"], "intent": "의도", "architecture": "구조", "findings": list(findings),
                "checks": [{"id": i["id"], "result": "skip" if i["id"] in skip else "pass", "evidence": "확인함"} for i in t["measures"] + t["scenarios"]]}
        w = self.worker()
        Path(w["path"], ".harness/review.json").write_text(json.dumps(data), encoding="utf-8")
        self.runner.set_status(w["handle"], "finished")
        with self.github():
            return verify.record(self.store, "sample", "T1", self.runner)

    def test_pull_request_gets_a_review_and_a_risk_grade(self):
        self.assertEqual(self.verify(), "T1")
        t = self.task()
        self.assertEqual((t["status"], t["title"], t["branch"], t["pr"], t["head"]), ("verifying", "결제 추가", "feat/pay", 7, self.head))
        self.assertEqual((t["measures"][0]["command"], t["scenarios"][0]["kind"]), ("npm test", "문제"))
        self.assertEqual(t["owned_paths"], ["src/new [a].ts", "src/old.ts", "src/pay.ts"])
        text = Path(self.worker()["path"], ".harness/brief.md").read_text(encoding="utf-8")
        for part in ("PR #7의 제목과 본문이 약속한 것", "맡은 경로: PR이 바꾼 파일 모두", "가장 잘못되기 쉬운 상황"):
            self.assertIn(part, text)
        self.files.append({"filename": "src/later.ts", "additions": 1, "deletions": 0})
        self.record()
        t = self.task()
        self.assertEqual((t["status"], t["verdict"]["outside"]), ("passed", []))
        self.assertIsNotNone(t["verdict"]["risk"])
        self.assertIn("src/later.ts", t["owned_paths"])
        with self.github(state="MERGED", mergedAt="2027-01-05T00:00:00Z"):
            self.assertEqual(tasks.done(self.store, "sample", "T1", self.runner)[0], "done")

    def test_fixed_commit_is_verified_again_with_the_same_command(self):
        self.verify()
        self.record([FINDING])
        self.assertEqual((self.task()["status"], self.task()["fix_rounds"]), ("running", 1))
        self.assertIn("harness verify pr sample 7", self.ok("status", "sample"))
        text = self.ok("task", "retry", "sample", "T1")
        for part in (FINDING["summary"], "npm test", "`harness verify pr sample 7`를 다시", "PR 본문에 적는다"):
            self.assertIn(part, text)
        self.assertNotIn("처음 지시문", text)
        with self.assertRaisesRegex(Refused, "떨어진 커밋 그대로"):
            self.verify()
        self.push()
        self.assertEqual(self.verify(), "T1")
        self.assertEqual((self.task()["head"], self.task()["request"]), (self.head, None))
        self.record()
        self.assertEqual(self.task()["status"], "passed")
        with self.assertRaisesRegex(Refused, "이미 검증을 통과"):
            self.verify()
        self.push()
        self.verify()
        self.assertEqual(self.task()["status"], "verifying")

    def test_three_failed_fixes_ask_the_user(self):
        for _ in range(tasks.MAX_FIXES + 1):
            self.verify()
            self.record([FINDING])
            self.push()
        self.assertEqual(self.task()["status"], "blocked")
        with self.assertRaisesRegex(Refused, "결정을 기다립니다"):
            self.verify()
        notes = decisions.answer(self.store, "sample", "D1", "1", None, self.runner)
        self.assertIn("PR을 올린 세션에", notes[0])
        self.assertIn(FINDING["summary"], notes[0])
        self.verify()
        self.assertEqual(self.task()["status"], "verifying")

    def test_skipped_check_asks_the_user(self):
        self.verify()
        self.record(skip=["S1"])
        self.assertEqual(self.task()["status"], "blocked")
        decisions.answer(self.store, "sample", "D1", "1", None, self.runner)
        self.assertEqual(self.task()["status"], "verifying")
        self.verify()

    def test_own_criteria(self):
        for bad in ({"owned_paths": ["src/"]}, {"branch": "x"}, {"measures": []}, []):
            with self.subTest(bad), self.assertRaises(HarnessError):
                self.verify(bad)
        self.assertEqual(tasks.all_tasks(self.store), [])
        self.verify({"goal": "결제가 한 번만 된다", "measures": [{"command": "npm run pay", "target": "통과"}], "no_scenario_reason": "문서만 바꿈"})
        t = self.task()
        self.assertEqual((t["goal"], t["measures"][0]["command"], t["scenarios"]), ("결제가 한 번만 된다", "npm run pay", []))

    def test_project_without_a_test_command(self):
        with self.store.transaction("테스트 명령 지우기") as tx:
            path = tasks.projects.rel("sample")
            tx.write(path, {**tx.read(path), "test_command": None})
        with self.assertRaisesRegex(HarnessError, "--test-command"):
            self.verify()
        self.verify({"measures": [{"command": "직접 본다", "target": "된다"}]})

    def test_pull_requests_that_are_not_taken(self):
        for changes, why in (({"state": "MERGED"}, "열린 PR이 아닙니다"), ({"baseRefName": "feat/first"}, "위에 쌓은 PR"),
                             ({"isCrossRepository": True}, "다른 레포에서 온 PR")):
            with self.subTest(changes), self.assertRaisesRegex(Refused, why):
                self.verify(**changes)
        self.assertEqual(tasks.all_tasks(self.store), [])

    def test_harness_task_is_not_registered_twice(self):
        self.add(branch="feat/other")
        with self.assertRaisesRegex(Refused, "하네스가 맡긴 T1"):
            self.verify(headRefName="feat/other")
        self.verify()
        with self.assertRaisesRegex(Refused, "PR #7로 등록.*harness task done sample T2, 아니면"):
            self.verify(number=8)

    def test_overlap_does_not_stop_a_review_but_new_work_waits(self):
        self.add(owned_paths=["src/"])
        self.start()
        self.assertEqual(self.verify(), "T2")
        tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        self.add(owned_paths=["src/pay.ts"])
        with self.assertRaisesRegex(Refused, "T2가 같은 파일"):
            self.start("T3")

    def test_limit_still_counts(self):
        for n in range(tasks.MAX_ACTIVE):
            self.start(self.add(owned_paths=[f"p{n}/"]))
        with self.assertRaisesRegex(Refused, "동시에 최대"):
            self.verify()

    def test_there_is_no_worker_to_replace_or_finish(self):
        self.verify()
        self.record([FINDING])
        with self.assertRaisesRegex(Refused, "harness verify pr sample 7"):
            self.start(replace=True)
        with self.assertRaisesRegex(Refused, "harness verify pr sample 7"):
            tasks.finish(self.store, "sample", "T1", self.runner, pr=7)
        decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        notes = decisions.answer(self.store, "sample", "D1", "1", None, self.runner)
        self.assertIn("요청 키", notes[0])

    def test_cancelled_pull_request_can_be_registered_again(self):
        self.verify()
        tasks.cancel(self.store, "sample", "T1", self.runner, "기준 바꿈")
        self.assertEqual(self.verify(), "T2")

    def test_registered_pull_request_does_not_stop_work_in_progress(self):
        self.add(owned_paths=["src/"])
        self.start()
        self.runner.set_status(self.worker()["handle"], "finished")
        decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        self.verify()
        self.assertEqual(decisions.answer(self.store, "sample", "D1", "1", None, self.runner), [])
        self.assertEqual(self.task()["status"], "running")

    def test_cancel_does_not_erase_failures(self):
        self.verify()
        self.record([FINDING])
        tasks.cancel(self.store, "sample", "T1", self.runner, "기준 바꿈")
        with self.assertRaisesRegex(Refused, "T1에서 이미 검증에 떨어진 커밋"):
            self.verify()
        with self.assertRaisesRegex(Refused, "T1에서 이미"):
            self.verify(number=8)  # 같은 커밋으로 새 PR을 올려도 같다
        old = self.head
        self.push()
        self.assertEqual(self.verify(), "T2")
        self.assertEqual((self.task("T2")["fix_rounds"], len(self.task("T2")["rejected"])), (1, 1))
        tasks.cancel(self.store, "sample", "T2", self.runner, "되돌림")
        self.head = old
        with self.assertRaisesRegex(Refused, "verify show sample T1"):  # 실제로 떨어진 작업을 알려 준다
            self.verify()

    def test_wrong_criteria_can_be_replaced_after_the_user_dismisses(self):
        new = {"measures": [{"command": "npm run pay", "target": "통과"}]}
        self.verify()
        self.record([FINDING])
        with self.assertRaisesRegex(Refused, "decision ask sample --task T1"):
            self.verify(new)
        decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        decisions.answer(self.store, "sample", "D1", "기준이 틀렸다", "dismiss", self.runner)
        with self.assertRaisesRegex(Refused, "task cancel sample T1"):
            self.verify(new)
        tasks.cancel(self.store, "sample", "T1", self.runner, "기준 바꿈")
        self.assertEqual(self.verify(new), "T2")

    def test_answer_after_cancel_has_no_next_step(self):
        self.verify()
        self.record(skip=["S1"])
        tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        with mock.patch("harness.cli.get_runner", return_value=self.runner):
            self.assertNotIn("다음:", self.ok("decision", "answer", "sample", "D1", "--answer", "1"))

    def test_dismissed_finding_is_verified_again_without_a_new_commit(self):
        self.verify()
        self.record([FINDING])
        decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
        with mock.patch("harness.cli.get_runner", return_value=self.runner):
            out = self.ok("decision", "answer", "sample", "D1", "--answer", "지적이 틀렸다", "--effect", "dismiss")
        self.assertIn("다음: harness verify pr sample 7", out)
        self.assertNotIn("task retry", self.ok("status", "sample"))
        self.verify()
        self.assertEqual(self.task()["status"], "verifying")

    def test_calling_again_during_a_review(self):
        self.verify()
        with self.assertRaisesRegex(Refused, "harness verify start sample T1 --replace"):
            self.verify()

    def test_renamed_branch_is_the_same_pull_request(self):
        self.verify()
        self.record([FINDING])
        self.push()
        self.assertEqual(self.verify(headRefName="feat/pay-2"), "T1")
        self.assertEqual(self.task()["branch"], "feat/pay-2")

    def test_commit_is_fetched_and_a_failed_start_can_be_repeated(self):
        origin, other = self.tmp / "origin.git", self.tmp / "other"
        git(self.tmp, "clone", "-q", "--bare", str(self.repo), str(origin))
        git(self.repo, "remote", "add", "origin", str(origin))
        git(self.tmp, "clone", "-q", "-b", "feat/pay", str(origin), str(other))
        git(other, "commit", "-q", "--allow-empty", "-m", "다른 기기")
        self.head = git(other, "rev-parse", "HEAD")
        with self.assertRaises(HarnessError):
            self.verify()  # 아직 올리지 않았다
        self.assertEqual(self.task()["status"], "verifying")
        git(other, "push", "-q", "origin", "HEAD:refs/heads/feat/pay")
        self.assertEqual(self.verify(), "T1")
        self.assertEqual(git(self.worker()["path"], "rev-parse", "HEAD"), self.head)

    def test_branch_name_is_not_read_as_an_option(self):
        git(self.repo, "remote", "add", "origin", str(self.repo))
        with self.assertRaises(HarnessError):
            self.verify(headRefName=f"--upload-pack=touch {self.tmp / 'ran'};git-upload-pack")
        self.assertFalse((self.tmp / "ran").exists())

    def test_command(self):
        with self.github(), mock.patch("harness.cli.get_runner", return_value=self.runner):
            self.assertIn("harness verify record sample T1", self.ok("verify", "pr", "sample", "7"))
