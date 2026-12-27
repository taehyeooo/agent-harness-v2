import json
import unittest
from unittest import mock

from harness.runners.orca import OrcaRunner
from harness.store import HarnessError


class OrcaTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.reply = {}
        self.runner = OrcaRunner(call=self.call)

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

    def test_stop_needs_proof(self):
        for state, expected in (("stopped", True), ("stop_unknown", False), ("succeeded", True)):
            self.reply = {"state": state}
            with self.subTest(state):
                self.assertIs(self.runner.stop("ctx_1"), expected)

    def test_cleanup_never_forces(self):
        self.runner.remove("/repo", "/w")
        self.assertNotIn("--force", self.calls[-1])

    def test_bad_output(self):
        from harness.runners import orca
        for out, code in (("not json", 0), (json.dumps({"ok": False, "error": {"message": "x"}}), 1), ("[]", 0)):
            with mock.patch.object(orca.shutil, "which", return_value="orca"), \
                 mock.patch.object(orca.subprocess, "run", return_value=mock.Mock(stdout=out, stderr="", returncode=code)):
                with self.subTest(out), self.assertRaises(HarnessError):
                    orca.orca("worktree", "list")
