"""설치한 직후의 확인. 실제로 설치하지 않는다."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from harness import config, doctor, guard_hook, tasks
from harness.store import HarnessError
from tests.test_tasks import TaskCase
from tests.test_verify import FINDING, VerifyCase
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
        self.assertEqual(self.ready(BLOCKED, mock.Mock(returncode=2, stdout="", stderr="invalid choice"), subprocess.TimeoutExpired("harness", 20), mock.Mock(returncode=0, stdout="", stderr=""), OK), 5)

    def test_gives_up_with_the_reason(self):
        with self.assertRaisesRegex(HarnessError, "Application Control"):
            self.ready(BLOCKED, seconds=-1)

    def test_keeps_the_error_output(self):
        with self.assertRaisesRegex(HarnessError, "invalid choice"):
            self.ready(mock.Mock(returncode=2, stdout="", stderr="invalid choice"), seconds=-1)

    def test_missing_file_does_not_wait(self):
        with self.assertRaisesRegex(HarnessError, "없습니다"):
            self.ready(FileNotFoundError(2, "no such file"))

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

    def test_replace_does_not_stop_the_old_worker(self):
        self.start()
        with mock.patch.object(guard_hook, "ready", side_effect=HarnessError("막힘")), self.assertRaisesRegex(HarnessError, "막힘"):
            self.start(replace=True)
        self.assertEqual(self.runner.status(self.worker()["handle"]), "working")
        self.assertEqual(len(self.task()["runs"]), 1)

    def test_doctor_reports_a_blocked_guard(self):
        self.assertEqual(doctor.check_guard()[0], "fail")  # 훅이 아직 없다
        with mock.patch.object(guard_hook, "missing", return_value=[]):
            self.assertEqual(doctor.check_guard()[0], "ok")
            with mock.patch.object(guard_hook.subprocess, "run", side_effect=BLOCKED):
                result, text = doctor.check_guard()
        self.assertEqual(result, "fail")
        self.assertIn("몇 초 뒤", text)

    def test_project_without_the_guard_does_not_wait(self):
        with config.edit() as c:
            c["guard_projects"] = []
        with mock.patch.object(guard_hook, "ready") as ready:
            self.start()
        ready.assert_not_called()


class VerifyLaunchTest(VerifyCase):
    def setUp(self):
        super().setUp()
        with config.edit() as c:
            c.update(guard_projects=["sample"], guard_command=sys.executable)

    def blocked(self):
        return mock.patch.object(guard_hook, "ready", side_effect=HarnessError("막힘"))

    def test_verifier_waits_for_the_guard(self):
        with self.blocked(), self.assertRaisesRegex(HarnessError, "막힘"):
            self.verify()
        self.assertEqual(self.task()["status"], "verifying")
        self.verify()
        with self.blocked(), self.assertRaisesRegex(HarnessError, "막힘"):
            self.verify(replace=True)
        self.assertEqual(self.runner.status(self.worker(role="verify")["handle"]), "working")

    def test_finished_worker_gets_no_more_work_until_the_guard_runs(self):
        self.round(findings=[FINDING])
        with self.blocked(), mock.patch.object(self.runner, "send") as send, self.assertRaisesRegex(HarnessError, "막힘"):
            tasks.deliver(self.store, "sample", "T1", self.runner)
        send.assert_not_called()
        self.assertIsNotNone(self.task()["request"])
        tasks.deliver(self.store, "sample", "T1", self.runner)
        self.assertIsNone(self.task()["request"])


class ScriptTest(unittest.TestCase):
    def test_checks_the_command_and_the_file_the_hook_calls(self):
        def run(args, **kw):
            return mock.Mock(stdout={"PIPX_BIN_DIR": "/b\n", "PIPX_LOCAL_VENVS": "/v\n"}[args[-1]])
        shown, hook = install.executables(run)
        self.assertEqual(shown.parent, Path("/b"))
        self.assertEqual(hook.parent.parent, Path("/v/agent-harness"))
        self.assertEqual({shown.stem, hook.stem}, {"harness"})

    def main(self, trouble, answers):
        with mock.patch.object(install, "install", return_value=trouble), mock.patch.object(install, "executables", return_value=["a", "b"]), \
                mock.patch.object(install.sys, "stdout"), mock.patch.object(install.sys, "stderr"), \
                mock.patch.object(install, "ready", side_effect=answers) as ready:
            code = install.main()
        self.assertEqual(ready.call_count, len(answers))
        return code

    def test_failure_is_not_hidden(self):
        self.assertEqual(self.main("설치 실패", []), 1)
        self.assertEqual(self.main(None, [1, HarnessError("막힘")]), 1)
        self.assertEqual(self.main(None, [UnicodeDecodeError("utf-8", b"x", 0, 1, "깨짐")]), 1)
        self.assertEqual(self.main(None, [1, 3]), 0)

    def test_tells_missing_pipx_from_a_failed_install(self):
        ok, bad = mock.Mock(returncode=0), mock.Mock(returncode=1)
        for answers, expected in (([OSError("막힘")], "pipx를 실행하지"), ([ok, bad], "다른 세션"), ([ok, ok], None)):
            with mock.patch.object(install.subprocess, "run", side_effect=answers):
                trouble = install.install()
            self.assertIn(expected, trouble) if expected else self.assertIsNone(trouble)
