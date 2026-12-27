import json
import subprocess
import sys

from harness.store import HarnessError, Store
from tests.helpers import TempCase, git

FILE = "projects/sample/project.json"


class StoreTest(TempCase):
    def setUp(self):
        super().setUp()
        self.store = Store.create(self.state)

    def put(self, value, rel=FILE):
        with self.store.transaction("test: 저장") as tx:
            tx.write(rel, {"schema": 1, "n": value})

    def child(self, code):
        return subprocess.Popen([sys.executable, "-c", code, str(self.state)])

    def test_write_is_committed(self):
        self.put(1)
        self.assertEqual(self.store.read(FILE)["n"], 1)
        self.assertEqual(git(self.state, "status", "--porcelain"), "")
        self.assertEqual(git(self.state, "log", "-1", "--format=%s"), "test: 저장")

    def test_same_content_makes_no_commit(self):
        self.put(1)
        before = git(self.state, "rev-parse", "HEAD")
        self.put(1)
        self.assertEqual(git(self.state, "rev-parse", "HEAD"), before)

    def test_error_inside_transaction_writes_nothing(self):
        self.put(1)
        with self.assertRaises(ValueError):
            with self.store.transaction("x") as tx:
                tx.write(FILE, {"schema": 1, "n": 2})
                raise ValueError
        self.assertEqual(self.store.read(FILE)["n"], 1)

    def test_transaction_reads_its_own_write(self):
        with self.store.transaction("x") as tx:
            tx.write(FILE, {"schema": 1, "n": 7})
            self.assertEqual(tx.read(FILE)["n"], 7)

    def test_unknown_schema_stops(self):
        self.put(1)
        path = self.state / FILE
        path.write_text(json.dumps({"schema": 99}), encoding="utf-8")
        with self.assertRaises(HarnessError):
            self.store.read(FILE)
        with self.assertRaises(HarnessError):
            with self.store.transaction("x") as tx:
                tx.write(FILE, {"schema": 1})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"schema": 99})

    def test_broken_json_is_reported(self):
        self.put(1)
        (self.state / FILE).write_text("{", encoding="utf-8")
        with self.assertRaises(HarnessError):
            self.store.read(FILE)

    def test_path_cannot_escape_state(self):
        for rel in ("../x.json", "projects/../../x.json", "/tmp/x.json", ".git/config"):
            with self.subTest(rel), self.assertRaises(HarnessError):
                self.put(1, rel)

    def test_parallel_updates_are_not_lost(self):
        self.put(0)
        code = ("import sys\nfrom harness.store import Store\ns=Store(sys.argv[1])\n"
                f"for _ in range(4):\n with s.transaction('test: 더하기') as tx:\n"
                f"  d=tx.read('{FILE}'); d['n']+=1; tx.write('{FILE}', d)\n")
        procs = [self.child(code) for _ in range(3)]
        self.assertEqual([p.wait(60) for p in procs], [0, 0, 0])
        self.assertEqual(self.store.read(FILE)["n"], 12)

    def test_parallel_commits_of_different_projects(self):
        code = ("import sys\nfrom harness.store import Store\ns=Store(sys.argv[1])\n"
                "for i in range(4):\n with s.transaction('test: 저장') as tx:\n"
                "  tx.write('projects/NAME/project.json', {'schema': 1, 'n': i})\n")
        procs = [self.child(code.replace("NAME", n)) for n in ("aa", "bb", "cc")]
        self.assertEqual([p.wait(60) for p in procs], [0, 0, 0])
        self.assertEqual(git(self.state, "status", "--porcelain"), "")
        self.assertEqual(git(self.state, "rev-list", "--count", "HEAD"), "13")

    def test_kill_before_replace_keeps_old_file(self):
        self.put(1)
        code = ("import os, sys\nfrom harness import store\n"
                "store.os.replace=lambda *a: os._exit(9)\ns=store.Store(sys.argv[1])\n"
                f"with s.transaction('x') as tx: tx.write('{FILE}', {{'schema': 1, 'n': 2}})\n")
        self.assertEqual(self.child(code).wait(60), 9)
        self.assertEqual(self.store.read(FILE)["n"], 1)
        self.put(3)
        self.assertEqual(self.store.read(FILE)["n"], 3)
        self.assertEqual(list((self.state / FILE).parent.iterdir()), [self.state / FILE])

    def test_kill_before_commit_is_recovered(self):
        self.put(1)
        code = ("import os, sys\nfrom harness import store\n"
                "store.Store._commit=lambda *a: os._exit(9)\ns=store.Store(sys.argv[1])\n"
                f"with s.transaction('x') as tx: tx.write('{FILE}', {{'schema': 1, 'n': 2}})\n")
        self.assertEqual(self.child(code).wait(60), 9)
        self.assertNotEqual(git(self.state, "status", "--porcelain"), "")
        self.put(5, "projects/other/project.json")
        self.assertEqual(git(self.state, "status", "--porcelain"), "")
        self.assertEqual(self.store.read(FILE)["n"], 2)
        self.assertIn("recover", git(self.state, "log", "-2", "--format=%s"))


class CreateTest(TempCase):
    def test_existing_state_is_reused(self):
        Store.create(self.state)
        head = git(self.state, "rev-parse", "HEAD")
        Store.create(self.state)
        self.assertEqual(git(self.state, "rev-parse", "HEAD"), head)

    def test_folder_with_other_files_is_refused(self):
        self.state.mkdir()
        (self.state / "memo.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(HarnessError):
            Store.create(self.state)

    def test_code_repo_is_refused(self):
        self.state.mkdir()
        git(self.state, "init", "-q")
        (self.state / "app.py").write_text("x", encoding="utf-8")
        with self.assertRaises(HarnessError):
            Store.create(self.state)

    def test_folder_inside_another_repo_is_refused(self):
        git(self.tmp, "init", "-q")
        with self.assertRaises(HarnessError):
            Store.create(self.state)
        self.assertFalse(self.state.exists())

    def test_missing_state_folder(self):
        with self.assertRaises(HarnessError):
            Store(self.tmp / "none")
