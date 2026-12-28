from harness.store import Conflict, HarnessError, Store
from tests.helpers import TempCase, git


def path(name):
    return f"projects/{name}/project.json"


class SyncCase(TempCase):
    def setUp(self):
        super().setUp()
        self.remote = self.tmp / "remote.git"
        git(self.tmp, "init", "-q", "--bare", "-b", "main", str(self.remote))
        self.a = self.clone("a")
        self.a.sync()
        self.b = self.clone("b")

    def clone(self, name):
        git(self.tmp, "clone", "-q", str(self.remote), name)
        return Store.create(self.tmp / name)

    def put(self, store, name, **fields):
        with store.transaction("test: 저장") as tx:
            tx.write(path(name), {"schema": 1, **fields})

    def head(self, store):
        return git(store.root, "rev-parse", "HEAD")

    def conflict(self):
        self.put(self.a, "aa", status="todo", verdict=None, x=1, y=1, z=1)
        self.a.sync()
        self.b.sync()
        self.put(self.a, "aa", status="done", verdict=None, x=1, y=1, z=1)
        self.a.sync()
        self.put(self.b, "aa", status="todo", verdict=None, x=1, y=1, z=2)


class SyncTest(SyncCase):
    def test_different_files_are_merged(self):
        self.put(self.a, "aa", n=1)
        self.a.sync()
        self.put(self.b, "bb", n=2)
        self.b.sync()
        self.a.sync()
        self.assertEqual(self.a.read(path("bb"))["n"], 2)
        self.assertEqual(self.head(self.a), self.head(self.b))

    def test_same_file_changed_on_both_sides_stops(self):
        # 줄이 달라 git은 합칠 수 있어도 상태로는 섞이면 안 된다
        self.conflict()
        before = self.head(self.b)
        with self.assertRaises(Conflict) as e:
            self.b.sync()
        self.assertEqual(e.exception.files, [path("aa")])
        self.assertEqual(self.head(self.b), before)
        self.assertEqual(git(self.b.root, "status", "--porcelain"), "")
        self.put(self.b, "bb", n=1)  # 멈춘 뒤에도 계속 쓸 수 있다

    def test_resolve_remote(self):
        self.conflict()
        self.b.sync({path("aa"): "remote"})
        self.assertEqual(self.b.read(path("aa"))["status"], "done")
        self.assertEqual(self.b.read(path("aa"))["z"], 1)

    def test_resolve_local(self):
        self.conflict()
        self.b.sync({path("aa"): "local"})
        self.assertEqual(self.b.read(path("aa"))["z"], 2)
        self.a.sync()
        self.assertEqual(self.a.read(path("aa"))["status"], "todo")

    def test_resolve_needs_real_conflict(self):
        with self.assertRaises(HarnessError):
            self.a.sync({path("zz"): "local"})

    def test_no_remote(self):
        with self.assertRaises(HarnessError):
            Store.create(self.state).sync()
