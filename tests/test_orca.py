import json
import unittest
from unittest import mock

from harness.runners.orca import OrcaRunner
from harness.store import HarnessError
from tests.helpers import TempCase, git


class OrcaTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.reply = {}
        self.runner = OrcaRunner(call=self.call, wait=0)

    def call(self, *args):
        self.calls.append(args)
        r = self.reply
        if isinstance(r, Exception):
            raise r
        return r

    def show(self, **result):
        self.reply = {"dispatchId": "ctx_1", **result}
        return self.runner.status("ctx_1")

    def test_status(self):
        self.assertEqual(self.show(state="succeeded", liveness="live"), "finished")
        self.assertEqual(self.show(state="failed"), "failed")
        self.assertEqual(self.show(state="stopped"), "failed")
        self.assertEqual(self.show(state="ready", liveness="live"), "working")
        self.assertEqual(self.show(state="ready", liveness="unverifiable"), "unknown")
        self.assertEqual(self.show(state="새로운값"), "unknown")
        self.reply = HarnessError("연결 안 됨")
        self.assertEqual(self.runner.status("ctx_1"), "unknown")

    def test_start_uses_existing_folder(self):
        self.reply = {"dispatchId": "ctx_9", "state": "ready"}
        self.assertEqual(self.runner.start("/w", "/w/.harness/brief.md", "제목", "claude"), "ctx_9")
        args = self.calls[0]
        self.assertEqual(args[args.index("--worktree") + 1], "path:/w")
        self.assertNotIn("--dangerously-skip-permissions", args)

    def test_start_without_id_is_an_error(self):
        self.reply = {"failedStage": "agent_readiness"}
        with self.assertRaises(HarnessError):
            self.runner.start("/w", "b", "t", "claude")

    def test_start_error_keeps_nothing_hidden(self):
        self.reply = {"failedStage": "agent_readiness", "dispatchId": "ctx_3"}
        with self.assertRaises(HarnessError):
            self.runner.start("/w", "b", "t", "claude")
        self.assertIn(("orchestration", "worker-stop", "--dispatch", "ctx_3"), self.calls)

    def test_stop_needs_proof(self):
        cases = [("stopped", "exited", True), ("stopped", "live", False), ("succeeded", "live", False),
                 ("succeeded", "exited", True), ("ready", "exited", False), ("abandoned", "unverifiable", False)]
        for state, liveness, expected in cases:
            self.reply = {"state": state, "liveness": liveness}
            with self.subTest((state, liveness)):
                self.assertIs(self.runner.stop("ctx_1"), expected)

    def test_stop_releases_settled_session(self):
        self.reply = {"state": "succeeded", "liveness": "exited", "alreadySettled": True}
        self.assertTrue(self.runner.stop("ctx_1"))
        self.assertIn("worker-release", [c[1] for c in self.calls])

    def test_find_reads_every_page(self):
        pages = [{"workers": [{"dispatchId": "a", "workspace": "r::/other", "liveness": "live"}], "nextCursor": "n"},
                 {"workers": [{"dispatchId": "b", "workspace": "r::/w", "state": "stopped", "liveness": "exited"},
                              {"dispatchId": "c", "workspace": "r::/w", "state": "ready", "liveness": "live"}]}]
        runner = OrcaRunner(wait=0, call=lambda *a: pages[1 if "--cursor" in a else 0])
        self.assertEqual(runner.find("/w"), "c")
        self.assertIsNone(runner.find("/x"))

    def test_cleanup_never_forces(self):
        self.runner.remove("/repo", "/w")
        self.assertNotIn("--force", self.calls[-1])
        self.assertNotIn("--delete-branch", self.calls[-1])

    def test_bad_output(self):
        from harness.runners import orca
        for out, code in (("not json", 0), (json.dumps({"ok": False, "error": {"message": "x"}}), 1), ("[]", 0),
                          ('{"ok": true, "result": null}', 0)):
            with mock.patch.object(orca.shutil, "which", return_value="orca"), \
                 mock.patch.object(orca.subprocess, "run", return_value=mock.Mock(stdout=out, stderr="", returncode=code)):
                with self.subTest(out), self.assertRaises(HarnessError):
                    orca.orca("worktree", "list")


class OrcaPrepareTest(TempCase):
    def test_existing_branch_is_used(self):
        repo, folder = self.tmp / "repo", self.tmp / "folder"
        git(self.tmp, "init", "-q", "-b", "main", str(repo))
        git(repo, "commit", "-q", "--allow-empty", "-m", "first")
        git(repo, "branch", "work/a")

        def call(*args):
            git(repo, "worktree", "add", "-q", "-b", "work/a-2", str(folder), "main")
            return {"worktree": {"path": str(folder)}}
        self.assertEqual(OrcaRunner(call=call, wait=0).prepare(str(repo), "a", "work/a", "main"), str(folder))
        self.assertEqual(git(folder, "branch", "--show-current"), "work/a")
        self.assertEqual(git(repo, "branch", "--list", "work/a-2"), "")
