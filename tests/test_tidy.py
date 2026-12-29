"""끝난 작업의 터미널과 폴더 정리. 실제 Orca와 다른 기기는 부르지 않는다."""
import json
import unittest
from pathlib import Path
from unittest import mock

from harness import config, tasks, tidy
from harness.runners.orca import OrcaRunner, idle
from harness.store import HarnessError
from tests.helpers import TempCase, git
from tests.test_verify import VerifyCase


class TidyTest(VerifyCase):
    def setUp(self):
        super().setUp()
        self.path = Path(self.worker()["path"])
        self.busy = self.runner._dir() / "busy"

    def close(self, tid="T1", **info):
        with self.info(tid, **{"state": "MERGED", **info}):
            return self.cli("task", "done", "sample", tid)[1]

    def branches(self):
        return git(self.repo, "branch", "--format=%(refname:short)").split()

    def test_done_removes_the_folder_and_the_merged_branch(self):
        branch = self.task()["branch"]
        self.assertIn(branch, self.branches())
        self.round()
        out = self.close()
        self.assertIn(f"정리했습니다: {self.path}", out)
        self.assertFalse(self.path.exists())
        self.assertNotIn(branch, self.branches())
        self.assertIn("main", self.branches())
        self.assertEqual(config.workers(), {})

    def test_done_keeps_what_is_not_merged(self):
        self.round()
        (self.path / "a.txt").write_text("x", encoding="utf-8")
        self.assertIn(f"커밋하지 않은 변경이 있어 남겨 둡니다: {self.path}", self.close())
        git(self.path, "add", "-A")
        git(self.path, "commit", "-qm", "more")
        git(self.repo, "update-ref", "refs/remotes/origin/other", git(self.path, "rev-parse", "HEAD"))  # 올렸지만 병합하지 않았다
        code, out, _ = self.cli("task", "clean", "sample", "T1")
        self.assertEqual(code, 1)
        self.assertIn(f"병합되지 않은 커밋이 있어 남겨 둡니다: {self.path}", out)
        self.assertTrue(self.path.exists())

    def test_running_server_keeps_the_folder(self):
        self.round()
        self.busy.write_text("dev-server", encoding="utf-8")
        out = self.close()
        self.assertIn("dev-server", out)
        self.assertTrue(self.path.exists())
        self.busy.unlink()
        self.assertIn("정리했습니다", self.ok("task", "clean", "--stale"))
        self.assertFalse(self.path.exists())
        self.assertIn("정리할 것이 없습니다", self.ok("task", "clean", "--stale"))

    def test_terminals_that_cannot_be_checked_keep_the_folder(self):
        self.round()
        with mock.patch.object(type(self.runner), "close_idle", side_effect=HarnessError("답 없음")):
            self.assertIn("답 없음", self.close())
        self.assertTrue(self.path.exists())

    def test_cancel_closes_only_terminals(self):
        with mock.patch.object(type(self.runner), "close_idle", return_value=[]) as closed, mock.patch.object(type(self.runner), "remove") as removed:
            out = self.ok("task", "cancel", "sample", "T1", "--reason", "그만")
            self.ok("task", "clean", "--stale")
            closed.assert_called_with(str(self.path))
            removed.assert_not_called()
        self.assertIn(f"작업 폴더는 남겨 두었습니다: {self.path}", out)

    def test_stale_touches_only_closed_tasks(self):
        self.add(owned_paths=["x/"])
        self.start("T2")
        self.round()
        other = Path(self.worker("T2")["path"])
        with mock.patch.object(type(self.runner), "remote") as remote:
            with self.info(state="MERGED"):
                tasks.done(self.store, "sample", "T1", mock.Mock(wraps=self.runner, close_idle=lambda p: ["x"]))
            self.ok("task", "clean", "--stale", "sample")
            remote.assert_not_called()
        self.assertFalse(self.path.exists())
        self.assertTrue(other.exists())
        self.assertEqual(self.runner.status(self.worker("T2")["handle"]), "working")

    def test_folder_nobody_recorded(self):
        branch, trees = self.task()["branch"], self.path.parent
        for name, made in (("sample-t1-2", f"{branch}-2"), ("sample-t1-9", "mine"), ("sample-t11", "work/sample-t11"), ("Sample-T1", f"{branch}-3")):
            git(self.repo, "worktree", "add", "-q", "-b", made, str(trees / f"x-{name}" if name == "Sample-T1" else trees / name), "main")
        self.assertEqual([Path(p).name for p in tasks.orphans("sample", self.task())], ["sample-t1-2"])
        self.round()
        self.close()
        self.assertFalse((trees / "sample-t1-2").exists())
        for name in ("sample-t1-9", "sample-t11", "x-Sample-T1"):
            self.assertTrue((trees / name).exists(), name)
        self.assertTrue(self.repo.exists())

    def move_to(self, machine):
        with tasks.edit(self.store, "sample", "T1", "다른 기기") as t:
            for r in t["runs"]:
                r["machine"] = machine
        for k in config.workers():
            config.drop_worker(k)

    def test_other_machine_is_told_to_clean(self):
        self.round()
        self.move_to("laptop")
        answer = "화면" + tidy.report(["남은 것"], ["C:/w/sample-t1"]) + "HARNESS-END"
        with mock.patch.object(type(self.runner), "remote", return_value=answer) as remote:
            out = self.close()
        machine, repos, commands = remote.call_args.args
        self.assertEqual((machine, commands), ("laptop", ["harness sync", "harness task clean sample T1 --here --report"]))
        self.assertEqual(repos, ["owner/sample"])
        self.assertIn("정리했습니다: [laptop] C:/w/sample-t1", out)
        self.assertIn("참고: [laptop] 남은 것", out)
        with mock.patch.object(type(self.runner), "remote", return_value="error: unrecognized arguments HARNESS-END"):
            code, out, _ = self.cli("task", "clean", "--stale")
        self.assertEqual(code, 1)
        self.assertIn("그 기기에서 harness task clean --stale", out)
        self.assertIn("연결된 기기가 아닙니다", self.cli("task", "clean", "sample", "T1")[1])

    def test_cancel_tells_the_other_machine_to_keep_folders(self):
        self.round()
        self.move_to("laptop")
        with mock.patch.object(type(self.runner), "remote", return_value=tidy.report([], [])) as remote:
            self.ok("task", "cancel", "sample", "T1", "--reason", "그만")
        self.assertIn("--keep-folder", remote.call_args.args[2][1])

    def leave(self):
        """끝났지만 폴더가 남은 작업을 만든다."""
        self.round()
        self.busy.write_text("api", encoding="utf-8")
        self.close()
        self.busy.unlink()
        self.assertTrue(self.path.exists())

    def test_stale_can_keep_folders(self):
        self.leave()
        self.cli("task", "clean", "--stale", "--keep-folder")
        self.assertTrue(self.path.exists())

    def test_env_file_is_not_lost(self):
        exclude = Path(git(self.repo, "rev-parse", "--path-format=absolute", "--git-common-dir")) / "info/exclude"
        with exclude.open("a", encoding="utf-8") as f:
            f.write("\n.env*\n*.log\n")
        (self.path / ".env.local").write_text("A=1", encoding="utf-8")
        (self.path / "x.log").write_text("x", encoding="utf-8")
        self.round()
        out = self.close()
        self.assertIn(".env.local", out)
        self.assertNotIn("A=1", out)
        self.assertTrue(self.path.exists())
        (self.repo / ".env.local").write_text("A=1", encoding="utf-8")
        self.ok("task", "clean", "sample", "T1")
        self.assertFalse(self.path.exists())

    def test_untracked_files_are_seen_whatever_the_settings(self):
        git(self.repo, "config", "status.showUntrackedFiles", "no")
        self.round()
        (self.path / "note.txt").write_text("x", encoding="utf-8")
        self.assertIn("커밋하지 않은 변경", self.close())
        self.assertTrue((self.path / "note.txt").exists())

    def test_commit_made_while_cleaning_is_kept(self):
        self.round()
        made = []

        def commit(runner, path):
            if Path(path) == self.path:
                git(path, "commit", "-q", "--allow-empty", "-m", "late")
                made.append(git(path, "rev-parse", "HEAD"))
            return []
        with mock.patch.object(type(self.runner), "close_idle", commit):
            self.assertIn("브랜치를 남겨 둡니다", self.close())
        self.assertEqual(git(self.repo, "rev-parse", self.task()["branch"]), made[0])

    def test_idle_terminals_close_even_when_the_folder_stays(self):
        self.round()
        (self.path / "a.txt").write_text("x", encoding="utf-8")
        with mock.patch.object(type(self.runner), "close_idle", return_value=[]) as closed:
            self.close()
        self.assertIn(mock.call(str(self.path)), closed.call_args_list)

    def test_cancel_stops_a_worker_on_another_machine_first(self):
        self.add(owned_paths=["x/"])
        self.start("T2")
        with tasks.edit(self.store, "sample", "T2", "다른 기기") as t:
            t["runs"][0]["machine"] = "laptop"
        with mock.patch.object(type(self.runner), "remote", return_value=tidy.report(["run-1: 못 멈춤"], [])):
            code, _, err = self.cli("task", "cancel", "sample", "T2", "--reason", "그만")
        self.assertEqual(code, 1)
        self.assertIn("못 멈춤", err)
        self.assertEqual(self.task("T2")["status"], "running")
        with mock.patch.object(type(self.runner), "remote", return_value=tidy.report([], [])) as remote:
            self.ok("task", "cancel", "sample", "T2", "--reason", "그만")
        self.assertEqual([c.args[2][1] for c in remote.call_args_list],
                         ["harness task clean sample T2 --stop --here --report", "harness task clean sample T2 --keep-folder --here --report"])
        self.assertEqual(self.task("T2")["status"], "cancelled")

    def test_stop_only_stops(self):
        self.add(owned_paths=["x/"])
        self.start("T2")
        self.assertIn("HARNESS-REPORT:", self.ok("task", "clean", "sample", "T2", "--stop", "--here", "--report"))
        self.assertEqual(self.runner.status(self.worker("T2")["handle"]), "failed")
        self.assertEqual(self.task("T2")["status"], "running")
        self.assertTrue(Path(self.worker("T2")["path"]).exists())

    def test_gone_reaches_the_other_machine(self):
        self.round()
        self.move_to("laptop")
        with mock.patch.object(type(self.runner), "remote", return_value=tidy.report([], [])) as remote, self.info(state="MERGED"):
            self.ok("task", "done", "sample", "T1", "--gone")
        self.assertIn("--gone", remote.call_args.args[2][1])

    def test_strange_answer_from_orca(self):
        self.round()
        self.move_to("laptop")
        with mock.patch.object(type(self.runner), "remote", side_effect=KeyError("terminal")):
            self.assertIn("정리하지 못했습니다", self.close())

    def test_report_never_asks_another_machine(self):
        self.round()
        self.move_to("laptop")
        with mock.patch.object(type(self.runner), "remote") as remote:
            for args in (("sample", "T1"), ("--stale",)):
                self.assertIn("HARNESS-REPORT:", self.ok("task", "clean", *args, "--here", "--report"))
        remote.assert_not_called()

    def test_wrong_words(self):
        for args in ((), ("sample",), ("sample", "T1", "--stale"), ("--stale", "--gone"), ("--stale", "--stop")):
            self.assertNotEqual(self.cli("task", "clean", *args)[0], 0)


def shell(preview, title="sample-t1", **more):
    return {"handle": "t1", "title": title, "preview": preview, "connected": True, **more}


class IdleTest(unittest.TestCase):
    def test_only_a_waiting_shell_is_idle(self):
        path = "C:/w/sample-t1"
        for text in ("PS C:\\w\\sample-t1>", "npm audit fix\nPS C:\\w\\sample-t1>", "C:\\w\\sample-t1>", "me@pc sample-t1 %", "~/w/sample-t1 ❯", "me@pc:~/w/sample-t1$ ", "PS C:\\w\\very-long\n-name\\sample-t1>"):
            self.assertTrue(idle(shell(text), path), text)
        for t in (shell(""), shell("PS C:\\w> npm run dev"), shell("ready on http://localhost:3000"), shell("PS C:\\w>", agentIdentity="claude"), shell("PS C:\\w>", title="emulator-5556"),
                  shell("PS C:\\w>", paneTitle="개발 서버"), shell("PS C:\\w>\nVITE ready"), shell(None)):
            self.assertFalse(idle(t, path), t)
        for text in ("Downloading 45%", "Bundling sample-t1 45%", "me@prod:~$", "root@3f2a:/app#", "emu64a:/ $", "[1] 4242\nme@pc sample-t1 %", "? Pick\n❯",
                     "C:\\w\\sample-t1\nEnter value>", "PS C:\\w\\sample-t11>", "PS C:\\w\\other-sample-t1>"):
            self.assertFalse(idle(shell(text), path), text)
        self.assertTrue(idle(shell("PS C:\\w\\web-server-t1>", title="web-server-t1"), "C:/w/web-server-t1"))  # 폴더 이름이 그럴 뿐이다


class OrcaTidyTest(TempCase):
    def runner(self, **answers):
        self.calls = []

        def call(*args):
            self.calls.append(args)
            r = answers.get(f"{args[0]}_{args[1]}", {})
            if isinstance(r, Exception):
                raise r
            return r
        return OrcaRunner(call=call, wait=0)

    def closed(self):
        return [c[c.index("--terminal") + 1] for c in self.calls if c[1] == "close"]

    def test_closes_only_idle_ones(self):
        rows = [shell("PS C:\\w\\app>"), {**shell("listening"), "handle": "t2", "title": "api"}, {**shell("PS C:\\w>"), "handle": "t3", "connected": False}]
        self.assertEqual(self.runner(terminal_list={"terminals": rows}).close_idle("C:/w/app"), ["api"])
        self.assertEqual(set(self.closed()), {"t1"})

    ENV = {"environments": [{"name": "laptop", "hostPlatform": "win32"}]}
    REPO = {"repos": [{"path": "C:/other"}, {"path": "C:/r", "gitRemoteIdentity": {"canonicalKey": "github.com/Owner/Sample"}}]}

    def test_remote_opens_and_closes_its_own_terminal(self):
        r = self.runner(environment_list=self.ENV, repo_list=self.REPO, terminal_create={"terminal": {"handle": "new"}},
                        terminal_read={"terminal": {"tail": ["HARNESS-REPORT:YW", "Jj: HARNESS-E", "ND"]}})
        self.assertIn("HARNESS-REPORT:YWJj:", r.remote("laptop", ["owner/sample"], ["harness sync"]))
        self.assertEqual(self.closed(), ["new"])
        create = next(c for c in self.calls if c[1] == "create")
        self.assertIn("path:C:/r", create)
        sent = next(c for c in self.calls if c[1] == "send")[-1]
        self.assertNotIn("HARNESS-END", sent)  # 친 글을 끝으로 착각하지 않는다

    def test_remote_failures(self):
        for answers in ({"environment_list": {"environments": []}}, {"environment_list": self.ENV, "repo_list": {"repos": []}}):
            with self.assertRaises(HarnessError):
                self.runner(**answers).remote("laptop", ["owner/sample"], ["x"])
        r = self.runner(environment_list=self.ENV, repo_list=self.REPO, terminal_create={"terminal": {"handle": "new"}}, terminal_send=HarnessError("끊김"))
        with self.assertRaises(HarnessError):
            r.remote("laptop", ["owner/sample"], ["x"])
        self.assertEqual(self.closed(), ["new"])

    def test_folder_of_a_failed_prepare_is_removed(self):
        repo, folder = self.tmp / "repo", self.tmp / "folder"
        git(self.tmp, "init", "-q", "-b", "main", str(repo))
        git(repo, "commit", "-q", "--allow-empty", "-m", "first")

        def call(*args):
            if args[1] == "create":
                git(repo, "worktree", "add", "-q", "-b", "work/a-2", str(folder), "main")
                return {"worktree": {"path": str(folder)}}
            git(repo, "worktree", "remove", str(folder))
            return {}
        with self.assertRaises(HarnessError):
            OrcaRunner(call=call, wait=0).prepare(str(repo), "a", "work/a", "main")
        self.assertFalse(folder.exists())
        self.assertEqual(git(repo, "branch", "--list", "work/a-2"), "")


class ReportTest(unittest.TestCase):
    def test_survives_wrapping(self):
        line = tidy.report(["한글 안내 " * 20], ["C:/w"])
        self.assertTrue(line.isascii())
        self.assertEqual(json.loads(__import__("base64").b64decode(line.split(":")[1]))["cleaned"], ["C:/w"])
