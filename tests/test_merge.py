"""매니저의 병합. 실제 GitHub은 부르지 않는다."""
import contextlib
import json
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

    def wait(self):
        self.calls.append(("-", "wait"))

    def merge(self, after="MERGED", ticket="allow", ci=None, ran=True, ready=None, left="", fail="", tip=HEAD, **info):
        """(부른 gh 명령들). 거절하면 Refused가 난다."""
        ticket = ticket and give(ticket)
        t = self.task()
        now = {"number": 12, "state": "OPEN", "headRefName": t["branch"], "baseRefName": "main", "headRefOid": HEAD, "mergedAt": None,
               "title": "feat: 새 기능", "labels": [], "isDraft": True, **info}
        self.calls = []

        def gh(*a):
            self.calls.append(a)
            if a[1] == fail:
                raise HarnessError("거절")
        looks = [now, {**now, **(ready or {})}] if now["isDraft"] else [now]
        with mock.patch.object(github, "pull_request", side_effect=[*looks, {**now, "state": after, "headRefOid": tip}]), mock.patch.object(merge, "settle", side_effect=self.wait), \
                mock.patch.object(github, "ci", side_effect=[(c, ran) for c in ci] if ci else None, return_value=([("test", "SUCCESS")], ran)), \
                mock.patch.object(github, "gh", side_effect=gh), \
                mock.patch.object(github, "delete_branch", side_effect=[left or ""] if not isinstance(left, Exception) else left) as self.deleted:
            self.note = merge.merge(self.store, "sample", "T1", ticket)[1]
        self.steps = [c[1] for c in self.calls]
        return [c for c in self.calls if c[1] != "wait"]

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
                self.assertEqual(done, ("pr", "merge", "12", "-R", "owner/sample", "--merge", "--match-head-commit", HEAD,
                                        "--body", f"feat: 새 기능\n\n하네스 매니저 병합, 판정 {merge.label(self.task()['verdict'])}"))
        self.assertEqual(len(self.merge(isDraft=False)), 1)

    def test_command(self):
        self.allow()
        value = give()
        now = {"number": 12, "state": "OPEN", "headRefName": self.task()["branch"], "baseRefName": "main", "headRefOid": HEAD, "title": "제목", "labels": []}
        with mock.patch.object(github, "pull_request", side_effect=[now, {**now, "state": "MERGED"}]), mock.patch.object(github, "gh"), \
                mock.patch.object(github, "ci", return_value=([("test", "SUCCESS")], True)), \
                mock.patch.object(github, "delete_branch", return_value=""):
            out = self.ok("task", "merge", "sample", "T1", "--ticket", value)
        self.assertIn("harness task done sample T1", out)
        self.assertIn("GitHub에서 지웠습니다", out)

    def test_other_commit_is_refused(self):
        self.allow()
        self.refused("커밋이 바뀌었습니다", headRefOid="b" * 40)

    def test_bad_verdicts_are_refused(self):
        self.allow()
        self.change({"grade": "모름"})
        self.refused("모름")
        self.change({"grade": "green", "accepted_skips": ["S1"]})
        self.refused("S1")
        self.change({"accepted_skips": []}, status="verifying")
        self.refused("통과한 작업이 아닙니다")

    def test_red_needs_the_red_window(self):
        for how in ("--no-deploys", "--deploys"):
            self.allow(how)
            self.change({"grade": "red"})
            for ticket in (None, "allow", "ask"):
                self.refused("허가하지 않은", ticket=ticket)
            self.refused("커밋이 바뀌었습니다", ticket="red", headRefOid="b" * 40)
            self.assertIn("판정 🔴", self.merge(ticket="red")[1][-1])
            self.change({"grade": "orange"})
            self.assertEqual(len(self.merge(ticket="red")), 2)

    def asked(self, folder=None, args=(), command="harness task merge sample T1"):
        folder = folder or self.tmp
        return test_guard.HookTest.hook(self, command, folder=folder, args=args)[1] or {}

    def test_red_window(self):
        self.allow()
        self.assertEqual(self.asked()["permissionDecision"], "allow")
        self.change({"grade": "red", "actions_grade": "red", "risk": {"score": 80, "grade": "red", "reasons": [[60, "민감한 코드: src/pay.py 외 1개"], [10, "바뀐\n줄 722줄"]]}})
        out = self.asked()
        self.assertEqual((out["permissionDecision"], out["permissionDecisionReason"]), (
            "ask", "[하네스] sample PR #12 병합, 판정 🔴 80점, 커밋 aaaaaaa. 🔴인 이유: 서비스 레포 Actions 등급 🔴, 민감한 코드: src/pay.py 외 1개, 바뀐 줄 722줄."))
        self.assertEqual(guard_hook.take_ticket("sample", "T1", out["updatedInput"]["command"].split()[-1])[0], "red")
        self.assertEqual(guard_hook.records()[-1]["rule"], "merge-red")
        self.assertNotIn("updatedInput", self.asked(command="cd /x && harness task merge sample T1"))
        self.assertNotIn("updatedInput", self.asked(args=["--codex"]))
        work = self.tmp / "work"
        work.mkdir(exist_ok=True)
        config.set_worker("sample/T1/run-9", {"path": str(work), "role": "implement", "handle": "x"})
        self.assertEqual(self.asked(folder=work)["permissionDecision"], "deny")
        self.allow("--deploys")
        self.assertRegex(self.asked()["permissionDecisionReason"], "PR #12 .*🔴 80점.*운영에 배포됩니다")

    def test_window_text_keeps_the_main_reason(self):
        self.allow()
        self.change({"grade": "red", "actions_grade": "red", "risk": {"score": 10, "grade": "green", "reasons": [[10, "일반 코드: \x1b\u202e" + "a/" * 200]]}})
        text = merge.question("sample", "T1")
        self.assertIn("이유: 서비스 레포 Actions 등급 🔴, 일반 코드: a/a/", text)
        self.assertLess(len(text), 400)
        self.change({"risk": None})
        self.assertEqual(merge.question("sample", "T1"), "")
        self.assertEqual(self.asked()["permissionDecision"], "allow")
        self.refused("허가하지 않은")

    def test_red_from_window_to_merge(self):
        self.allow()
        self.change({"grade": "red"})
        value = self.asked()["updatedInput"]["command"].split()[-1]
        now = {"number": 12, "state": "OPEN", "headRefName": self.task()["branch"], "baseRefName": "main", "headRefOid": HEAD, "title": "제목", "labels": []}
        with mock.patch.object(github, "pull_request", side_effect=[now, {**now, "state": "MERGED"}]), mock.patch.object(github, "gh") as gh, \
                mock.patch.object(github, "ci", return_value=([("test", "SUCCESS")], True)), mock.patch.object(github, "delete_branch", return_value=""):
            self.assertIn("🔴", self.ok("task", "merge", "sample", "T1", "--ticket", value))
        gh.assert_called_once()

    def test_label_turned_red_after_ready(self):
        self.allow()
        with self.assertRaisesRegex(Refused, "Actions"):
            self.merge(ready={"labels": [{"name": "risk:high"}]})
        self.change({"grade": "red"})
        self.assertEqual(len(self.merge(ticket="red", ready={"labels": [{"name": "risk:high"}]})), 2)

    def test_no_window_for_what_cannot_be_merged(self):
        self.allow()
        self.change({"grade": "red"})
        for fields, verdict in (({"status": "verifying"}, {}), ({"status": "passed"}, {"accepted_skips": ["S1"]})):
            self.change(verdict, **fields)
            self.assertEqual(self.asked()["permissionDecision"], "allow")
            self.refused("사용자가 합니다", ticket="red")
        self.assertEqual(merge.question("sample", "T99"), "")
        with tasks.edit(self.store, "sample", "T1", "판정 지움") as t:
            t["verdict"] = None
        self.assertEqual(merge.question("sample", "T1"), "")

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
        self.change({"grade": "red"})
        self.assertEqual(len(self.merge(ticket="red", labels=[{"name": "risk:high"}])), 2)

    def test_unfinished_merge_is_not_reported_as_done(self):
        self.allow()
        with self.assertRaisesRegex(Refused, "아직 병합되지"):
            self.merge(after="OPEN")

    def test_deletes_the_merged_branch(self):
        self.allow()
        self.merge()
        self.deleted.assert_called_once_with("owner/sample", self.task()["branch"], HEAD)
        self.assertIn("지웠습니다", self.note)
        for left in ("열린 PR #13", HarnessError("권한이 없습니다")):  # 병합은 끝났으므로 오류가 아니다
            self.merge(left=left)
            self.assertRegex(self.note, "남겨 두었습니다.*(#13|권한)")
        with self.assertRaises(Refused):
            self.merge(after="OPEN")
        self.deleted.assert_not_called()

    def test_long_lived_branches_stay(self):
        with mock.patch.object(github, "delete_branch", return_value="") as delete:
            for name in ("main", "Develop", "release/1.2", "stage", "qa"):
                self.assertIn("계속 쓰는", merge.clean(self.store, "o/r", name, HEAD))
            delete.assert_not_called()
            merge.clean(self.store, "o/r", "fix/release-note", HEAD)
            delete.assert_called_once()
            real = projects.get(self.store, "sample")
            with mock.patch.object(projects, "all_projects", return_value=[{**real, "base_branch": "v2"}]):
                self.assertIn("계속 쓰는", merge.clean(self.store, "Owner/Sample", "v2", HEAD))
                self.assertIn("지웠습니다", merge.clean(self.store, "owner/other", "v2", HEAD))

    def test_unknown_result_is_told(self):
        self.allow()
        value, t = give(), self.task()
        now = {"number": 12, "state": "OPEN", "headRefName": t["branch"], "baseRefName": "main", "headRefOid": HEAD, "title": "제목", "labels": []}
        with mock.patch.object(github, "pull_request", side_effect=[now, HarnessError("답하지 않습니다")]), mock.patch.object(github, "gh"), \
                mock.patch.object(github, "ci", return_value=([], True)), self.assertRaisesRegex(HarnessError, "(?s)이미 병합됐을 수.*지우지 않았습니다"):
            merge.merge(self.store, "sample", "T1", value)
        self.assertEqual([r["verdict"] for r in self.results()], ["unconfirmed"])

    def results(self):
        return [r for r in guard_hook.records() if r["verdict"] in guard_hook.MERGED]

    def test_result_is_recorded(self):
        self.allow()
        self.change({"grade": "green", "risk": {"score": 5, "grade": "green", "reasons": []}})
        self.refused("꺼져|허가하지", ticket=None)
        self.assertEqual(self.results(), [])  # 요청하지 않은 병합은 결과가 아니다
        self.merge()
        [row] = self.results()
        self.assertEqual({k: row[k] for k in ("project", "task", "pr", "grade", "score", "head", "verdict", "text")},
                         {"project": "sample", "task": "T1", "pr": 12, "grade": "green", "score": 5, "head": HEAD, "verdict": "merged", "text": "T1 PR #12 🟢 5점"})
        with self.assertRaises(Refused):
            self.merge(after="OPEN")
        with self.assertRaises(HarnessError):
            self.merge(fail="merge", after="OPEN")
        self.assertEqual([r["verdict"] for r in self.results()], ["merged", "unconfirmed", "failed"])
        stats = json.loads(self.ok("guard", "stats", "--json"))
        self.assertEqual((stats["total"], stats["merged"], stats["failed"], stats["unconfirmed"]), (0, 1, 1, 1))
        guard_hook.record({"at": "2026-01-02T03:04:05+09:00", "verdict": "allow", "rule": None})
        self.assertIn("성공 1번, 실패 1번, 확인 못 함 1번", self.ok("guard", "stats"))

    def test_late_answer_is_checked_again(self):
        self.allow()
        self.merge(fail="merge")  # 오류로 끝났지만 실제로는 병합됐다
        self.assertEqual([r["verdict"] for r in self.results()], ["merged"])
        self.deleted.assert_called_once()
        with self.assertRaisesRegex(HarnessError, "거절$"):  # 그 틈에 사용자가 다른 커밋을 병합했다
            self.merge(fail="merge", tip="b" * 40)
        self.assertEqual([r["verdict"] for r in self.results()], ["merged", "failed"])
        self.deleted.assert_not_called()

    def test_draft_is_made_ready_then_merged(self):
        self.allow()
        self.merge(isDraft=True)
        self.assertEqual(self.steps, ["ready", "wait", "merge"])
        self.merge(isDraft=False)
        self.assertEqual(self.steps, ["merge"])

    def test_draft_that_cannot_be_made_ready_stays_draft(self):
        self.allow()
        with self.assertRaises(HarnessError) as e:
            self.merge(isDraft=True, fail="ready")
        self.assertNotIn("준비 상태로", str(e.exception))
        self.assertEqual([c[1] for c in self.calls], ["ready"])
        self.assertEqual(self.results(), [])

    def test_draft_blocked_after_ready_stays_open(self):
        self.allow()
        good = [("test", "SUCCESS")]
        for result in ("PENDING", "FAILURE"):
            with self.subTest(result), self.assertRaisesRegex(Refused, "초안에서 준비 상태로 바뀐 채 열려"):
                self.merge(isDraft=True, ci=[good, [("test", result)]])
            self.assertEqual([c[1] for c in self.calls], ["ready", "wait"])
        self.merge(isDraft=False)  # CI가 끝난 뒤 다시 부르면 바로 병합한다
        self.assertEqual(self.steps, ["merge"])

    def test_failure_is_told_only_for_drafts(self):
        self.allow()
        for draft in (True, False):
            with self.assertRaises(HarnessError) as e:
                self.merge(isDraft=draft, fail="merge", after="OPEN")
            self.assertEqual("준비 상태로" in str(e.exception), draft)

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

    def test_ci_must_pass(self):
        self.allow()
        for result in ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE", "STALE", "ERROR", "", "모름"):
            with self.subTest(result):
                self.refused("통과하지 못한 CI 검사가 있습니다: lint", ci=[[("test", "SUCCESS"), ("lint", result)]])
        for result in ("PENDING", "EXPECTED"):
            self.refused("아직 끝나지 않았습니다: lint", ci=[[("test", "SUCCESS"), ("lint", result)]])
        passed = [("test", "SUCCESS"), ("skip", "SKIPPED"), ("note", "NEUTRAL")]
        self.assertEqual(len(self.merge(ci=[passed, passed])), 2)

    def test_ci_must_have_run(self):
        self.allow()
        with mock.patch.object(github, "has_workflows", return_value=True):
            for rows in ([], [("Vercel", "SUCCESS")], [("test", "SKIPPED")]):
                self.refused("성공한 Actions 실행이 없습니다", ci=[rows], ran=False)
        with mock.patch.object(github, "has_workflows", return_value=False):
            self.assertEqual(len(self.merge(ci=[[], []], ran=False)), 2)

    def test_checked_again_after_ready(self):
        """초안을 풀면 CI가 새로 돌고 등급이 바뀔 수 있다."""
        self.allow()
        good = [("test", "SUCCESS")]
        for text, kw in (("아직 끝나지", {"ci": [good, [("test", "PENDING")]]}), ("Actions", {"ready": {"labels": [{"name": "risk:unknown"}]}}),
                         ("커밋이 바뀌었습니다", {"ready": {"headRefOid": "b" * 40}})):
            with self.subTest(text), self.assertRaisesRegex(Refused, f"(?s){text}.*준비 상태로"):
                self.merge(**kw)
            self.assertEqual([c[1] for c in self.calls], ["ready", "wait"])
        self.merge()
        self.assertEqual(self.steps, ["ready", "wait", "merge"])
        with mock.patch.object(self, "wait", side_effect=lambda: self.change(status="blocked")), self.assertRaisesRegex(Refused, "상태가 바뀌었습니다"):
            self.merge()
        self.assertEqual([c[1] for c in self.calls], ["ready"])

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
        self.assertIn("harness task merge sample T1", self.ok("status"))
        self.change({"accepted_skips": ["S1"]})
        self.assertIn("사용자가 병합한 뒤", self.ok("status"))

    def test_short_commit_never_reaches_github(self):
        with mock.patch.object(github, "gh") as gh, self.assertRaises(HarnessError):
            github.merge("o/r", 1, "abc1234", "")
        gh.assert_not_called()


class SettleTest(unittest.TestCase):
    def test_waits(self):
        with mock.patch.object(merge, "time") as clock:
            merge.settle()
        clock.sleep.assert_called_once_with(merge.SETTLE)


class DeleteBranchTest(unittest.TestCase):
    def delete(self, tip=HEAD, stacked=(), other=(), default="main", fails=False, left=True):
        prs = lambda numbers: {"nodes": [{"number": n} for n in numbers]}
        look = lambda tip: json.dumps({"data": {"repository": {"id": "R1", "defaultBranchRef": {"name": default}, "ref": tip and {"target": {"oid": tip}},
                                                              "stacked": prs(stacked), "other": prs(other)}}})
        answers = [look(tip), HarnessError("거절"), look(tip if left else None)] if fails else [look(tip), "{}"]
        with mock.patch.object(github, "gh", side_effect=answers) as gh:
            why = github.delete_branch("o/r", "fix/#1", HEAD)
        self.sent = [c.args for c in gh.call_args_list[1:]]
        return why

    def test_deletes_only_at_the_merged_commit(self):
        self.assertEqual(self.delete(), "")
        [sent] = self.sent
        for word in ("repo=R1", "ref=refs/heads/fix/#1", f"head={HEAD}"):
            self.assertIn(word, sent)
        self.assertIn(f'beforeOid: $head, afterOid: "{"0" * 40}"', " ".join(sent))

    def test_leaves_the_branch(self):
        for text, kw in (("올라온 커밋", {"tip": "b" * 40}), ("#13", {"stacked": [13]}), ("#14", {"other": [14]}), ("기본 브랜치", {"default": "fix/#1"}), ("^$", {"tip": None})):
            self.assertRegex(self.delete(**kw), text)
            self.assertEqual(self.sent, [])

    def test_failure_is_fine_only_when_already_gone(self):
        self.assertEqual(self.delete(fails=True, left=False), "")
        with self.assertRaisesRegex(HarnessError, "거절"):
            self.delete(fails=True)


class CiTest(unittest.TestCase):
    """GitHub의 답을 읽는 부분."""

    def ci(self, runs=(), checks=(), head=HEAD, total=None):
        runs = [{"id": i, "workflow_id": 1, "name": "test", "path": ".github/workflows/test.yml", "event": "pull_request", "status": "completed",
                 "conclusion": "success", "created_at": "1", **r} for i, r in enumerate(runs)]
        answers = [{"total_count": len(runs) if total is None else total, "workflow_runs": runs}, {"headRefOid": head, "statusCheckRollup": list(checks)}]
        with mock.patch.object(github, "gh", side_effect=[json.dumps(a) for a in answers]):
            rows, self.ran = github.ci("o/r", 1, HEAD)
        return rows

    def job(self, conclusion="SUCCESS", number=1, **kw):
        return {"__typename": "CheckRun", "workflowName": "test", "name": "unit", "status": "COMPLETED", "conclusion": conclusion, "startedAt": "1",
                "detailsUrl": f"https://github.com/o/r/actions/runs/1/job/{number}", **kw}

    def test_reads_both_lists(self):
        self.assertEqual(self.ci(), [])
        self.assertFalse(self.ran)
        self.assertEqual(self.ci([{}], [self.job()]), [("test", "SUCCESS"), ("test / unit", "SUCCESS")])
        self.assertTrue(self.ran)
        self.assertEqual(self.ci([{"status": "queued", "conclusion": None}]), [("test", "PENDING")])  # 작업이 아직 만들어지지 않았다
        self.assertEqual(self.ci([{"conclusion": "action_required"}]), [("test", "ACTION_REQUIRED")])
        self.assertEqual(self.ci(checks=[self.job("", status="IN_PROGRESS")]), [("test / unit", "PENDING")])
        self.assertEqual(self.ci(checks=[{"__typename": "StatusContext", "context": "외부", "state": "PENDING"}]), [("외부", "PENDING")])

    def test_what_counts_as_run(self):
        for run in ({"path": "dynamic/github-code-scanning/codeql"}, {"conclusion": "skipped"}):
            self.ci([run], [self.job("SKIPPED")])
            self.assertFalse(self.ran, run)

    def test_newer_run_replaces_older(self):
        """시각이 같아도 번호로 가른다."""
        for old in ("CANCELLED", "FAILURE"):
            self.assertEqual(self.ci(checks=[self.job(old), self.job(number=2)]), [("test / unit", "SUCCESS")])
            self.assertEqual(self.ci([{"conclusion": old.lower()}, {}]), [("test", "SUCCESS")])
            self.assertIn(("test / unit", old), self.ci(checks=[self.job(), self.job(old, 2)]))
            for other in (self.job(number=2, name="lint"), self.job("SKIPPED", 2), self.job("NEUTRAL", 2)):
                self.assertIn(("test / unit", old), self.ci(checks=[self.job(old), other]))
            self.assertIn(("test", old), self.ci([{"conclusion": old.lower(), "event": "push"}, {}]))
            self.assertIn(("unit", old), self.ci(checks=[self.job(old, workflowName=""), self.job(number=2, workflowName="")]))
        self.assertEqual(self.ci([{}, {"status": "queued", "conclusion": None}]), [("test", "PENDING")])

    def test_unsure_answers_are_refused(self):
        with self.assertRaisesRegex(HarnessError, "커밋이 바뀌었습니다"):
            self.ci(head="b" * 40)
        with self.assertRaisesRegex(HarnessError, "너무 많아"):
            self.ci([{}], total=101)

    def test_workflows(self):
        for path, state, expected in ((".github/workflows/ci.yml", "active", True), (".github/workflows/ci.yml", "disabled_manually", False),
                                      ("dynamic/pages/pages-build-deployment", "active", False)):
            with mock.patch.object(github, "gh", return_value=json.dumps({"workflows": [{"path": path, "state": state}]})):
                self.assertEqual(github.has_workflows("o/r"), expected)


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
