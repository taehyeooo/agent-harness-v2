import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

from harness import config, decisions, github, projects, tasks
from harness.runners.fake import FakeRunner
from harness.store import HarnessError, Refused
from tests.helpers import ROOT, TempCase, git


def spec(**changes):
    data = {
        "title": "중복 주문 막기", "goal": "같은 주문이 두 번 만들어지지 않는다",
        "constraints": ["API 응답 형식을 바꾸지 않는다"], "owned_paths": ["src/order/"],
        "measures": [{"command": "npm test", "target": "모두 통과"}], "references": ["Product.md"],
        "scenarios": [{"kind": "정상", "do": "한 번 누른다", "expect": "주문 1건"},
                      {"kind": "문제", "do": "다섯 번 누른다", "expect": "주문 1건"}],
    }
    data.update(changes)
    return {k: v for k, v in data.items() if v is not None}


class TaskCase(TempCase):
    def setUp(self):
        super().setUp()
        self.ok("init", "--state-dir", self.state, "--machine", "test-pc")
        self.repo = self.tmp / "sample"
        git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        (self.repo / "a.txt").write_text("a", encoding="utf-8")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-q", "-m", "first")
        self.ok("project", "add", "sample", "--repo", "owner/sample", "--local-path", self.repo)
        self.store = config.open_store()
        self.runner = FakeRunner()

    def add(self, **changes):
        return tasks.add(self.store, "sample", spec(**changes))

    def task(self, tid="T1"):
        return tasks.get(self.store, "sample", tid)

    def start(self, tid="T1", **kw):
        return tasks.start(self.store, "sample", tid, self.runner, **kw)

    def worker(self, tid="T1", role=None):
        run = [r for r in self.task(tid)["runs"] if role in (None, r["role"])][-1]["id"]
        return config.workers()[f"sample/{tid}/{run}"]

    def pr(self, tid="T1", **changes):
        """워커가 커밋하고 PR을 올린 것처럼 만든다."""
        path = self.worker(tid, "implement")["path"]
        (Path(path) / f"{tid}.txt").write_text(os.urandom(4).hex(), encoding="utf-8")
        git(path, "add", ".")
        git(path, "commit", "-q", "-m", "work")
        self.runner.set_status(self.worker(tid, "implement")["handle"], "finished")
        info = {"number": 12, "state": "OPEN", "headRefName": self.task(tid)["branch"], "baseRefName": "main",
                "headRefOid": git(path, "rev-parse", "HEAD"), "mergedAt": None}
        info.update(changes)
        return mock.patch.object(github, "pull_request", return_value=info)

    def finish(self, tid="T1", **changes):
        with self.pr(tid, **changes):
            tasks.finish(self.store, "sample", tid, self.runner, pr=12)


QUESTION = {"problem": "주문이 두 번 생긴다", "cause": "중복 요청을 막지 않는다", "impact": "하루 3건",
            "options": [{"title": "요청 키", "how": "키를 저장한다", "cost": "낮음", "risk": "green"},
                        {"title": "락", "how": "행을 잠근다", "cost": "중간", "risk": "orange", "why_not": "느려진다"}],
            "recommended": 1, "reasons": ["간단하다"], "after": "구현한다", "undo": "쉬움"}


class AddTest(TaskCase):
    def test_ids_are_given(self):
        self.assertEqual(self.add(), "T1")
        self.assertEqual(self.add(), "T2")
        t = self.task()
        self.assertEqual([m["id"] for m in t["measures"]], ["M1"])
        self.assertEqual([s["id"] for s in t["scenarios"]], ["S1", "S2"])
        self.assertEqual(t["status"], "todo")

    def test_bad_tasks_are_refused(self):
        cases = [dict(goal=None), dict(goal=" "), dict(measures=[]), dict(scenarios=[]), dict(owned_paths=[]),
                 dict(scenarios=[{"kind": "정상", "do": "a", "expect": "b"}]), dict(score=10), dict(risk="green"),
                 dict(owned_paths=["../x"]), dict(owned_paths=["/etc"]), dict(owned_paths=["src/*"]),
                 dict(owned_paths=["a\\b"]), dict(branch="main"), dict(branch="-x"), dict(branch="a..b"),
                 dict(agent="unknown"), dict(measures=[{"command": "x"}]), dict(goal=3), dict(owned_paths="src")]
        for case in cases:
            with self.subTest(case), self.assertRaises(HarnessError):
                self.add(**case)
        self.assertEqual(tasks.all_tasks(self.store), [])

    def test_agent_without_a_guard_gets_no_work(self):
        with self.assertRaises(Refused):
            self.add(agent="codex")
        self.add()
        with config.edit() as data:
            data["default_agent"] = "codex"
        with self.assertRaises(Refused):
            self.start()
        self.assertEqual((self.task()["status"], self.task()["runs"]), ("todo", []))

    def test_refused_agent_does_not_stop_the_old_worker(self):
        self.add()
        self.start()
        with config.edit() as data:
            data["default_agent"] = "codex"
        with self.assertRaises(Refused):
            self.start(replace=True)
        self.assertEqual(self.runner.status(self.worker()["handle"]), "working")

    def test_docs_task_can_skip_scenarios_with_reason(self):
        self.add(scenarios=[], no_scenario_reason="문서만 고친다")

    def test_folder_name_with_brackets_is_fine(self):
        self.add(owned_paths=["src/app/surveys/[id]/"])

    def test_report_task_needs_no_paths(self):
        self.add(kind="report", owned_paths=None)

    def test_brief_says_what_is_out_of_scope(self):
        self.add()
        text = self.ok("task", "brief", "sample", "T1")
        self.assertIn("맡은 일 때문에 생기거나 드러나는 문제는 맡은 경로 안에서 함께 고치고", text)
        self.assertIn("전부터 있던 문제는 고치지 않고", text)
        self.assertIn("그 문제 때문에 재는 방법을 채울 수 없으면 멈추고 묻는다", text)
        self.assertIn("고칠 파일이 겹치면 멈추고 알린다", text)
        self.assertIn("다른 PR의 브랜치 위에 쌓지 않는다. 그 PR의 코드가 필요하면 멈추고 묻는다", text)

    def test_brief_has_goal_not_steps(self):
        self.add()
        text = self.ok("task", "brief", "sample", "T1")
        for part in ("## 목표", "## 지켜야 할 조건", "## 재는 방법", "## 참고 문서", "M1", "S2", "src/order/", "병합하지 않는다"):
            self.assertIn(part, text)

    def test_cli_add_from_file(self):
        f = self.tmp / "t.json"
        f.write_text(json.dumps(spec()), encoding="utf-8")
        self.assertIn("T1", self.ok("task", "add", "sample", "--file", f))
        f.write_text("{", encoding="utf-8")
        self.assertEqual(self.cli("task", "add", "sample", "--file", f)[0], 2)


class StartTest(TaskCase):
    def test_start_records_run_and_worker(self):
        self.add()
        self.start()
        t, w = self.task(), self.worker()
        self.assertEqual((t["status"], t["runs"][0]["state"], t["runs"][0]["role"]), ("running", "running", "implement"))
        self.assertTrue((Path(w["path"]) / ".harness/brief.md").exists())
        self.assertEqual(git(w["path"], "status", "--porcelain"), "")
        self.assertEqual(git(w["path"], "branch", "--show-current"), t["branch"])
        self.assertNotIn(w["path"], json.dumps(t))

    def test_worker_folder_is_known_before_session_starts(self):
        self.add()
        seen = {}
        original = self.runner.start

        def start(path, *a, **kw):
            seen.update(path=path, known=[w["path"] for w in config.workers().values()])
            return original(path, *a, **kw)
        self.runner.start = start
        self.start()
        self.assertIn(seen["path"], seen["known"])

    def test_sixth_task_is_refused(self):
        for i in range(6):
            self.add(owned_paths=[f"src/m{i}/"])
        for i in range(5):
            self.start(f"T{i + 1}")
        with self.assertRaises(Refused):
            self.start("T6")
        self.assertEqual(self.task("T6")["status"], "todo")
        self.assertEqual(self.task("T6")["runs"], [])

    def test_overlapping_paths_are_refused(self):
        self.add(owned_paths=["src/order/"])
        self.start()
        for i, paths in enumerate((["src/order/create.ts"], ["src"], ["SRC/Order"], ["docs", "."])):
            self.add(owned_paths=paths)
            with self.subTest(paths), self.assertRaises(Refused):
                self.start(f"T{i + 2}")
        self.add(owned_paths=["src/order-history/"])
        self.start("T6")

    def test_parallel_starts_of_same_paths(self):
        self.add()
        self.add()
        env = {**os.environ, "AGENT_HARNESS_RUNNER": "fake"}
        procs = [subprocess.Popen([sys.executable, "-m", "harness", "task", "start", "sample", t], cwd=ROOT, env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for t in ("T1", "T2")]
        self.assertEqual(sorted(p.wait(60) for p in procs), [0, 1])

    def test_failed_start_returns_to_todo_and_can_retry(self):
        self.add()
        for point in ("prepare", "start"):
            with self.subTest(point), mock.patch.object(self.runner, point, side_effect=HarnessError("고장")):
                with self.assertRaises(HarnessError):
                    self.start()
            self.assertEqual(self.task()["status"], "todo")
            self.assertEqual(self.task()["runs"][-1]["state"], "failed")
        self.start()  # 남은 작업 폴더를 이어 쓴다
        self.assertEqual(self.task()["status"], "running")
        self.assertEqual(len(git(self.repo, "worktree", "list").splitlines()), 2)

    def test_crash_during_start_does_not_start_twice(self):
        self.add()
        with mock.patch.object(self.runner, "start", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.start()
        self.assertEqual(self.task()["runs"][-1]["state"], "starting")
        with self.assertRaises(Refused):
            self.start()
        self.start(replace=True)
        self.assertEqual([r["state"] for r in self.task()["runs"]], ["replaced", "running"])

    def test_replace_keeps_branch_and_stops_old_worker(self):
        self.add()
        self.start()
        old, branch = self.worker(), self.task()["branch"]
        self.start(replace=True)
        self.assertEqual(self.runner.status(old["handle"]), "failed")
        self.assertEqual((self.worker()["path"], self.task()["branch"]), (old["path"], branch))

    def test_replace_refuses_when_old_worker_may_be_alive(self):
        self.add()
        self.start()
        with mock.patch.object(self.runner, "stop", return_value=False):
            with self.assertRaises(Refused):
                self.start(replace=True)
            self.start(replace=True, gone=True)

    def test_run_of_other_machine_is_not_touched(self):
        self.add()
        self.start()
        with config.edit() as c:
            c["machine"] = "other-pc"
        with self.assertRaises(Refused):
            self.start(replace=True)
        with self.assertRaises(Refused):
            tasks.cancel(self.store, "sample", "T1", self.runner, "그만")

    def living(self):
        return [f.stem for f in self.runner._dir().glob("*.json") if self.runner.status(f.stem) == "working"]

    def test_error_after_session_started_leaves_one_worker(self):
        self.add()
        original = self.runner.start

        def start(*a):
            original(*a)
            raise HarnessError("시간 초과")
        with mock.patch.object(self.runner, "start", start), self.assertRaises(HarnessError):
            self.start()
        self.assertEqual((self.task()["status"], self.living()), ("todo", []))
        with mock.patch.object(self.runner, "start", start), mock.patch.object(self.runner, "stop", return_value=False):
            with self.assertRaises(HarnessError):
                self.start()
        self.assertEqual((self.task()["status"], self.task()["runs"][-1]["state"]), ("running", "starting"))
        self.start(replace=True)
        self.assertEqual(len(self.living()), 1)

    def test_replace_or_cancel_during_start(self):
        for tid, act in (("T1", lambda: self.start("T1", replace=True)),
                         ("T2", lambda: tasks.cancel(self.store, "sample", "T2", self.runner, "그만"))):
            self.add(owned_paths=[f"{tid}/"])
            original, before = self.runner.start, len(self.living())

            def start(*a):
                self.runner.start = original
                act()
                return original(*a)
            self.runner.start = start
            with self.subTest(tid), self.assertRaises(Refused):
                self.start(tid)
            self.assertEqual(len(self.living()) - before, 1 if tid == "T1" else 0)

    def during_prepare(self, action):
        """작업 폴더를 만든 직후에 다른 명령이 끼어든다."""
        self.add()
        real = self.runner.prepare

        def prepare(*args):
            self.runner.prepare = real
            self.folder = Path(real(*args))
            action()
            return str(self.folder)
        self.runner.prepare = prepare
        with self.assertRaises(HarnessError):
            self.start()

    def test_replaced_start_leaves_the_new_worker_alone(self):
        def replace():
            self.start(replace=True)
            self.brief = (self.folder / ".harness/brief.md").read_text(encoding="utf-8")
        self.during_prepare(replace)
        self.assertEqual(self.runner.status(self.worker()["handle"]), "working")
        self.assertEqual([r["state"] for r in self.task()["runs"]], ["replaced", "running"])
        self.assertEqual((self.folder / ".harness/brief.md").read_text(encoding="utf-8"), self.brief)

    def test_unknown_session_is_not_guessed_after_replace(self):
        self.add()
        real = self.runner.start

        def start(*args):
            self.runner.start = real
            self.start(replace=True)
            raise HarnessError("응답 없음")
        self.runner.start = start
        with self.assertRaisesRegex(Refused, "확인하지 못했습니다"):
            self.start()
        self.assertEqual(self.runner.status(self.worker()["handle"]), "working")

    def test_cancel_during_prepare_leaves_no_folder(self):
        self.during_prepare(lambda: tasks.cancel(self.store, "sample", "T1", self.runner, "그만"))
        self.assertFalse(self.folder.exists())
        self.assertEqual(config.workers(), {})

    def test_change_right_before_session_starts_nothing(self):
        self.add()
        real = tasks.write_local

        def write(*args):
            f = real(*args)
            tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
            return f
        with mock.patch.object(tasks, "write_local", write), mock.patch.object(self.runner, "start") as start:
            with self.assertRaises(HarnessError):
                self.start()
        start.assert_not_called()

    def test_replace_without_record_needs_gone(self):
        self.add()
        self.start()
        (config.config_dir() / "workers.json").unlink()
        with self.assertRaises(Refused):
            self.start(replace=True)
        self.start(replace=True, gone=True)

    def test_replace_after_folder_was_deleted(self):
        self.add()
        self.start()
        path = Path(self.worker()["path"])
        (path / "b.txt").write_text("b", encoding="utf-8")
        git(path, "add", ".")
        git(path, "commit", "-q", "-m", "work")
        shutil.rmtree(path)
        self.start(replace=True)
        self.assertTrue((Path(self.worker()["path"]) / "b.txt").exists())

    def test_replaced_worker_knows_it_continues(self):
        self.add()
        self.start()
        self.start(replace=True)
        self.assertIn("이어받는다", (Path(self.worker()["path"]) / ".harness/brief.md").read_text(encoding="utf-8"))

    def test_missing_local_path(self):
        projects.add(self.store, "other", repo="o/other")
        tasks.add(self.store, "other", spec())
        with self.assertRaises(HarnessError):
            tasks.start(self.store, "other", "T1", self.runner)
        self.assertEqual(tasks.get(self.store, "other", "T1")["status"], "todo")


class FinishTest(TaskCase):
    def setUp(self):
        super().setUp()
        self.add()
        self.start()

    def test_finish_records_head(self):
        self.finish()
        t = self.task()
        self.assertEqual((t["status"], t["pr"], len(t["head"])), ("verifying", 12, 40))
        self.assertEqual(t["runs"][-1]["state"], "finished")

    def test_wrong_pr_is_refused(self):
        for bad in ({"headRefName": "other"}, {"baseRefName": "develop"}, {"state": "CLOSED"}, {"headRefOid": "0" * 40}):
            with self.subTest(bad), self.assertRaises(Refused):
                self.finish(**bad)
        self.assertEqual(self.task()["status"], "running")

    def test_uncommitted_work_is_refused(self):
        with self.pr():
            (Path(self.worker()["path"]) / "left.txt").write_text("x", encoding="utf-8")
            with self.assertRaises(Refused):
                tasks.finish(self.store, "sample", "T1", self.runner, pr=12)

    def test_working_or_unknown_worker_is_refused(self):
        with self.pr():
            for status in ("working", "unknown"):
                self.runner.set_status(self.worker()["handle"], status)
                with self.subTest(status), self.assertRaises(Refused):
                    tasks.finish(self.store, "sample", "T1", self.runner, pr=12)
            tasks.finish(self.store, "sample", "T1", self.runner, pr=12, gone=True)

    def test_cancel_cleans_up(self):
        path = self.worker()["path"]
        tasks.cancel(self.store, "sample", "T1", self.runner, "필요 없어짐")
        self.assertEqual(self.task()["status"], "cancelled")
        self.assertTrue(Path(path).exists())  # 폴더는 사용자가 지우라고 할 때 지운다
        self.assertEqual(self.runner.status(self.worker()["handle"]), "failed")
        self.ok("task", "clean", "sample", "T1")
        self.assertFalse(Path(path).exists())
        self.assertEqual(config.workers(), {})

    def test_cancel_keeps_uncommitted_work(self):
        path = Path(self.worker()["path"])
        (path / "left.txt").write_text("x", encoding="utf-8")
        notes = tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        self.assertTrue((path / "left.txt").exists())
        self.assertTrue(any(str(path) in n for n in notes))

    def test_failed_worker_is_not_finished(self):
        with self.pr():
            self.runner.set_status(self.worker()["handle"], "failed")
            with self.assertRaises(Refused):
                tasks.finish(self.store, "sample", "T1", self.runner, pr=12)

    def test_decision_during_finish_keeps_task_blocked(self):
        with self.pr() as pull:
            info = pull.return_value

            def look(*a):
                decisions.ask(self.store, "sample", QUESTION, "T1", self.runner)
                return info
            pull.side_effect = look
            with self.assertRaises(Refused):
                tasks.finish(self.store, "sample", "T1", self.runner, pr=12)
        self.assertEqual(self.task()["status"], "blocked")

    def test_cancel_keeps_commits_that_are_only_here(self):
        path = Path(self.worker()["path"])
        with self.pr():
            pass
        tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        code, out, _ = self.cli("task", "clean", "sample", "T1")
        self.assertEqual(code, 1)
        self.assertIn("올리지 않은 커밋", out)
        self.assertTrue(path.exists())
        git(path, "reset", "-q", "--hard", "main")
        self.ok("task", "clean", "sample", "T1")
        self.assertFalse(path.exists())
        self.assertEqual(config.workers(), {})

    def test_cancel_after_failed_start_cleans_folder(self):
        self.add(owned_paths=["x/"])
        with mock.patch.object(self.runner, "start", side_effect=HarnessError("고장")), self.assertRaises(HarnessError):
            self.start("T2")
        path = Path(self.worker("T2")["path"])
        self.assertTrue(path.exists())
        tasks.cancel(self.store, "sample", "T2", self.runner, "그만")
        self.assertEqual(tasks.clean(self.store, "sample", "T2", self.runner), [])
        self.assertFalse(path.exists())

    def test_replaced_report_is_not_lost(self):
        tid = self.add(kind="report", owned_paths=None)
        self.start(tid)
        self.assertIn(f"harness task finish sample {tid}\n", self.ok("status") + "\n")
        folder = Path(self.worker(tid)["path"])
        (folder / ".harness/report.md").write_text("쓰던 보고서", encoding="utf-8")
        self.start(tid, replace=True)
        tasks.cancel(self.store, "sample", tid, self.runner, "그만")
        self.assertIn("보고서", tasks.clean(self.store, "sample", tid, self.runner)[0])
        self.assertTrue(folder.exists())

    def test_cancel_with_gone(self):
        with mock.patch.object(self.runner, "stop", return_value=False):
            self.ok("task", "cancel", "sample", "T1", "--reason", "그만", "--gone")
        self.assertEqual(self.task()["status"], "cancelled")

    def test_cancel_refused_when_worker_cannot_stop(self):
        with mock.patch.object(self.runner, "stop", return_value=False), self.assertRaises(Refused):
            tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        self.assertEqual(self.task()["status"], "running")


class ReportKindTest(TaskCase):
    def test_report_finishes_without_pr(self):
        self.add(kind="report", owned_paths=None)
        self.start()
        self.runner.set_status(self.worker()["handle"], "finished")
        with self.assertRaises(Refused):
            tasks.finish(self.store, "sample", "T1", self.runner)
        (Path(self.worker()["path"]) / ".harness/report.md").write_text("# 결과", encoding="utf-8")
        tasks.finish(self.store, "sample", "T1", self.runner)
        t = self.task()
        self.assertEqual(t["status"], "verifying")
        self.assertEqual(self.store.read(f"projects/sample/{t['report_file']}")["text"], "# 결과")

    def test_old_report_is_not_taken_from_new_worker(self):
        self.add(kind="report", owned_paths=None)
        self.start()
        report = Path(self.worker()["path"]) / ".harness/report.md"
        report.write_text("예전 결과", encoding="utf-8")
        self.start(replace=True)
        self.runner.set_status(self.worker()["handle"], "finished")
        with self.assertRaises(Refused):
            tasks.finish(self.store, "sample", "T1", self.runner)
        report.write_text("쓰던 보고서", encoding="utf-8")
        tasks.cancel(self.store, "sample", "T1", self.runner, "그만")
        notes = tasks.clean(self.store, "sample", "T1", self.runner)
        self.assertTrue(report.exists())
        self.assertTrue(any("보고서" in n for n in notes))
