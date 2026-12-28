import subprocess
import sys
import unittest

from harness.writing import clean_commit, problems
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
    "feat: 저장\n\n# ------ >8 ------\n+설명(풀이) — x — y",
    "fix: a — b",
    "feat(훅): 추가",
    "docs: 표\n\n| a | b |\n|---|---|\n| - | - |\n| — | — |",
    "docs: 1–3장, 5–7장 정리",
    "docs: RFC 1-3 (draft) 정리",
]
BAD = [
    "feat: 저장 — 잠금 — 커밋",
    "feat: 저장 - 잠금 - 커밋",
    "feat: 저장 – 잠금\n\n본문 — 설명",
    "feat: 가드(실행 전 검사) 추가",
    "feat: 실행 전 검사(guard) 추가",
    "feat: guard (실행 전 검사) 추가",
    "feat: 저장\n\n잠금（전체）을 건다",
    "feat: 저장--잠금--커밋",
    "docs: 1-3장(처음 부분) 정리",
]


class WritingTest(unittest.TestCase):
    def test_good(self):
        for m in GOOD:
            with self.subTest(m):
                self.assertEqual(problems(clean_commit(m)), [])

    def test_bad(self):
        for m in BAD:
            with self.subTest(m):
                self.assertTrue(problems(clean_commit(m)))

    def test_pr_headings_are_checked(self):
        self.assertTrue(problems("## 요약(실행 전 검사)"))


class HookTest(TempCase):
    def run_file(self, text):
        f = self.tmp / "msg"
        f.write_text(text, encoding="utf-8")
        return subprocess.run([sys.executable, "-m", "harness.writing", str(f)], cwd=ROOT, capture_output=True).returncode

    def test_exit_codes(self):
        self.assertEqual(self.run_file(GOOD[0]), 0)
        self.assertEqual(self.run_file(BAD[0]), 1)
