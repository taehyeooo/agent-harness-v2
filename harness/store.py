"""상태 폴더 읽기와 쓰기.

상태 폴더는 이 레포 밖의 git 레포다. 읽기, 고치기, 쓰기, 커밋을 잠금 하나로 묶는다.
"""
import contextlib
import json
import os
import signal
import subprocess
import tempfile
import time
from pathlib import Path, PurePosixPath

SCHEMA = 1
MARKER = "state.json"
ATTRIBUTES = ".gitattributes"
LOCK_SECONDS = 30
GIT_SECONDS = 90
# git 훅 안에서 불려도 상태 폴더만 보게 한다.
GIT_LOCATION = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX")


class HarnessError(Exception):
    """잘못된 입력이나 실행 오류."""
    code = 2


class Refused(HarnessError):
    """입력은 맞지만 조건을 만족하지 못함."""
    code = 1


class Conflict(Refused):
    def __init__(self, files):
        self.files = files
        super().__init__(
            "양쪽에서 같은 파일을 바꿔 멈췄습니다. 아무것도 바꾸지 않았습니다.\n"
            + "\n".join(f"  {f}" for f in files)
            + "\n파일마다 남길 쪽을 고르세요: harness sync --resolve <파일> --use local|remote")


def run_tree(args, env, seconds):
    """시간이 넘으면 자식 프로세스까지 끈다. 출력은 파일로 받아, 남은 자식이 쥐고 있어도 기다리지 않는다."""
    group = {} if os.name == "nt" else {"start_new_session": True}
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=env, **group) as p:
            try:
                p.wait(seconds)
            except BaseException:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
                else:
                    with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS는 막 끝난 프로세스에 PermissionError를 낸다
                        os.killpg(p.pid, signal.SIGKILL)
                p.kill()
                raise
        texts = []
        for f in (out, err):
            f.seek(0)
            texts.append(f.read().decode("utf-8", "replace").replace("\r\n", "\n"))
    return subprocess.CompletedProcess(args, p.returncode, *texts)


def run_git(root, *args, check=True):
    """사람의 입력, 기기의 git 훅, 서명 창을 기다리지 않는다."""
    env = {k: v for k, v in os.environ.items() if k not in GIT_LOCATION}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if args[0] in ("fetch", "push") and not {"GIT_SSH_COMMAND", "GIT_SSH"} & set(env):
        if run_git(root, "config", "core.sshCommand", check=False).returncode:  # 사용자가 정한 ssh가 있으면 그대로 쓴다
            env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"
    try:
        r = run_tree(["git", "-C", str(root), "-c", "core.quotepath=off", "-c", "core.autocrlf=false",
                      "-c", "core.hooksPath=.git/agent-harness-no-hooks", "-c", "commit.gpgsign=false", *args],
                     env, GIT_SECONDS)
    except subprocess.TimeoutExpired:
        raise HarnessError(f"git {args[0]}이 {GIT_SECONDS}초 안에 끝나지 않았습니다.") from None
    except FileNotFoundError:
        raise HarnessError("git을 찾을 수 없습니다.") from None
    if check and r.returncode:
        raise HarnessError(f"git {args[0]} 실패: {r.stderr.strip() or r.stdout.strip()}")
    return r


@contextlib.contextmanager
def file_lock(path, seconds=LOCK_SECONDS):
    """운영체제 잠금. 프로세스가 죽으면 저절로 풀린다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        deadline = time.monotonic() + seconds
        while not _try_lock(f):
            if time.monotonic() > deadline:
                raise HarnessError(f"다른 명령이 {seconds}초 넘게 상태를 쓰고 있습니다. 끝난 뒤 다시 실행하세요.")
            time.sleep(0.02)
        try:
            yield
        finally:
            _unlock(f)


if os.name == "nt":
    import msvcrt

    def _try_lock(f):
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False

    def _unlock(f):
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(f):
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    def _unlock(f):
        fcntl.flock(f, fcntl.LOCK_UN)


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def retry(action):
    """Windows는 다른 프로세스가 파일을 쥔 짧은 순간에 PermissionError를 낸다."""
    for attempt in range(50):
        try:
            return action()
        except PermissionError:
            if os.name != "nt" or attempt == 49:
                raise
            time.sleep(0.02)


def read_json(path):
    try:
        data = json.loads(retry(lambda: path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except ValueError as e:
        raise HarnessError(f"JSON을 읽을 수 없습니다: {path.name}: {e}") from None
    schema = data.get("schema") if isinstance(data, dict) else None
    if schema != SCHEMA:
        raise HarnessError(f"모르는 형식 번호입니다: {path.name}: {schema}. 하네스 버전을 확인하세요.")
    return data


def write_json(path, data):
    write_text(path, dump(data))


def write_text(path, text):
    """임시 파일에 다 쓴 뒤 바꿔 끼운다. 중간에 꺼지면 예전 파일이 남는다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    retry(lambda: os.replace(tmp, path))


class Transaction:
    def __init__(self, store):
        self.store = store
        self.changes = {}

    def read(self, rel):
        if rel in self.changes:
            return json.loads(dump(self.changes[rel]))
        return self.store.read(rel)

    def write(self, rel, data):
        if data.get("schema") != SCHEMA:
            raise HarnessError(f"형식 번호가 없습니다: {rel}")
        self.store.read(rel)  # 모르는 형식의 파일은 덮어쓰지 않는다
        self.changes[rel] = data


class Store:
    def __init__(self, root):
        self.root = Path(root)
        if not (self.root / ".git").exists() or read_json(self.root / MARKER) is None:
            raise HarnessError("상태 폴더가 준비되지 않았습니다. harness init --state-dir <경로>를 실행하세요.")
        git_dir = run_git(self.root, "rev-parse", "--absolute-git-dir").stdout.strip()
        self.git_dir = Path(git_dir)
        self.lock_path = self.git_dir / "agent-harness.lock"
        self.journal = self.git_dir / "agent-harness-journal.json"
        self.merging = self.git_dir / "agent-harness-merging"

    @classmethod
    def create(cls, root):
        """빈 폴더나 빈 git 레포를 상태 폴더로 만든다. 이미 상태 폴더면 그대로 쓴다."""
        root = Path(root)
        if (root / ".git").exists() and (root / MARKER).exists():
            store = cls(root)
            store._first_commit()
            return store
        own = {".git", ATTRIBUTES, f".{MARKER}.tmp"}
        if root.exists() and any(p.name not in own for p in root.iterdir()):
            raise HarnessError("다른 파일이 있는 폴더는 상태 폴더로 쓸 수 없습니다. 빈 폴더나 빈 레포를 고르세요.")
        if not (root / ".git").exists():
            parent = next(p for p in [root, *root.parents] if p.exists())
            if run_git(parent, "rev-parse", "--show-toplevel", check=False).returncode == 0:
                raise HarnessError("다른 git 레포 안에는 상태 폴더를 만들 수 없습니다.")
            root.mkdir(parents=True, exist_ok=True)
            run_git(root, "init", "-q", "-b", "main")
        write_json(root / MARKER, {"schema": SCHEMA, "kind": "agent-harness-state"})
        store = cls(root)
        store._first_commit()
        return store

    def _first_commit(self):
        """줄바꿈을 바꾸지 않는 설정까지 함께 커밋한다. 기기의 git 설정이 달라도 내용이 같아야 한다."""
        with self.lock():
            if run_git(self.root, "ls-files", MARKER, ATTRIBUTES).stdout.split() == [ATTRIBUTES, MARKER]:
                if run_git(self.root, "rev-parse", "-q", "--verify", "HEAD", check=False).returncode == 0:
                    return
            (self.root / ATTRIBUTES).write_text("* -text\n", encoding="utf-8", newline="\n")
            self._commit("chore: 상태 폴더 만들기", [MARKER, ATTRIBUTES])

    def lock(self):
        return file_lock(self.lock_path)

    def path(self, rel):
        parts = PurePosixPath(rel).parts
        if len(parts) < 2 or parts[0] != "projects" or ".." in parts or "\\" in rel:
            raise HarnessError(f"상태 폴더 밖의 경로입니다: {rel}")
        return self.root.joinpath(*parts)

    def read(self, rel):
        return read_json(self.path(rel))

    def files(self, pattern):
        """projects/ 아래에서 모양이 맞는 상태 파일 경로. 예: */project.json"""
        base = self.root / "projects"
        return sorted(p.relative_to(self.root).as_posix() for p in base.glob(pattern) if not p.name.startswith("."))

    @contextlib.contextmanager
    def transaction(self, message):
        with self.lock():
            self._recover()
            tx = Transaction(self)
            yield tx
            changed = {rel: data for rel, data in tx.changes.items() if self.read(rel) != data}
            if changed:
                write_json(self.journal, {"schema": SCHEMA, "message": message, "files": changed})
                self._apply(message, changed)

    def _apply(self, message, files):
        """바꿀 내용을 먼저 저널에 적었으므로 중간에 꺼져도 다음 명령이 끝까지 적용한다."""
        for rel, data in files.items():
            write_json(self.path(rel), data)
        self._commit(message, list(files))
        self.journal.unlink()

    def _commit(self, message, files):
        try:
            run_git(self.root, "add", "--", *files)
            if run_git(self.root, "diff", "--cached", "--quiet", "--", *files, check=False).returncode:
                run_git(self.root, "commit", "-q", "-m", message, "--", *files)
        except HarnessError as e:
            raise HarnessError(f"파일은 저장했지만 커밋하지 못했습니다. 원인을 없애면 다음 명령이 이어서 커밋합니다.\n{e}") from None

    def _recover(self):
        """꺼진 명령이 하던 일을 마무리한다. 잠금 안에서만 부른다."""
        if self.merging.exists():
            # 합치기 전에 모두 커밋했으므로 되돌려도 잃는 것이 없다. MERGE_HEAD는 파일을 다 바꾼 뒤에 생겨 믿을 수 없다
            run_git(self.root, "reset", "-q", "--hard", "HEAD")
            if target := self.merging.read_text(encoding="utf-8"):
                for rel in self._changed("HEAD", target, "--diff-filter=A"):  # 받다 만 새 파일은 reset이 지우지 않는다
                    (self.root / rel).unlink(missing_ok=True)
            self.merging.unlink()
        elif (self.git_dir / "MERGE_HEAD").exists():
            raise HarnessError("상태 폴더에서 직접 시작한 git merge가 있습니다. 끝내거나 취소한 뒤 다시 실행하세요.")
        for tmp in (self.root / "projects").glob("**/.*.json.tmp"):
            tmp.unlink()
        if left := read_json(self.journal):
            self._apply(f"recover: {left['message']}", left["files"])

    def trouble(self):
        """사람이 알아야 할 문제. 없으면 빈 글이다."""
        if (self.git_dir / "index.lock").exists():
            return "git 잠금 파일이 남아 있습니다. 실행 중인 git이 없으면 상태 폴더의 .git/index.lock을 지우세요."
        if self.journal.exists() or self.merging.exists():
            return "끝나지 않은 저장이 있습니다. 다음 저장이나 harness sync 때 이어서 합니다."
        if self._edited():
            return "직접 고친 상태 파일이 있습니다. 상태는 harness 명령으로만 바꾸세요."
        return ""

    def _edited(self):
        return run_git(self.root, "status", "--porcelain", "-uno").stdout.strip()

    def remote(self):
        return run_git(self.root, "remote", "get-url", "origin", check=False).stdout.strip()

    def sync(self, resolve=None):
        """원격과 맞춘다. 네트워크를 기다리는 동안에는 잠그지 않는다."""
        resolve = dict(resolve or {})
        if not self.remote():
            raise Refused("상태 폴더에 origin 원격이 없습니다.")
        branch = run_git(self.root, "symbolic-ref", "--short", "HEAD").stdout.strip()
        upstream = f"refs/remotes/origin/{branch}"
        run_git(self.root, "fetch", "-q", "origin")
        with self.lock():
            self._recover()
            exists = run_git(self.root, "rev-parse", "-q", "--verify", upstream, check=False).returncode == 0
            merged = self._merge(upstream, resolve) if exists else False
            if resolve and not merged:
                raise HarnessError("충돌하지 않은 파일은 고를 수 없습니다. harness sync를 먼저 실행하세요.")
        run_git(self.root, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")

    def _merge(self, upstream, resolve):
        """양쪽에서 바꾼 파일은 줄이 달라도 자동으로 섞지 않는다. 섞인 상태는 어느 쪽에도 없던 상태다."""
        if run_git(self.root, "merge-base", "--is-ancestor", upstream, "HEAD", check=False).returncode == 0:
            return False
        base = run_git(self.root, "merge-base", "HEAD", upstream, check=False).stdout.strip()
        if not base:
            raise HarnessError("원격의 상태 레포와 시작점이 다릅니다. 원격을 새로 복제해서 쓰세요.")
        both = self._changed(base, "HEAD") & self._changed(base, upstream) & self._changed("HEAD", upstream)
        if set(resolve) - both:
            raise HarnessError("충돌하지 않은 파일입니다: " + ", ".join(sorted(set(resolve) - both)))
        if both - set(resolve):
            raise Conflict(sorted(both - set(resolve)))
        if self._edited():
            raise HarnessError("직접 고친 상태 파일이 있어 합치지 않았습니다. 상태 폴더에서 git status로 확인하세요.")
        # 되돌릴 때 새 파일을 지우므로, 사용자가 둔 파일과 겹치면 시작하지 않는다
        if mine := [f for f in self._changed("HEAD", upstream, "--diff-filter=A") if (self.root / f).exists()]:
            raise HarnessError("git에 없는 파일이 원격의 파일과 겹쳐 합치지 않았습니다. 다른 곳으로 옮기세요: " + ", ".join(sorted(mine)))
        self.merging.write_text(run_git(self.root, "rev-parse", upstream).stdout.strip(), encoding="utf-8")
        try:
            if run_git(self.root, "merge-base", "--is-ancestor", "HEAD", upstream, check=False).returncode == 0:
                run_git(self.root, "merge", "-q", "--ff-only", upstream)
                self.merging.unlink()
                return True
            # 충돌 표시가 남을 수 있어도 아래에서 파일마다 고른 쪽으로 덮는다.
            r = run_git(self.root, "merge", "-q", "--no-commit", "--no-ff", upstream, check=False)
            for rel, side in resolve.items():
                run_git(self.root, "checkout", "HEAD" if side == "local" else upstream, "--", rel)
            if r.returncode and run_git(self.root, "ls-files", "-u").stdout:
                raise HarnessError(f"상태를 합치지 못했습니다: {r.stderr.strip()}")
            run_git(self.root, "commit", "-q", "-m", "sync: 원격 상태 합치기")
        except HarnessError:
            self._recover()
            raise
        self.merging.unlink()
        return True

    def _changed(self, old, new, *options):
        out = run_git(self.root, "diff", "--name-only", "--no-renames", "-z", *options, old, new).stdout
        return {f for f in out.split("\0") if f}
