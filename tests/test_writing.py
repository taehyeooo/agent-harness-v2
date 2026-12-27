import subprocess
import sys
import unittest

from harness.writing import problems
from tests.helpers import ROOT, TempCase

GOOD = [
    "feat: 상태 저장 추가",
    "feat(cli): 명령 추가\n\n- 첫째\n- 둘째\n- 셋째",
    "fix: 주문 중복 막기 (#12)",
    "docs: `task start(brief)` 설명\n\n[문서](docs/design.md)를 고쳤다.",
    "fix: 함수 `f(값)` 고침",
    "docs: 범위 1-3 정리\n\nCo-Authored-By: A B <a@example.com>",
    "feat: 저장\n\n```\nf(설명) — x — y\n```",
    "feat: 저장\n# 주석 (설명) — — —",
    "fix: a — b",
]
BAD = [
    "feat: 저장 — 잠금 — 커밋",
    "feat: 저장 - 잠금 - 커밋",
    "feat: 저장 – 잠금\n\n본문 — 설명",
    "feat: 가드(실행 전 검사) 추가",
    "feat: 실행 전 검사(guard) 추가",
    "feat: guard (실행 전 검사) 추가",
    "feat: 저장\n\n잠금（전체）을 건다",
]


class WritingTest(unittest.TestCase):
    def test_good(self):
        for m in GOOD:
            with self.subTest(m):
                self.assertEqual(problems(m), [])

    def test_bad(self):
        for m in BAD:
            with self.subTest(m):
                self.assertTrue(problems(m))


class HookTest(TempCase):
    def run_file(self, text):
        f = self.tmp / "msg"
        f.write_text(text, encoding="utf-8")
        return subprocess.run([sys.executable, "-m", "harness.writing", str(f)], cwd=ROOT, capture_output=True).returncode

    def test_exit_codes(self):
        self.assertEqual(self.run_file(GOOD[0]), 0)
        self.assertEqual(self.run_file(BAD[0]), 1)
