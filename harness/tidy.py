"""끝난 작업에 딸린 터미널과 작업 폴더 정리. 다른 기기의 것은 그 기기의 하네스에 시킨다."""
import base64
import json
import re

from harness import config, projects, tasks
from harness.store import HarnessError

SAFE = re.compile(r"[\w.-]+")


def stale(store, runner, only=None, cleaned=None, folders=True):
    """이 기기에 남은 끝난 작업의 터미널과 폴더를 모두 정리한다. 그만둔 작업은 터미널만 닫는다."""
    notes = []
    for slug, task in tasks.all_tasks(store):
        if task["status"] not in tasks.CLOSED or only not in (None, slug):
            continue
        try:
            if tasks.open_runs(slug, task, here=True) or tasks.orphans(slug, task):
                notes += [f"{slug} {task['id']}: {n}" for n in tasks.clean(store, slug, task["id"], runner, folders=folders and task["status"] != "cancelled", cleaned=cleaned)]
        except HarnessError as e:
            notes.append(f"{slug} {task['id']}: {e}")
    return notes


def others(*found):
    """이 작업들의 워커가 돈 다른 기기."""
    return sorted({run["machine"] for task in found for run in task["runs"]} - {config.machine()})


def elsewhere(store, runner, machines, slugs, args, cleaned):
    """다른 기기에서 harness task clean을 부르고 안내를 모은다. 못 한 기기는 할 일을 적어 준다."""
    notes = []
    for machine in machines:
        try:
            if not all(map(SAFE.fullmatch, args)):
                raise HarnessError("다른 기기에 보낼 수 없는 이름입니다.")
            if store.remote():
                store.sync()  # 작업이 끝났다는 기록을 그 기기도 봐야 한다
            text = runner.remote(machine, [projects.get(store, s)["repo"] for s in slugs], ["harness sync", f"harness task clean {' '.join(args)} --here --report"])
            found = json.loads(base64.b64decode(re.search(r"HARNESS-REPORT:([\w+/=]+):", text)[1]))
        except (HarnessError, LookupError, TypeError, ValueError) as e:
            why = e if isinstance(e, HarnessError) else "그 기기의 하네스가 답하지 않았습니다. 버전이 오래됐을 수 있습니다."
            notes.append(f"{machine} 기기는 정리하지 못했습니다: {why} 그 기기에서 harness task clean {' '.join(args)}")
            continue
        notes += [f"[{machine}] {n}" for n in found["notes"]]
        cleaned += [f"[{machine}] {p}" for p in found["cleaned"]]
    return notes


def report(notes, cleaned):
    """터미널 화면에서 줄이 꺾여도 읽을 수 있는 모양."""
    return f"HARNESS-REPORT:{base64.b64encode(json.dumps({'notes': notes, 'cleaned': cleaned}).encode()).decode()}:"
