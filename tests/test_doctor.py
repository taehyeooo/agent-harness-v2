import unittest
from unittest import mock

from harness import doctor
from harness.doctor import check_claude, check_remote, version_of
from tests.helpers import TempCase


def runner(code, out):
    return lambda *a: (code, out)


class DoctorTest(unittest.TestCase):
    def test_version(self):
        self.assertEqual(version_of("2.1.358 (Claude Code)"), (2, 1, 358))
        self.assertIsNone(version_of("unknown"))

    def test_old_claude_fails(self):
        self.assertEqual(check_claude(runner(0, "2.1.294 (Claude Code)"))[0], "fail")
        self.assertEqual(check_claude(runner(0, "2.1.295 (Claude Code)"))[0], "ok")
        self.assertEqual(check_claude(runner(None, ""))[0], "warn")

    def test_public_state_repo_fails(self):
        url = "https://github.com/owner/state.git"
        self.assertEqual(check_remote(url, runner(0, "PUBLIC"))[0], "fail")
        self.assertEqual(check_remote(url, runner(0, "PRIVATE"))[0], "ok")
        self.assertEqual(check_remote(url, runner(1, ""))[0], "warn")
        self.assertEqual(check_remote("", runner(0, ""))[0], "warn")


class DoctorCliTest(TempCase):
    def test_before_init_fails_with_hint(self):
        with mock.patch.object(doctor, "run", return_value=(0, "2.1.295")):  # 진짜 도구를 부르지 않는다
            code, out, _ = self.cli("doctor")
        self.assertEqual(code, 1)
        self.assertIn("harness init", out)
