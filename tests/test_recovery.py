"""리뷰에서 재현된 문제 상황. 꺼지거나 기기 설정이 달라도 상태를 계속 쓸 수 있어야 한다."""
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from harness import doctor, store as store_module
from harness.store import HarnessError, Store
from tests.helpers import TempCase, git
from tests.test_sync import SyncCase, path


class MergeCrashTest(SyncCase):
    def crash(self, resolve, point):
        code = ("import os, sys\nfrom harness import store\nreal=store.run_git\n"
                "def fake(root, *a, **k):\n"
                f" if a[0] == '{point}' and (store.Path(root)/'.git/MERGE_HEAD').exists(): os._exit(9)\n"
                " return real(root, *a, **k)\n"
                f"store.run_git=fake\nstore.Store(sys.argv[1]).sync({resolve!r})\n")
        r = subprocess.run([sys.executable, "-c", code, str(self.b.root)], timeout=60)
        self.assertEqual(r.returncode, 9)

    def check_usable(self, resolve):
        self.put(self.b, "cc", n=1)
        self.b.sync(resolve)
        self.assertEqual(git(self.b.root, "status", "--porcelain"), "")
        self.assertFalse((self.b.root / ".git/MERGE_HEAD").exists())

    def test_kill_before_merge_commit(self):
        self.put(self.a, "aa", n=1)
        self.a.sync()
        self.put(self.b, "bb", n=1)
        self.crash({}, "commit")
        self.check_usable({})
        self.assertEqual(self.b.read(path("aa"))["n"], 1)

    def test_kill_while_resolving(self):
        self.conflict()
        resolve = {path("aa"): "local"}
        for point in ("checkout", "commit"):
            self.crash(resolve, point)
        self.check_usable(resolve)
        self.assertEqual(self.b.read(path("aa"))["z"], 2)

    def half_merge(self):
        """git이 파일을 쓰다가 꺼진 상태. 새 파일은 반쯤 있고, 있던 파일은 사라졌고, MERGE_HEAD는 아직 없다."""
        self.put(self.a, "aa", n=1)
        self.a.sync()
        self.b.sync()
        self.put(self.a, "aa", n=2)
        self.put(self.a, "nn", n=2)
        self.a.sync()

    def stop_in_merge(self):
        real = store_module.run_git

        def fake(root, *args, **kw):
            if args[0] == "merge":
                (self.b.root / path("aa")).unlink()
                new = self.b.root / path("nn")
                new.parent.mkdir(parents=True)
                new.write_text("{", encoding="utf-8")
                raise KeyboardInterrupt
            return real(root, *args, **kw)
        with mock.patch.object(store_module, "run_git", fake), self.assertRaises(KeyboardInterrupt):
            self.b.sync()

    def test_kill_while_git_writes_files(self):
        for name, own in (("빨리 감기", False), ("갈라짐", True)):
            with self.subTest(name):
                self.setUp()
                self.half_merge()
                if own:
                    self.put(self.b, "bb", n=1)
                self.stop_in_merge()
                self.assertTrue(self.b.trouble())
                self.put(self.b, "cc", n=1)
                self.assertEqual(self.b.read(path("aa"))["n"], 1)
                self.assertIsNone(self.b.read(path("nn")))
                self.b.sync()
                self.assertEqual((self.b.read(path("aa"))["n"], self.b.read(path("nn"))["n"]), (2, 2))
                self.assertEqual(git(self.b.root, "status", "--porcelain"), "")

    def test_untracked_file_in_the_way_is_kept(self):
        self.half_merge()
        mine = self.b.root / path("nn")
        mine.parent.mkdir(parents=True)
        mine.write_text("내 메모", encoding="utf-8")
        with self.assertRaises(HarnessError):
            self.b.sync()
        self.put(self.b, "cc", n=1)
        self.assertEqual(mine.read_text(encoding="utf-8"), "내 메모")

    def test_clone_with_crlf_setting_has_no_fake_changes(self):
        self.put(self.a, "aa", n=1)
        self.a.sync()
        Path(os.environ["GIT_CONFIG_GLOBAL"]).write_text("[core]\n\tautocrlf = true\n", encoding="utf-8")
        c = self.clone("c")
        self.put(c, "bb", n=1)
        self.assertEqual(git(c.root, "diff", "--name-only", "HEAD~1").split(), [path("bb")])
        self.put(self.a, "aa", n=2)
        self.a.sync()
        c.sync()
        self.assertEqual(c.read(path("aa"))["n"], 2)

    def test_hand_edit_stops_sync(self):
        self.put(self.b, "bb", n=1)
        self.put(self.a, "aa", n=1)
        self.a.sync()
        (self.b.root / path("bb")).write_text('{"schema": 1, "n": 9}', encoding="utf-8")
        with self.assertRaises(HarnessError):
            self.b.sync()
        self.assertEqual(self.b.read(path("bb"))["n"], 9)


class CrashTest(TempCase):
    def setUp(self):
        super().setUp()
        self.store = Store.create(self.state)

    def test_kill_between_two_files_applies_both(self):
        code = ("import os, sys\nfrom harness import store\nreal=store.write_json\nseen=[]\n"
                "def fake(p, d):\n"
                " if 'projects' in p.parts:\n  seen.append(p)\n  if len(seen) == 2: os._exit(9)\n"
                " real(p, d)\n"
                "store.write_json=fake\n"
                "with store.Store(sys.argv[1]).transaction('x') as tx:\n"
                " tx.write('projects/aa/project.json', {'schema': 1})\n tx.write('projects/bb/project.json', {'schema': 1})\n")
        self.assertEqual(subprocess.run([sys.executable, "-c", code, str(self.state)], timeout=60).returncode, 9)
        with self.store.transaction("y") as tx:
            self.assertIsNotNone(tx.read("projects/aa/project.json"))
            self.assertIsNotNone(tx.read("projects/bb/project.json"))
        self.assertEqual(git(self.state, "status", "--porcelain"), "")

    def test_other_files_are_not_committed(self):
        (self.state / "projects/aa").mkdir(parents=True)
        (self.state / "projects/.DS_Store").write_text("x", encoding="utf-8")
        (self.state / "projects/aa/memo.txt").write_text("x", encoding="utf-8")
        with self.store.transaction("x") as tx:
            tx.write("projects/aa/project.json", {"schema": 1})
        self.assertEqual(git(self.state, "ls-files", "projects"), "projects/aa/project.json")
        self.assertEqual(self.store.trouble(), "")

    def test_global_hook_and_signing_do_not_block(self):
        hooks = self.tmp / "hooks"
        hooks.mkdir()
        hook = hooks / "commit-msg"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        Path(os.environ["GIT_CONFIG_GLOBAL"]).write_text(
            f"[core]\n\thooksPath = {hooks.as_posix()}\n[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n", encoding="utf-8")
        Store.create(self.tmp / "other")
        with self.store.transaction("x") as tx:
            tx.write("projects/aa/project.json", {"schema": 1})

    def test_failed_first_commit_is_finished_by_next_create(self):
        new = self.tmp / "new"
        with mock.patch.object(Store, "_commit", side_effect=HarnessError("고장")), self.assertRaises(HarnessError):
            Store.create(new)
        Store.create(new)
        self.assertEqual(git(new, "rev-list", "--count", "HEAD"), "1")

    def test_leftover_temp_file_does_not_block_create(self):
        new = self.tmp / "new"
        new.mkdir()
        (new / ".state.json.tmp").write_text("{", encoding="utf-8")
        Store.create(new)
        self.assertEqual(git(new, "status", "--porcelain"), "")

    def test_doctor_explains_index_lock(self):
        (self.state / ".git/index.lock").write_text("", encoding="utf-8")
        self.assertIn("index.lock", self.store.trouble())

    def test_doctor_survives_broken_state(self):
        self.ok("init", "--state-dir", self.state)
        (self.state / ".git/index").write_bytes(b"broken")
        rows = doctor.check_state()
        self.assertEqual(rows[0][:2], ("상태 폴더", "fail"))

    def test_silent_remote_times_out(self):
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        git(self.state, "remote", "add", "origin", f"http://127.0.0.1:{server.getsockname()[1]}/x.git")
        with mock.patch.object(store_module, "GIT_SECONDS", 2), self.assertRaises(HarnessError):
            self.store.sync()


    def test_own_ssh_command_is_kept(self):
        seen = []

        def fake(args, env, seconds):
            seen.append((args, env.get("GIT_SSH_COMMAND")))
            return real(args, env, seconds)
        real = store_module.run_tree
        git(self.state, "remote", "add", "origin", str(self.tmp / "none"))
        with mock.patch.dict(os.environ):
            os.environ.pop("GIT_SSH_COMMAND", None)
            os.environ.pop("GIT_SSH", None)
            for own in (False, True):
                if own:
                    git(self.state, "config", "core.sshCommand", "my-ssh")
                with mock.patch.object(store_module, "run_tree", fake), self.assertRaises(HarnessError):
                    self.store.sync()
                fetch = [ssh for args, ssh in seen if "fetch" in args][-1]
                self.assertEqual(fetch, None if own else "ssh -o BatchMode=yes")


class RunTreeTest(TempCase):
    def spawn(self, child, then):
        code = f"import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', {child!r}])\n{then}"
        return store_module.run_tree([sys.executable, "-c", code], dict(os.environ), 3)

    def test_timeout_kills_grandchildren(self):
        mark = self.tmp / "mark"
        started = self.tmp / "started"
        child = (f"import time, pathlib\npathlib.Path({str(started)!r}).touch()\ntime.sleep(5)\n"
                 f"pathlib.Path({str(mark)!r}).touch()")
        with self.assertRaises(subprocess.TimeoutExpired):
            self.spawn(child, "time.sleep(30)")
        self.assertTrue(started.exists())
        time.sleep(5)
        self.assertFalse(mark.exists())

    def test_leftover_child_does_not_block(self):
        start = time.monotonic()
        r = self.spawn("import time\ntime.sleep(8)", "print('끝'.encode('unicode_escape').decode())")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "\\ub05d"))
        self.assertLess(time.monotonic() - start, 6)


class ExitCodeTest(TempCase):
    def test_broken_paths_exit_2(self):
        f = self.tmp / "file"
        f.write_text("x", encoding="utf-8")
        self.assertEqual(self.cli("init", "--state-dir", f)[0], 2)
        self.assertEqual(self.cli("init", "--state-dir", f / "sub")[0], 2)

    def test_short_config_uses_defaults(self):
        home = Path(os.environ["AGENT_HARNESS_HOME"])
        home.mkdir()
        (home / "config.json").write_text('{"schema": 1}', encoding="utf-8")
        self.ok("init", "--state-dir", self.state)

    def test_lists_can_be_cleared_but_not_blank(self):
        self.ok("init", "--state-dir", self.state)
        self.ok("project", "add", "sample", "--repo", "o/r", "--sensitive-path", "src/pay/")
        self.assertEqual(self.cli("project", "set", "sample", "--sensitive-path", "")[0], 2)
        self.assertIn("project set sample --test-command", self.ok("status"))
        self.assertEqual(self.cli("project", "set", "sample", "--sensitive-path", "a/", "--clear", "sensitive_paths")[0], 2)
        self.ok("project", "set", "sample", "--clear", "sensitive_paths")
        self.assertNotIn("src/pay", self.ok("project", "list", "--json"))
