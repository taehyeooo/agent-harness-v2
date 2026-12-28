"""매니저의 병합. 실제 GitHub은 부르지 않는다."""
import os
import sys
import unittest
from unittest import mock

from harness import config, github, guard, merge, tasks
from harness.store import HarnessError, Refused
from tests.test_verify import VerifyCase

HEAD = "a" * 40


class MergeTest(VerifyCase):
    def setUp(self):
        super().setUp()
        self.round()
        with tasks.edit(self.store, "sample", "T1", "긴 커밋 번호") as t:
            t["head"] = t["verdict"]["head"] = HEAD
        with config.edit() as c:
            c.update(guard_projects=["sample"], guard_command=sys.executable)

    def allow(self, how="--no-deploys"):
        self.ok("guard", "allow-merge", "sample", how)

    def change(self, verdict=None, **fields):
        with tasks.edit(self.store, "sample", "T1", "바꿈") as t:
            t.update(fields)
            if t["verdict"]:
                t["verdict"].update(verdict or {})

    def merge(self, after="MERGED", **info):
        """(부른 gh 명령들). 거절하면 Refused가 난다."""
        t = self.task()
        now = {"number": 12, "state": "OPEN", "headRefName": t["branch"], "baseRefName": "main", "headRefOid": HEAD, "mergedAt": None,
               "labels": [], "isDraft": True, **info}
        self.calls = []
        with mock.patch.object(github, "pull_request", side_effect=[now, {**now, "state": after}]), \
                mock.patch.object(github, "gh", side_effect=lambda *a: self.calls.append(a)):
            merge.merge(self.store, "sample", "T1")
        return self.calls

    def refused(self, text, **info):
        with self.assertRaisesRegex(HarnessError, text):
            self.merge(**info)
        self.assertEqual(self.calls, [])

    def test_off_by_default(self):
        self.refused("꺼져 있습니다")

    def test_merges_only_the_judged_commit(self):
        self.allow()
        for grade in ("green", "orange"):
            self.change({"grade": grade})
            with self.subTest(grade):
                ready, done = self.merge()
                self.assertEqual(ready[:3], ("pr", "ready", "12"))
                self.assertEqual(done, ("pr", "merge", "12", "-R", "owner/sample", "--merge", "--match-head-commit", HEAD))
        self.assertEqual(len(self.merge(isDraft=False)), 1)

    def test_other_commit_is_refused(self):
        self.allow()
        self.refused("커밋이 바뀌었습니다", headRefOid="b" * 40)

    def test_bad_verdicts_are_refused(self):
        self.allow()
        self.change({"grade": "red"})
        self.refused("🔴")
        self.change({"grade": "모름"})
        self.refused("모름")
        self.change({"grade": "green", "accepted_skips": ["S1"]})
        self.refused("S1")
        self.change({"accepted_skips": []}, status="verifying")
        self.refused("통과한 작업이 아닙니다")

    def test_no_verdict_and_failed_review_are_refused(self):
        self.allow()
        with tasks.edit(self.store, "sample", "T1", "판정 지움") as t:
            t["verdict"] = None
        self.refused("통과한 작업이 아닙니다")

    def test_pull_request_state_is_checked(self):
        self.allow()
        self.refused("열린 PR이 아닙니다", state="CLOSED")
        self.refused("task done", state="MERGED")
        self.refused("", baseRefName="other")
        self.refused("Actions", labels=[{"name": "risk:unknown"}])

    def test_unfinished_merge_is_not_reported_as_done(self):
        self.allow()
        with self.assertRaisesRegex(Refused, "아직 병합되지"):
            self.merge(after="OPEN")

    def test_worker_is_refused(self):
        self.allow()
        folder = self.tmp / "worker"
        folder.mkdir()
        config.set_worker("sample/T9/run-1", {"path": str(folder), "role": "implement", "handle": "x"})
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(folder)}):
            self.refused("워커")
        with mock.patch.object(os, "getcwd", return_value=str(folder)):
            self.refused("워커")

    def test_turning_the_guard_off_turns_merging_off(self):
        self.allow()
        with config.edit() as c:
            c["guard_projects"] = []
        self.refused("꺼져 있습니다")
        self.assertNotEqual(self.cli("guard", "allow-merge", "sample", "--no-deploys")[0], 0)
        with config.edit() as c:
            c["guard_projects"] = ["sample"]
        self.ok("guard", "uninstall", "sample")
        self.assertEqual(config.load()["merge_projects"], {})

    def test_switches(self):
        self.assertNotEqual(self.fails("guard", "allow-merge", "sample"), 0)  # 배포되는 레포인지 골라야 한다
        self.allow("--deploys")
        self.assertEqual(merge.mode("sample"), "ask")
        self.ok("guard", "block-merge", "sample")
        self.assertIsNone(merge.mode("sample"))
        for broken in ("auto", ["sample"], {"sample": True}, {"sample": "모름"}):
            with config.edit() as c:
                c["merge_projects"] = broken
            self.assertIsNone(merge.mode("sample"))

    def fails(self, *args):
        try:
            return self.cli(*args)[0]
        except SystemExit as e:
            return e.code

    def test_next_step(self):
        self.assertIn("사용자가 병합한 뒤", self.ok("status"))
        self.allow()
        self.assertIn("harness task merge sample T1", self.ok("status"))
        self.change({"grade": "red"})
        self.assertIn("사용자가 병합한 뒤", self.ok("status"))

    def test_short_commit_never_reaches_github(self):
        with mock.patch.object(github, "gh") as gh, self.assertRaises(HarnessError):
            github.merge("o/r", 1, "abc1234")
        gh.assert_not_called()


class MergeGuardTest(unittest.TestCase):
    def decide(self, command, **kw):
        return guard.decide("Bash", {"command": command}, guard.Context(**kw))[:2]

    def test_only_one_way_to_merge(self):
        self.assertEqual(self.decide("harness task merge sample T1")[0], "allow")
        self.assertEqual(self.decide("harness task merge sample T1", worker=True), ("deny", "worker-harness"))
        for c in ("gh pr merge 3", "gh api -X PUT repos/o/r/pulls/3/merge"):
            self.assertEqual(self.decide(c, merge_deploys={"sample"}), ("deny", "merge"))

    def test_only_the_user_turns_it_on(self):
        for c in ("harness guard allow-merge sample --no-deploys", "python3 -m harness guard allow-merge sample --deploys", "bash -c 'harness guard allow-merge sample --no-deploys'"):
            self.assertEqual(self.decide(c), ("deny", "allow-merge"))
        self.assertEqual(self.decide("harness guard allow-merge --help")[0], "allow")
        self.assertEqual(self.decide("harness guard block-merge sample")[0], "allow")

    def test_merge_that_deploys_is_asked(self):
        for c in ("harness task merge shop T1", "S=shop; harness task merge $S T1", "harness task merge $S T1", "for s in a shop; do harness task merge $s T1; done"):
            self.assertEqual(self.decide(c, merge_deploys={"shop"}), ("ask", "deploy"), c)
        self.assertEqual(self.decide("harness task merge shop T1", merge_deploys={"shop"}, worker=True)[0], "deny")
        self.assertEqual(self.decide("harness task merge sample T1", merge_deploys={"shop"})[0], "allow")
