import contextlib
import io
import json
import unittest
from unittest import mock

from harness import decisions, github, risk, verify
from harness.store import HarnessError
from tests.test_verify import FINDING, VerifyCase


def f(name, add=1, delete=0, **more):
    return {"filename": name, "additions": add, "deletions": delete, "status": "modified", **more}


class ScoreTest(unittest.TestCase):
    def kind(self, name, sensitive=()):
        return risk.score([f(name)], sensitive)["reasons"][0][1].split(":")[0]

    def test_kinds(self):
        table = {
            "판정 장치": [".github/workflows/ci.yml", ".github/CODEOWNERS", ".githooks/commit-msg", "harness/templates/common.md", "harness/github.py", "harness/tasks.py", "harness/risk.json", "harness/decisions.py", "harness/brief.py", "harness/projects.py", "harness/runners/orca.py"],
            "에이전트 규칙": ["CLAUDE.md", "app/AGENTS.md", ".claude/settings.json", "docs/CLAUDE.md", "AGENTS.override.md", ".agents/a.md", "skills/x/SKILL.md", ".cursorrules",
                         ".github/copilot-instructions.md", ".github/instructions/a.md", ".windsurfrules", ".github/prompts/a.prompt.md", ".github/agents/a.agent.md",
                         ".github/chatmodes/a.chatmode.md", ".windsurf/rules/a.md", ".clinerules", ".clinerules/a.md", ".roo/rules/a.md", ".kiro/steering/a.md", ".gemini/styleguide.md",
                         ".opencode/agent/a.md", ".junie/guidelines.md", "AGENT.md", "QWEN.md", ".claude-plugin/plugin.json", "hooks/hooks.json", "agents/a.md", "commands/a.md",
                         "plugins/x/agents/a.md", "plugins/x/commands/b.md", "skills/x/references/a.md", "plugins/x/skills/y/a.md"],
            "민감한 코드": ["src/auth/login.ts", "src/payment/pay.ts", "db/migrations/001.sql", "supabase/migrations/1.sql",
                       "deploy/run.sh", "src/main/java/PaymentService.java", "src/PaymentAttest.java", ".env.test.local", "tests/.env", ".env.example", "a.p12", "a.keystore", "id_rsa", "id_ed25519",
                       "id_ecdsa.pub", "tests/fixtures/server.key", "tests/fixtures/a.pem", "tests/release.jks", "AuthKey.p8", "cert.pfx", ".npmrc", ".netrc", "credentials.txt",
                       "secrets.txt", "tests/credentials.json", "tests/service-account.json"],
            "설정과 의존성": ["package.json", "Dockerfile", "app/build.gradle", "requirements.txt", "requirements/prod.txt", "constraints.txt", "CMakeLists.txt", "tsconfig.json", "dev-requirements.txt", "requirements.in",
                       "api/requirements/dev.in", "runtime.txt", "Pipfile", "Pipfile.lock", "setup.py", "pubspec.yaml", "composer.json", "gradle/libs.versions.toml", "Package.swift",
                       "Package.resolved", "bun.lockb"],
            "일반 코드": ["src/order.ts", "a.py", "docs/build.js", "src/Latest.kt", "src/main/java/Contest.java", "src/author.ts", "src/latest.py", "src/agents/run.ts", "templates/.github/workflows/ci.yml"],
            "문서와 테스트": ["README.md", "docs/a.md", "tests/auth/test_login.py", "src/pay.test.ts", "src/test/java/PayTest.java", "img/a.png", "docs/requirements/login.md", "docs/requirements/screens.png",
                        "src/pay.test.mjs", "src/__snapshots__/pay.test.ts.snap", "docs/agents/a.md"],
        }
        for kind, names in table.items():
            for name in names:
                with self.subTest(name):
                    self.assertEqual(self.kind(name), kind)

    def test_grades(self):
        for name, grade in (("README.md", "green"), ("a.py", "orange"), ("src/auth/a.py", "orange"), ("CLAUDE.md", "red")):
            with self.subTest(name):
                self.assertEqual(risk.score([f(name)])["grade"], grade)

    def test_worst_file_decides(self):
        r = risk.score([f("README.md"), f("a.py"), f("CLAUDE.md")])
        self.assertEqual((r["score"], r["grade"]), (70, "red"))

    def test_extras(self):
        self.assertEqual(risk.score([f("a.py", 300)])["score"], 25)
        self.assertEqual(risk.score([f("a.py", 301)])["score"], 35)
        self.assertEqual(risk.score([f(f"{i}.py") for i in range(16)])["score"], 35)
        self.assertEqual(risk.score([f("tests/test_a.py", 0, 11)])["score"], 20)
        self.assertEqual(risk.score([f("src/auth/a.py", 301)])["grade"], "red")

    def test_lock_file_lines_do_not_count(self):
        self.assertEqual(risk.score([f("package-lock.json", 9000), f("package.json")])["score"], 45)

    def test_capped_at_100(self):
        self.assertEqual(risk.score([f(".github/workflows/a.yml", 999)])["score"], 100)

    def test_renamed_file_uses_worse_name(self):
        self.assertEqual(risk.score([f("old.txt", previous_filename="CLAUDE.md", status="renamed")])["grade"], "red")

    def test_test_renamed_away_is_seen(self):
        r = risk.score([f("docs/old.txt", 0, previous_filename="tests/test_login.py", status="renamed")])
        self.assertEqual(r["score"], 20)
        self.assertIn("test_login.py", r["reasons"][-1][1])

    def test_test_renamed_inside_test_folder(self):
        for old, new, lost in (("tests/test_login.py", "tests/login_old.py", True), ("tests/test_login.py", "tests/test_login.py.bak", True),
                               ("src/pay.test.ts", "src/pay.test.ts.md", True), ("tests/test_login.py", "tests/test_sign_in.py", False),
                               ("tests/helpers.py", "tests/tools.py", False), ("src/pay.test.ts", "src/__tests__/pay.ts", False)):
            with self.subTest(new):
                text = str(risk.score([f(new, 0, previous_filename=old, status="renamed")])["reasons"])
                self.assertEqual("테스트가 아닌 이름" in text, lost)

    def test_project_paths_only_add(self):
        self.assertEqual(self.kind("src/order/a.ts", ["src/order/"]), "민감한 코드")
        self.assertEqual(self.kind("src/order/a.test.ts", ["src/order/"]), "민감한 코드")
        self.assertEqual(self.kind("CLAUDE.md", ["CLAUDE.md"]), "에이전트 규칙")

    def test_empty_change(self):
        with self.assertRaises(HarnessError):
            risk.score([])

    def test_outside(self):
        files = [f("src/order/a.ts"), f("src/other.ts"), f("x.ts", previous_filename="y.ts")]
        self.assertEqual(risk.outside(files, ["src/order/"]), ["src/other.ts", "x.ts", "y.ts"])
        self.assertEqual(risk.outside(files, ["."]), [])

    def test_label(self):
        self.assertEqual(risk.label_grade([{"name": "bug"}]), None)
        self.assertEqual(risk.label_grade([{"name": "risk:low"}, {"name": "risk:high"}]), "red")
        self.assertEqual(risk.label_grade([{"name": "risk:unknown"}]), "red")


class FilesTest(unittest.TestCase):
    def test_reads_all_pages(self):
        pages = {1: [f(f"{i}") for i in range(100)], 2: [f("last")]}
        with mock.patch.object(github, "gh", side_effect=lambda *a: json.dumps(pages[int(a[-1].rsplit("=", 1)[1])])):
            self.assertEqual(len(github.pull_files("o/r", 3)), 101)

    def test_too_many_files_is_an_error(self):
        with mock.patch.object(github, "gh", return_value=json.dumps([f("a")] * 100)), self.assertRaises(HarnessError):
            github.pull_files("o/r", 3)


class VerdictTest(VerifyCase):
    def judge(self, files, labels=(), **review):
        self.files = files
        self.verify()
        self.review(**review)
        self.record(info={"labels": [{"name": n} for n in labels]})
        return self.task()

    def test_risk_joins_verdict(self):
        t = self.judge([f("CLAUDE.md")])
        v = t["verdict"]
        self.assertEqual((t["status"], v["grade"], v["cause"], v["risk"]["score"], v["review"]["grade"]),
                         ("passed", "red", "risk", 70, "green"))
        self.assertEqual(t["fix_rounds"], 0)

    def test_review_failure_is_the_cause(self):
        t = self.judge([f("CLAUDE.md")], findings=[FINDING])
        self.assertEqual((t["status"], t["verdict"]["cause"]), ("running", "review"))

    def test_outside_paths_are_orange(self):
        v = self.judge([f("docs/a.md")])["verdict"]
        self.assertEqual((v["grade"], v["cause"], v["outside"]), ("orange", "outside", ["docs/a.md"]))

    def test_actions_grade_wins_when_higher(self):
        v = self.judge([f("src/order/a.md")], labels=["risk:high"])["verdict"]
        self.assertEqual((v["grade"], v["cause"], v["actions_grade"]), ("red", "actions", "red"))

    def test_lower_actions_grade_is_ignored(self):
        self.assertEqual(self.judge([f("src/order/a.ts")], labels=["risk:low"])["verdict"]["grade"], "orange")

    def test_no_way_to_give_a_score(self):
        with self.assertRaises(HarnessError):
            self.add(score=5)
        self.verify()
        self.review(score=1, grade="green", risk={"score": 0})
        self.files = [f("CLAUDE.md")]
        self.record()
        self.assertEqual(self.task()["verdict"]["grade"], "red")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cli("risk", "sample", "T1", "--score", "5")

    def test_red_is_visible_where_user_decides(self):
        self.judge([f("CLAUDE.md")])
        self.assertIn("🔴 에이전트 규칙", self.ok("status"))

    def test_skip_question_shows_grade(self):
        t = self.judge([f("CLAUDE.md")], results={"S2": "skip"})
        d = decisions.get(self.store, "sample", t["blocked_by"]["decision"])
        self.assertIn("🔴", d["impact"])
        self.assertEqual(d["options"][1]["risk"], "red")

    def test_wrong_sensitive_path_is_refused(self):
        for bad in ("/src/order/", "src/*/pay", "src\\pay"):
            with self.subTest(bad):
                self.assertEqual(self.cli("project", "set", "sample", "--sensitive-path", bad)[0], 2)

    def test_report_has_no_risk(self):
        self.assertIsNone(risk.judge(None, {"kind": "report"}, None, None))

    def test_risk_command_shows_reasons_and_stale_verdict(self):
        self.judge([f("CLAUDE.md")])
        with self.info(), mock.patch.object(github, "pull_files", return_value=[f("CLAUDE.md")]):
            out = self.ok("risk", "sample", "T1")
        for part in ("70", "에이전트 규칙", "🔴"):
            self.assertIn(part, out)
        self.assertNotIn("무효", out)
        with self.info(headRefOid="1" * 40), mock.patch.object(github, "pull_files", return_value=[f("CLAUDE.md")]):
            self.assertIn("harness task done", self.ok("risk", "sample", "T1"))
            self.assertTrue(json.loads(self.ok("risk", "sample", "T1", "--json"))["verdict_stale"])
            self.assertIn("무효", self.ok("verify", "show", "sample", "T1"))

    def test_stale_notice_names_a_command_that_works(self):
        self.judge([f("CLAUDE.md")], findings=[FINDING])
        with self.info(headRefOid="1" * 40):
            out = self.ok("verify", "show", "sample", "T1")
        self.assertIn("harness status", out)
        self.assertNotIn("harness verify start", out)

    def test_show_works_without_network(self):
        self.judge([f("CLAUDE.md")])
        with mock.patch.object(github, "pull_request", side_effect=HarnessError("연결 안 됨")):
            self.assertIn("확인하지 못했습니다", self.ok("verify", "show", "sample", "T1"))
