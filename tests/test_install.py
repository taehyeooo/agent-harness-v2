"""설치한 직후의 확인. 실제로 설치하지 않는다."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from harness import config, guard_hook
from harness.store import HarnessError
from tests.test_tasks import TaskCase
from tools import install

OK = mock.Mock(returncode=0, stdout="0.1.0\n")
BLOCKED = OSError(22, "An Application Control policy has blocked this file")


class ReadyTest(unittest.TestCase):
    def ready(self, *answers, **more):
        with mock.patch.object(guard_hook.subprocess, "run", side_effect=answers) as run:
            result = guard_hook.ready("harness", wait=0, **more)
        self.assertEqual(run.call_count, len(answers))
        return result

    def test_calls_again_until_it_runs(self):
        self.assertEqual(self.ready(OK), 1)
        self.assertEqual(self.ready(BLOCKED, mock.Mock(returncode=2, stdout=""), subprocess.TimeoutExpired("harness", 20), mock.Mock(returncode=0, stdout=""), OK), 5)

    def test_gives_up_with_the_reason(self):
        with self.assertRaisesRegex(HarnessError, "Application Control"):
            self.ready(BLOCKED, seconds=-1)

    def test_real_program(self):
        self.assertEqual(guard_hook.ready(sys.executable), 1)


class LaunchTest(TaskCase):
    def setUp(self):
        super().setUp()
        self.add()
        with config.edit() as c:
            c.update(guard_projects=["sample"], guard_command=sys.executable)

    def test_worker_waits_for_the_guard(self):
        with mock.patch.object(guard_hook, "ready", side_effect=HarnessError("막힘")), mock.patch.object(self.runner, "start") as start:
            with self.assertRaisesRegex(HarnessError, "막힘"):
                self.start()
        start.assert_not_called()
        self.assertEqual(self.task()["status"], "todo")
        self.start()
        self.assertEqual(self.task()["status"], "running")

    def test_project_without_the_guard_does_not_wait(self):
        with config.edit() as c:
            c["guard_projects"] = []
        with mock.patch.object(guard_hook, "ready") as ready:
            self.start()
        ready.assert_not_called()


class ScriptTest(unittest.TestCase):
    def test_checks_the_command_and_the_file_the_hook_calls(self):
        def run(args, **kw):
            return mock.Mock(stdout={"PIPX_BIN_DIR": "/b\n", "PIPX_LOCAL_VENVS": "/v\n"}[args[-1]])
        shown, hook = install.executables(run)
        self.assertEqual(shown.parent, Path("/b"))
        self.assertEqual(hook.parent.parent, Path("/v/agent-harness"))
        self.assertEqual({shown.stem, hook.stem}, {"harness"})

    def test_failure_is_not_hidden(self):
        with mock.patch.object(install, "executables", return_value=["a", "b"]), mock.patch.object(install.sys, "stdout"), mock.patch.object(install.sys, "stderr"):
            for code, answers, expected in ((1, [], 1), (0, [1, HarnessError("막힘")], 1), (0, [1, 3], 0)):
                with mock.patch.object(install.subprocess, "run", return_value=mock.Mock(returncode=code)), mock.patch.object(install, "ready", side_effect=answers) as ready:
                    self.assertEqual(install.main(), expected)
                    self.assertEqual(ready.call_count, len(answers))
