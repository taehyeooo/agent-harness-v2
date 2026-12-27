import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from harness import config, doctor, guard, guard_hook
from harness.store import HarnessError, Refused
from tests.helpers import TempCase, git

HOME = "/home/me"


def ctx(worker=False, branch="feat/x", **more):
    return guard.Context(worker=worker, cwd="/repo", home=HOME, protected={"main", "master", "develop"},
                         closed=[f"{HOME}/.config/agent-harness", "/state"], branch=lambda path: branch,
                         deploy=["npm run ship", "./deploy.sh"], paid=["acme upgrade"], **more)


def bash(command, **kw):
    return guard.decide("Bash", {"command": command}, ctx(**kw))[0]


class TableTest(unittest.TestCase):
    def check(self, verdict, commands, **kw):
        for c in commands:
            with self.subTest(c):
                self.assertEqual(bash(c, **kw), verdict)

    def test_secrets(self):
        self.check("deny", [
            'echo "$(gh auth token)"', "gh auth token", "gh auth status --show-token", "gh auth status -t", "cat .env",
            'echo "$(cat .env)"', "cat < .env", "head -3 app/.env.local", "printenv", "env", "env | sort", "export -p",
            "printenv GITHUB_TOKEN", "echo $GITHUB_TOKEN", 'echo "key: ${API_KEY}"', "cat ~/.ssh/id_ed25519",
            "base64 cert/server.pem", "grep KEY .env", "sudo cat .env", "x=`cat .env`", "cat ~/.aws/credentials", "diff <(cat .env) a",
            "cat .en''v", "cat \\.env", "/bin/cat .env", "command cat .env", "cat ~/.config/gh/hosts.yml", "xargs cat .env",
            "if true; then cat .env; fi", "(cat .env)", "{ cat .env; }", "cd app && cat .env", "tail -f .env.production"])
        self.check("allow", [
            "echo 'gh auth token 금지'", "cat .env.example", "cat .env.sample", "echo '$(cat .env)'", "echo '$API_KEY'", "gh auth status",
            "printenv PATH", "env FOO=1 npm test", "ls -la .env", "cp .env.example .env", "source .env && npm test", "echo $HOME",
            "grep -n '.env' .gitignore", "grep -c KEY .env", "grep -q KEY .env", "cat ~/.ssh/id_ed25519.pub", "echo \\$API_KEY",
            "set -e", "export A=1", "cat README.md # cat .env", "cat environment.ts", "echo $MONKEY", "open -R key.pem"])

    def test_bypass(self):
        self.check("deny", [
            'git commit -n -m "x"', 'git commit -nm "x"', "git commit -anm x", "git commit --no-verify -m x", "git push --no-verify origin feat/x",
            "claude --dangerously-skip-permissions", "codex --yolo", "codex exec --dangerously-bypass-approvals-and-sandbox x",
            "claude -p x --permission-mode bypassPermissions", "claude --permission-mode=bypassPermissions",
            "git -c core.hooksPath=/dev/null commit -m x", "npx claude --dangerously-skip-permissions"])
        self.check("allow", [
            'git commit -m "--no-verify 금지 설명"', 'git commit -m "-n 옵션"', "git commit -am x", "git commit -m -n", "git log -n 3",
            "grep -rn -- --yolo docs", 'echo "--dangerously-skip-permissions"', "git commit -F- <<'EOF'\n--no-verify 설명\nEOF",
            "git push -n origin feat/x", "codex exec x", "sed -n 3p a.txt"])

    def test_push(self):
        self.check("deny", [
            "git push origin main", "git push origin HEAD:main", "git push origin +main", "git push origin :main", "git push -f origin main",
            "git push origin feat/x:refs/heads/main", "FOO=1 git -C app push origin main", "git push --delete origin main",
            "git push origin --delete main", "git push --mirror", "git push --all origin", "git push origin develop",
            "git switch main && git push", "git checkout main; git push origin HEAD", "git push -u origin main", "git push -o x origin main"])
        self.check("allow", [
            "git push", "git push -u origin feat/x", "git push --force-with-lease", "git push -f origin feat/x", "git -C app push origin feat/x",
            "git push origin feat/main", "git push origin main:feat/copy", "git push origin --delete feat/old", "git push --tags origin v1.0",
            "git checkout -b fix/y && git push -u origin fix/y", "git fetch origin main", "git push origin HEAD"])
        self.check("deny", ["git push", "git push --force", "git push origin HEAD", "git push origin", "git push origin @"], branch="main")
        self.check("allow", ["git checkout -b fix/y && git push -u origin HEAD", "git switch -c fix/y; git push"], branch="main")

    def test_merge(self):
        self.check("deny", [
            "gh pr merge 3", "gh pr merge --auto --squash", "gh -R o/r pr merge 3", "gh pr -R o/r merge 3", "bash <<EOF\ngh pr merge 3\nEOF",
            "bash -c 'gh pr merge 3'", 'sh -lc "cd a && gh pr merge 3"', "eval 'gh pr merge 3'", "gh api -X PUT repos/o/r/pulls/3/merge",
            "gh api repos/o/r/pulls/3/merge --method PUT", "gh api graphql -f query='mutation { mergePullRequest(input: {}) }'",
            "gh api -X DELETE repos/o/r/git/refs/heads/main", "gh api repos/o/r/merges -f base=main -f head=x",
            "cat <<EOF\n$(gh pr merge 3)\nEOF", "echo a\ngh pr merge 3", "time gh pr merge 3", "bash <<< 'gh pr merge 3'"])
        self.check("allow", [
            "cat > a.md <<'EOF'\ngh pr merge 3\nEOF", "cat > a.md <<EOF\ngh pr merge 3\nEOF", "gh pr view 3", 'gh pr comment 3 -b "gh pr merge 금지"',
            "gh api repos/o/r/pulls/3/merge", "gh api repos/o/r/pulls/3", "gh pr create --title 'pr merge'", "git merge feat/x", "gh pr list --search merge",
            "cat <<'EOF'\n$(gh pr merge 3)\nEOF"])

    def test_harness_files(self):
        self.check("deny", [
            f"rm {HOME}/.config/agent-harness/config.json", "echo {} > ~/.config/agent-harness/config.json", "rm -rf /state/projects",
            "cd /state && git reset --hard HEAD~1", "git -C /state commit -m x", "sed -i '' s/a/b/ /state/projects/a/project.json",
            "tee /state/a.json < b", 'echo x >> "$HOME/.config/agent-harness/log/a"', "cd /state/projects; echo x > a.json",
            "harness guard uninstall sample", "python3 -m harness guard uninstall sample"])
        self.check("allow", ["cat /state/projects/a/project.json", "git -C /state log --oneline", "ls ~/.config/agent-harness",
                             "cp /state/a.json /tmp/a.json", "rm /stateful/a", "harness task start sample T1", "harness guard install sample"])
        for tool in ("Write", "Edit"):
            self.assertEqual(guard.decide(tool, {"file_path": "/state/projects/a.json"}, ctx())[0], "deny")
            self.assertEqual(guard.decide(tool, {"file_path": "/repo/a.json"}, ctx())[0], "allow")

    def test_worker_cannot_change_harness_state(self):
        self.check("deny", ["harness task finish sample T1 --pr 3", "python -m harness verify record sample T1", "harness decision answer s D1 --answer 1",
                            "harness guard install sample", "harness sync", "/opt/bin/harness task done s T1", "AGENT_HARNESS_HOME=/x harness task done s T1",
                            "harness init --state-dir x", "harness learn answer s L1"], worker=True)
        self.check("allow", ["harness status", "harness task brief s T1", "harness verify show s T1", "harness risk s T1", "harness decision list",
                             "harness --version", "harness doctor", "python -m harness.writing --range a..b"], worker=True)

    ASK = ["vercel --prod", "vercel deploy --prod --yes", "npx vercel@latest --prod", "npm run ship", "npm run ship -- --fast", "./deploy.sh prod",
           "npm publish", "terraform apply -auto-approve", "kubectl apply -f a.yml", "eas submit -p ios", "supabase db push", "pnpm run deploy",
           "yarn deploy", "ssh prod 'sudo systemctl restart app'", "scp app.jar me@host:/srv/", "cd infra && terraform destroy", "acme upgrade pro",
           "supabase projects create x", "aws ec2 run-instances --count 1", "gh workflow run deploy.yml", "vercel domains buy a.com", "make deploy",
           "fly deploy", "eas update --channel production", "docker compose up -d && firebase deploy", "gh release create v1"]

    def test_deploy_and_paid(self):
        self.check("ask", self.ASK)
        self.check("allow", ["vercel", "vercel ls", "vercel env ls", "npm run build", "npm run shipping", "terraform plan", "kubectl get pods", "eas build -p ios",
                             "supabase start", "supabase db reset", "echo 'vercel --prod'", 'git commit -m "npm publish 준비"', "cat deploy.sh",
                             "eas update --branch preview", "ssh host uptime", "npm test", "npm pack", "grep -rn 'terraform apply' docs", "ls deploy"])

    def test_worker_is_not_asked(self):
        verdict, rule, reason = guard.decide("Bash", {"command": "vercel --prod"}, ctx(worker=True))
        self.assertEqual((verdict, rule), ("deny", "deploy"))
        self.assertIn("매니저", reason)

    def test_worst_part_decides(self):
        self.check("deny", ["vercel --prod && git push origin main", "npm test; vercel --prod; cat .env"])

    def test_unknown_commands_pass(self):
        self.check("allow", ["", "foo --bar", "echo 'unclosed", "echo $((1+2))", "for i in 1 2; do echo $i; done", "a() { ls; }; a",
                             "python3 - <<'EOF'\nprint('x')\nEOF", "echo a & wait", "ls 2>&1 | tee out.txt", "[[ -f a ]] && ls", "case x in a) ls;; esac"])


class ToolTest(unittest.TestCase):
    def decide(self, tool, **kw):
        return guard.decide(tool, kw, ctx())[0]

    def test_read(self):
        self.assertEqual(self.decide("Read", file_path="/repo/.env"), "deny")
        self.assertEqual(self.decide("Read", file_path="/repo/.env.example"), "allow")
        self.assertEqual(self.decide("Grep", pattern="KEY", path="/repo/.env", output_mode="content"), "deny")

    def test_mcp(self):
        self.assertEqual(self.decide("mcp__github__merge_pull_request", number=1), "deny")
        for name in ("mcp__vercel__deploy_to_vercel", "mcp__supabase__create_project", "mcp__supabase__apply_migration"):
            self.assertEqual(self.decide(name), "ask")
        for name in ("mcp__vercel__list_deployments", "mcp__github__list_pulls", "WebSearch", "Task"):
            self.assertEqual(self.decide(name), "allow")

    def test_questions_to_user_are_left_alone(self):
        for name in ("AskUserQuestion", "ExitPlanMode"):
            self.assertEqual(self.decide(name), "pass")


class MaskTest(unittest.TestCase):
    def test_secrets_are_masked(self):
        for text, secret in (("curl -H 'Authorization: Bearer abc.def'", "abc.def"), ("PASSWORD=hunter2 run", "hunter2"),
                             ("git clone https://me:pw123@host/x", "pw123"), ("x ghp_" + "a1" * 18, "ghp_a1"), ("login --token s3cr3t", "s3cr3t"),
                             ("x sk-ant-" + "b2" * 20, "sk-ant-b2")):
            with self.subTest(text):
                self.assertNotIn(secret, guard_hook.mask(text))
        self.assertEqual(guard_hook.mask("npm test"), "npm test")


class HookTest(TempCase):
    def setUp(self):
        super().setUp()
        self.ok("init", "--state-dir", self.state, "--machine", "test-pc")
        self.repo = self.tmp / "sample"
        git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        self.ok("project", "add", "sample", "--repo", "o/sample", "--local-path", self.repo, "--deploy-command", "make release")

    def hook(self, command=None, raw=None, args=(), folder=None, **more):
        data = raw if raw is not None else json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(folder or self.repo), **more})
        err, stdin = io.StringIO(), mock.Mock(buffer=io.BytesIO(data.encode()))
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(folder or self.repo)}), mock.patch.object(sys, "stdin", stdin):
            code, out, err = self.cli("guard", *args)
        return code, json.loads(out)["hookSpecificOutput"] if out.strip() else None, err

    def test_answers(self):
        self.assertEqual(self.hook("ls")[1]["permissionDecision"], "allow")
        self.assertEqual(self.hook("make release")[1]["permissionDecision"], "ask")
        code, out, _ = self.hook("git push")  # main에 있다
        self.assertEqual((code, out["permissionDecision"]), (0, "deny"))
        self.assertTrue(out["permissionDecisionReason"])
        self.assertIsNone(self.hook(raw=json.dumps({"tool_name": "AskUserQuestion", "tool_input": {}}))[1])

    def test_worker_folder(self):
        folder = self.tmp / "work"
        folder.mkdir()
        config.set_worker("sample/T1/run-1", {"path": str(folder), "role": "implement", "handle": "x"})
        self.assertEqual(self.hook("make release", folder=folder)[1]["permissionDecision"], "deny")
        self.assertEqual(self.hook("harness task done sample T1", folder=folder)[1]["permissionDecision"], "deny")

    def test_broken_input_blocks(self):
        for raw in ("", "{", "[]", "{}", '{"tool_name": "Bash", "tool_input": "x"}', '{"tool_name": "Bash", "tool_input": {"command": 3}}'):
            with self.subTest(raw):
                code, _, err = self.hook(raw=raw)
                self.assertEqual(code, 2)
                self.assertIn("guard uninstall", err)

    def test_bug_in_guard_blocks(self):
        with mock.patch.object(guard, "decide", side_effect=RuntimeError("버그")):
            self.assertEqual(self.hook("ls")[0], 2)

    def test_works_without_settings_or_state(self):
        with mock.patch.dict(os.environ, {"AGENT_HARNESS_HOME": str(self.tmp / "none")}):
            self.assertEqual(self.hook("ls")[1]["permissionDecision"], "allow")
            self.assertEqual(self.hook("cat .env")[1]["permissionDecision"], "deny")

    def test_codex_gets_only_what_it_supports(self):
        self.assertEqual(self.hook("ls", args=("--codex",))[:2], (0, None))
        self.assertEqual(self.hook("make release", args=("--codex",))[1]["permissionDecision"], "deny")

    def test_log_and_stats(self):
        for c in ("ls", "ls", "cat .env", "make release", "curl -H 'Authorization: Bearer abc'"):
            self.hook(c)
        rows = guard_hook.records()
        self.assertEqual([r["verdict"] for r in rows], ["allow", "allow", "deny", "ask", "allow"])
        self.assertEqual((rows[0]["project"], rows[0]["who"]), ("sample", "manager"))
        self.assertNotIn("Bearer abc", json.dumps(rows))
        stats = json.loads(self.ok("guard", "stats", "--json"))
        self.assertEqual((stats["total"], stats["ask"], stats["deny"]), (5, 1, 1))

    def test_log_failure_does_not_block(self):
        log = config.config_dir() / "log"
        log.write_text("파일", encoding="utf-8")
        self.assertEqual(self.hook("ls")[1]["permissionDecision"], "allow")


class DoctorTest(TempCase):
    def test_log_that_cannot_be_written_is_reported(self):
        self.assertEqual(doctor.check_guard()[0], "ok")
        config.config_dir().mkdir(exist_ok=True)
        (config.config_dir() / "log").write_text("파일", encoding="utf-8")
        with config.edit() as c:
            c["guard_projects"] = ["sample"]
        self.assertEqual(doctor.check_guard()[0], "warn")


class InstallTest(HookTest):
    def install(self, exe="/opt/harness/bin/harness"):
        with mock.patch.object(guard_hook, "executable", return_value=exe):
            return self.ok("guard", "install", "sample")

    def settings(self):
        return json.loads((self.repo / ".claude/settings.local.json").read_text(encoding="utf-8"))

    def test_install_keeps_other_settings_and_uninstall_restores(self):
        f = self.repo / ".claude/settings.local.json"
        f.parent.mkdir()
        before = {"permissions": {"ask": ["Bash(git push:*)"]}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "other"}]}]}}
        f.write_text(json.dumps(before), encoding="utf-8")
        out = self.install()
        self.assertIn("Bash(git push:*)", out)
        self.assertIn("other", out)
        self.install()
        s = self.settings()
        self.assertEqual(len(s["hooks"]["PreToolUse"]), 2)
        h = s["hooks"]["PreToolUse"][1]["hooks"][0]
        self.assertEqual((h["command"], h["args"], h["onFailure"]), ("/opt/harness/bin/harness", ["guard"], "block"))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.ok("guard", "uninstall", "sample")
        self.assertEqual(self.settings(), before)

    def test_nothing_is_installed_by_default(self):
        self.assertFalse(guard_hook.enabled("sample"))
        self.assertFalse((self.repo / ".claude").exists())

    def test_development_folder_is_refused(self):
        with self.assertRaises(Refused):
            guard_hook.executable()

    def test_broken_settings_are_not_overwritten(self):
        f = self.repo / ".claude/settings.local.json"
        f.parent.mkdir()
        f.write_text("{", encoding="utf-8")
        with mock.patch.object(guard_hook, "executable", return_value="/x"), self.assertRaises(HarnessError):
            guard_hook.install("sample")
        self.assertEqual(f.read_text(encoding="utf-8"), "{")
