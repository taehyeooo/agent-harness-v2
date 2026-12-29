"""매니저의 병합. 실제 GitHub은 부르지 않는다."""
import contextlib
import os
import sys
import time
import unittest
from unittest import mock

from harness import config, github, guard, guard_hook, merge, projects, tasks
from harness.store import HarnessError, Refused
from tests import test_guard
from tests.helpers import TempCase
from tests.test_verify import VerifyCase

HEAD = "a" * 40


def give(verdict="allow"):
    command = guard_hook.give_ticket("harness task merge sample T1", verdict)
    return command and command.split()[-1]


@contextlib.contextmanager
def terminal():
    with mock.patch.object(sys, "stdin", mock.Mock(isatty=lambda: True)), mock.patch.object(sys, "stdout", mock.Mock(isatty=lambda: True)):
        yield


class TicketTest(TempCase):
    """실행 전 검사가 허가를 주는 때."""
    hook = test_guard.HookTest.hook

    def setUp(self):
        super().setUp()
        self.ok("init", "--state-dir", self.state, "--machine", "test-pc")
        self.repo = self.tmp / "manager"
        self.repo.mkdir()
        with config.edit() as c:
            c["merge_projects"] = {"sample": {"mode": "auto"}, "shop": {"mode": "ask"}}

    def ticket(self, command, slug="sample", **kw):
        out = self.hook(command, **kw)[1] or {}
        words = out.get("updatedInput", {}).get("command", "").replace("2>&1", "").split()
        return guard_hook.take_ticket(slug, "T1", words[-1] if words else None)[0]

    def test_only_the_plain_command_gets_one(self):
        self.assertEqual(self.ticket("harness task merge sample T1"), "allow")
        self.assertEqual(self.ticket("harness task merge shop T1", "shop"), "ask")
        for c in ("harness.exe task merge sample T1", "/opt/bin/harness  task merge sample T1 2>&1", " harness task merge sample T1\n"):
            self.assertEqual(self.ticket(c), "allow", c)
        self.assertEqual(self.ticket("harness task merge shop T1", "shop", args=["--codex"]), "")
        for c in ("harness task merge other T1", "harness task merge sample T2", "echo harness task merge sample T1", "cd /x && harness task merge sample T1",
                  "echo shop T1 | xargs harness task merge", "bash m.sh", "AGENT_HARNESS_HOME=/x harness task merge sample T1", "harness task merge ../sample T1", "/bin/echo a/harness task merge sample T1",
                  "M=merge; harness task $M sample T1", "ls\nharness task merge sample T1"):
            self.assertEqual(self.ticket(c), "", c)

    def test_input_is_kept_and_a_refused_one_is_useless(self):
        out = self.hook("harness task merge shop T1")[1]
        self.assertEqual(out["permissionDecision"], "ask")
        self.assertRegex(out["updatedInput"]["command"], r"^harness task merge shop T1 --ticket [0-9a-f]{32}$")
        self.assertNotIn("updatedInput", self.hook("bash m.sh")[1])  # 거절한 뒤 다른 모양으로 불러도 허가가 없다
        self.assertEqual(guard_hook.take_ticket("shop", "T1", None)[0], "")
        self.assertNotIn("updatedInput", self.hook("ls")[1])

    def test_unwritable_ticket_does_not_break_the_hook(self):
        (config.config_dir() / "merge").write_text("", encoding="utf-8")
        code, out, _ = self.hook("harness task merge sample T1")
        self.assertEqual((code, "updatedInput" in out), (0, False))

    def test_worker_never_gets_one(self):
        folder = self.tmp / "work"
        folder.mkdir()
        config.set_worker("sample/T1/run-1", {"path": str(folder), "role": "implement", "handle": "x"})
        self.assertEqual(self.ticket("harness task merge sample T1", folder=folder), "")

    def test_broken_setting_does_not_block_tools(self):
        for broken in ("auto", 3, ["x"], {"sample": None}, {"sample": {"mode": ["x"]}}):
            with config.edit() as c:
                c["merge_projects"] = broken
            self.assertEqual(self.hook("ls")[1]["permissionDecision"], "allow")
            self.assertEqual(self.hook("harness task merge sample T1")[0], 0)


class MergeTest(VerifyCase):
    def setUp(self):
        super().setUp()
        self.round()
        with tasks.edit(self.store, "sample", "T1", "긴 커밋 번호") as t:
            t["head"] = t["verdict"]["head"] = HEAD
        with config.edit() as c:
            c.update(guard_projects=["sample"], guard_command=sys.executable)

    def allow(self, how="--no-deploys"):
        with terminal():
            merge.allow(self.store, "sample", how == "--deploys")

    def change(self, verdict=None, **fields):
        with tasks.edit(self.store, "sample", "T1", "바꿈") as t:
            t.update(fields)
            if t["verdict"]:
                t["verdict"].update(verdict or {})

    def merge(self, after="MERGED", ticket="allow", **info):
        """(부른 gh 명령들). 거절하면 Refused가 난다."""
        ticket = ticket and give(ticket)
        t = self.task()
        now = {"number": 12, "state": "OPEN", "headRefName": t["branch"], "baseRefName": "main", "headRefOid": HEAD, "mergedAt": None,
               "labels": [], "isDraft": True, **info}
        self.calls = []
        with mock.patch.object(github, "pull_request", side_effect=[now, {**now, "state": after}]), \
                mock.patch.object(github, "gh", side_effect=lambda *a: self.calls.append(a)):
            merge.merge(self.store, "sample", "T1", ticket)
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

    def test_command(self):
        self.allow()
        value = give()
        now = {"number": 12, "state": "OPEN", "headRefName": self.task()["branch"], "baseRefName": "main", "headRefOid": HEAD, "labels": []}
        with mock.patch.object(github, "pull_request", side_effect=[now, {**now, "state": "MERGED"}]), mock.patch.object(github, "gh"):
            self.assertIn("harness task done sample T1", self.ok("task", "merge", "sample", "T1", "--ticket", value))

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

    def test_needs_a_fresh_ticket_every_time(self):
        self.allow()
        self.refused("허가하지 않은", ticket=None)
        self.merge()
        self.refused("허가하지 않은", ticket=None)  # 한 번 쓰면 없어진다
        value = give()
        self.assertEqual(guard_hook.take_ticket("sample", "T1", None)[0], "")
        self.assertEqual(guard_hook.take_ticket("sample", "T1", "0" * 32)[0], "")
        self.assertNotIn(value, guard_hook.ticket_file("sample", "T1").read_text(encoding="utf-8"))
        old = time.time() - 2 * 24 * 3600
        os.utime(guard_hook.ticket_file("sample", "T1"), (old, old))
        self.assertEqual(guard_hook.take_ticket("sample", "T1", value)[0], "")
        self.change(status="verifying")
        value = give()  # 조건에 맞지 않아 거절돼도 허가는 없어진다
        with self.assertRaises(Refused):
            merge.merge(self.store, "sample", "T1", value)
        self.assertEqual(guard_hook.take_ticket("sample", "T1", value)[0], "")

    def test_deploying_repo_needs_an_asked_ticket(self):
        self.allow("--deploys")
        self.refused("허가하지 않은", ticket="allow")
        self.assertEqual(len(self.merge(ticket="ask")), 2)

    def test_registered_as_deploy_command_still_merges(self):
        self.allow()
        self.assertEqual(len(self.merge(ticket="ask")), 2)

    def test_verdict_after_the_call_needs_another_call(self):
        self.allow("--deploys")
        value = give("ask")
        self.change({"at": "2999-01-01T00:00:00+09:00"})
        with mock.patch.object(github, "gh") as gh, self.assertRaisesRegex(Refused, "다시 부르세요"):
            merge.merge(self.store, "sample", "T1", value)
        gh.assert_not_called()

    def test_repo_or_branch_changed_after_turning_on(self):
        self.allow()
        for field, value in (("repo", "owner/shop"), ("base_branch", "release")):
            real = projects.get(self.store, "sample")
            with mock.patch.object(projects, "get", return_value={**real, field: value}):
                self.refused("다시 켜야")
        with mock.patch.object(merge, "target", return_value={"state_dir": "x"}):
            self.refused("다시 켜야")

    def test_task_changed_while_checking(self):
        self.allow()
        real, seen = tasks.get, []

        def get(*a):
            seen.append(a)
            return {**real(*a), **({"status": "blocked"} if len(seen) > 2 else {})}
        with mock.patch.object(tasks, "get", side_effect=get):
            self.refused("상태가 바뀌었습니다")

    def test_failure_after_ready_is_told(self):
        def gh(*a):
            if a[1] == "merge":
                raise HarnessError("거절")
        with mock.patch.object(github, "gh", side_effect=gh):
            with self.assertRaisesRegex(HarnessError, "준비 상태로"):
                github.merge("o/r", 1, HEAD, True)

    def test_only_a_terminal_turns_it_on(self):
        code, _, err = self.cli("guard", "allow-merge", "sample", "--no-deploys")
        self.assertNotEqual(code, 0)
        self.assertIn("터미널", err)
        self.assertIsNone(merge.mode("sample"))

    def test_turning_the_guard_off_turns_merging_off(self):
        self.allow()
        with config.edit() as c:
            c["guard_projects"] = []
        self.refused("꺼져 있습니다")
        with self.assertRaisesRegex(Refused, "guard install"):
            self.allow()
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
        for broken in ("auto", ["sample"], 3, True, None, {"sample": "auto"}, {"sample": {"mode": "모름"}}, {"sample": {"mode": ["auto"]}}):
            with self.subTest(broken):
                with config.edit() as c:
                    c["merge_projects"] = broken
                self.assertIsNone(merge.mode("sample"))
                self.ok("guard", "block-merge", "sample")
                with config.edit() as c:
                    c["merge_projects"] = broken
                self.allow()
                self.assertEqual(merge.mode("sample"), "auto")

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
        for c in ("harness guard allow-merge sample --no-deploys", "python3 -m harness guard allow-merge sample --deploys", "bash -c 'harness guard allow-merge sample --no-deploys'",
                  "python3 -u -m harness guard allow-merge sample --no-deploys", "harness.exe guard allow-merge sample --deploys", "A=allow-merge; harness guard $A sample --deploys",
                  "script -q /dev/null harness guard allow-merge sample --no-deploys", "orca terminal send --terminal t --text 'harness guard allow-merge sample --deploys' --enter",
                  "tmux send-keys -t 1 'harness guard allow-merge sample --deploys' Enter", "python3 -mharness guard allow-merge sample --deploys", "uv run harness guard allow-merge sample --deploys",
                  "python3 -c \"import pty; pty.spawn(['harness', 'guard', 'allow-merge', 'sample', '--no-deploys'])\"", "tmux send-keys -t 1 \"harness guard 'allow-merge' sample --deploys\" Enter"):
            self.assertEqual(self.decide(c), ("deny", "allow-merge"))
        self.assertEqual(self.decide("harness guard allow-merge --help")[0], "allow")
        for c in ("grep -rn allow-merge docs", "git commit -m 'harness guard allow-merge 설명'", "gh pr create --body 'harness guard allow-merge로 켠다'", "echo allow-merge",
                  "orca orchestration send --to w1 --body 'harness guard allow-merge 설명을 고쳐 줘'", "bash -lc \"grep -rn 'guard allow-merge' docs\"", "for c in allow-merge block-merge; do grep -rn $c docs; done",
                  "perl -ne 'print if /guard allow-merge/' a.md", "find . -name 'allow-merge*'", "python3 -m harness guard allow-merge -h"):
            self.assertEqual(self.decide(c)[0], "allow", c)
        self.assertEqual(self.decide("harness guard block-merge sample")[0], "allow")

    def test_merge_that_deploys_is_asked(self):
        for c in ("harness task merge shop T1", "S=shop; harness task merge $S T1", "harness task merge $S T1", "for s in a shop; do harness task merge $s T1; done"):
            self.assertEqual(self.decide(c, merge_deploys={"shop"}), ("ask", "deploy"), c)
        self.assertEqual(self.decide("harness task merge shop T1", merge_deploys={"shop"}, worker=True)[0], "deny")
        self.assertEqual(self.decide("harness task merge sample T1", merge_deploys={"shop"})[0], "allow")
