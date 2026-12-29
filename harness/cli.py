"""명령 해석과 출력. 종료 코드는 0 성공, 1 조건을 만족하지 못해 거절, 2 입력이나 실행 오류."""
import argparse
import json
import sys
from pathlib import Path

from harness import __version__, brief, checks, config, decisions, doctor, guard_hook, learn, merge, projects, report, runners, risk, tasks, tidy, verify
from harness.store import HarnessError, Refused, Store

MARKS = {"ok": "✅", "warn": "⚠️ ", "fail": "❌"}
PROJECT_FIELDS = ("repo", "base_branch", "test_command", "docs", "sensitive_paths", "deploy_commands", "paid_commands")
LIST_FIELDS = PROJECT_FIELDS[3:]


def print_json(data):
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_init(a):
    path = Path(a.state_dir).expanduser().resolve()
    with config.edit() as c:
        old = c["state_dir"]
        if old and Path(old) != path and not a.replace:
            raise Refused(f"이미 다른 상태 폴더를 쓰고 있습니다: {old}\n바꾸려면 --replace를 붙이세요.")
        Store.create(path)
        c["state_dir"] = str(path)
        if a.machine:
            c["machine"] = a.machine
    print(f"상태 폴더를 준비했습니다: {path}")


def cmd_doctor(a):
    rows = doctor.check_all()
    if a.json:
        print_json([{"name": n, "result": r, "detail": d} for n, r, d in rows])
    else:
        for name, result, detail in rows:
            print(f"{MARKS[result]} {name}: {detail}")
    return int(any(r == "fail" for _, r, _ in rows))


def project_fields(a):
    fields = {k: v for k in PROJECT_FIELDS if (v := getattr(a, k)) is not None}
    for value in fields.values():
        if not all(v.strip() for v in ([value] if isinstance(value, str) else value)):
            raise HarnessError("빈 값은 넣을 수 없습니다. 목록을 비우려면 --clear를 쓰세요.")
    clear = getattr(a, "clear", None) or []
    if both := set(fields) & set(clear):
        raise HarnessError(f"비우기와 새 값을 함께 쓸 수 없습니다. 새 값만 적으면 목록 전체가 바뀝니다: {', '.join(sorted(both))}")
    return {**fields, **{k: [] for k in clear}}


def set_local_path(slug, path):
    path = Path(path).expanduser().resolve()
    with config.edit() as c:
        c["local_paths"][slug] = str(path)


def check_local_path(a):
    if a.local_path is not None and not Path(a.local_path).expanduser().is_dir():
        raise HarnessError(f"없는 폴더입니다: {a.local_path}")


def cmd_project_add(a):
    store = config.open_store()
    check_local_path(a)
    projects.add(store, a.slug, **project_fields(a))
    if a.local_path is not None:
        set_local_path(a.slug, a.local_path)
    print(f"프로젝트를 등록했습니다: {a.slug}")


def cmd_project_set(a):
    store, fields = config.open_store(), project_fields(a)
    if not fields and a.local_path is None:
        raise HarnessError("바꿀 값을 하나 이상 적으세요.")
    check_local_path(a)
    projects.get(store, a.slug)
    if fields:
        projects.update(store, a.slug, **fields)
    if a.local_path is not None:
        set_local_path(a.slug, a.local_path)
    print(f"프로젝트를 고쳤습니다: {a.slug}")


def cmd_project_list(a):
    rows = projects.all_projects(config.open_store())
    if a.json:
        return print_json(rows)
    for p in rows:
        print(f"{p['slug']}  {p['repo']}  기준 브랜치 {p['base_branch']}")
    if not rows:
        print("등록한 프로젝트가 없습니다.")


def read_input(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise HarnessError(f"JSON 파일을 읽을 수 없습니다: {path}: {e}") from None


def get_runner():
    return runners.get(config.runner_name())


def print_notes(notes):
    for n in notes:
        print(f"참고: {n}")


def cmd_task_add(a):
    tid = tasks.add(config.open_store(), a.slug, read_input(a.file))
    print(f"작업을 등록했습니다: {tid}\n다음: harness task start {a.slug} {tid}")


def cmd_task_brief(a):
    store = config.open_store()
    print(brief.implement(projects.get(store, a.slug), tasks.get(store, a.slug, a.id), decisions.settled(store, a.slug, a.id),
                          rules=learn.approved(store, a.slug)))


def cmd_task_start(a):
    run = tasks.start(config.open_store(), a.slug, a.id, get_runner(), a.replace, a.gone)
    print(f"워커를 시작했습니다: {a.id} {run}")


def cmd_task_finish(a):
    tasks.finish(config.open_store(), a.slug, a.id, get_runner(), a.pr, a.gone)
    print(f"구현 완료를 기록했습니다: {a.id}")


def cmd_task_cancel(a):
    store, runner = config.open_store(), get_runner()
    task = tasks.get(store, a.slug, a.id)
    away = [r for r in tasks.open_runs(a.slug, task) if r["machine"] != config.machine()] if task["status"] not in tasks.CLOSED and a.reason.strip() else []
    if away:  # 다른 기기에서 도는 워커는 그 기기가 멈춘 것을 확인한 뒤에 그만둔다
        machines = sorted({r["machine"] for r in away})
        print(f"{', '.join(machines)} 기기의 워커를 멈춥니다.", flush=True)
        if notes := tidy.elsewhere(store, runner, machines, [a.slug], [a.slug, a.id, "--stop"], []):
            raise Refused("\n".join(["다른 기기의 워커를 멈추지 못해 그만두지 않았습니다.", *notes]))
    print_notes(tasks.cancel(store, a.slug, a.id, runner, a.reason, a.gone, stopped={r["id"] for r in away}))
    print(f"작업을 그만뒀습니다: {a.id}", flush=True)
    tidy_elsewhere(store, runner, a, "--keep-folder")


def tidy_elsewhere(store, runner, a, *more):
    """다른 기기에서 돈 워커의 터미널과 폴더도 정리한다."""
    if machines := tidy.others(tasks.get(store, a.slug, a.id)):
        print(f"{', '.join(machines)} 기기의 터미널을 정리합니다.", flush=True)
        cleaned = []
        print_notes(tidy.elsewhere(store, runner, machines, [a.slug], [a.slug, a.id, *more, *(["--gone"] if a.gone else [])], cleaned))
        print_cleaned(cleaned)


def print_cleaned(cleaned):
    for path in cleaned:
        print(f"정리했습니다: {path}")


def cmd_task_clean(a):
    if a.stale == bool(a.id):
        raise HarnessError("작업 번호와 --stale 중 하나를 적으세요.")
    if not a.stale and not a.slug:
        raise HarnessError("프로젝트와 작업 번호를 적으세요.")
    if a.stale and (a.gone or a.stop):
        raise HarnessError("--gone과 --stop은 작업 하나에만 씁니다. 작업 번호를 적으세요.")
    store, runner, cleaned = config.open_store(), get_runner(), []
    try:
        if a.stop:
            notes = tasks.halt(store, a.slug, a.id, runner)
        elif a.stale:
            notes = tidy.stale(store, runner, a.slug, cleaned, folders=not a.keep_folder)
        else:
            notes = tasks.clean(store, a.slug, a.id, runner, a.gone, folders=not a.keep_folder, cleaned=cleaned)
    except HarnessError as e:
        if not a.report:
            raise
        notes = [str(e)]
    if not a.here and not a.stop:
        found = [(s, t) for s, t in tasks.all_tasks(store) if t["status"] in tasks.CLOSED and a.slug in (None, s) and a.id in (None, t["id"])]
        args = [*filter(None, [a.slug, a.id]), *(["--stale"] if a.stale else []), *(["--keep-folder"] if a.keep_folder else []), *(["--gone"] if a.gone else [])]
        notes += tidy.elsewhere(store, runner, tidy.others(*(t for _, t in found)), sorted({s for s, _ in found}), args, cleaned)
    if a.report:
        print(tidy.report(notes, cleaned))
        return 0
    print_cleaned(cleaned)
    print_notes(notes)
    if not cleaned and not notes:
        print("정리할 것이 없습니다.")
    return int(bool(notes))


def cmd_task_resume(a):
    text = decisions.resume(config.open_store(), a.slug, a.id, get_runner())
    print(text or f"작업을 이어 갑니다: {a.id}")


def cmd_task_retry(a):
    text = tasks.deliver(config.open_store(), a.slug, a.id, get_runner())
    print(text or f"수정을 요청했습니다: {a.id}")


def cmd_task_merge(a):
    v, note = merge.merge(config.open_store(), a.slug, a.id, a.ticket)
    print(f"병합했습니다: {a.id} {risk.MARKS[v['grade']]} 커밋 {v['head'][:7]}\n{note}\n다음: harness task done {a.slug} {a.id}")


def cmd_task_done(a):
    store, runner, cleaned = config.open_store(), get_runner(), []
    status, notes = tasks.done(store, a.slug, a.id, runner, a.gone, cleaned)
    print_cleaned(cleaned)
    print_notes(notes)
    print({"done": f"작업을 마쳤습니다: {a.id}", "merged_unverified": f"검증 없이 병합된 작업입니다: {a.id}. 사후 검증을 권합니다.",
           "verifying": f"판정 뒤 커밋이 바뀌어 다시 검증해야 합니다. 다음: harness verify start {a.slug} {a.id}"}[status], flush=True)
    if status in tasks.CLOSED:
        tidy_elsewhere(store, runner, a)


def cmd_verify_start(a):
    run = verify.start(config.open_store(), a.slug, a.id, get_runner(), a.replace, a.gone, a.agent)
    print(f"검증을 시작했습니다: {a.id} {run}")


def cmd_verify_pr(a):
    tid, run = verify.pull_request(config.open_store(), a.slug, a.number, get_runner(), read_input(a.file) if a.file else None)
    print(f"PR #{a.number}의 검증을 시작했습니다: {tid} {run}\n워커가 끝나면 harness verify record {a.slug} {tid}")


def cmd_verify_record(a):
    store = config.open_store()
    task, notes = verify.record(store, a.slug, a.id, get_runner(), a.gone)
    print_notes(notes)
    print(verify.show(store, a.slug, a.id))
    print(f"\n다음: {next_step(store, a.slug, task)}")


def cmd_verify_show(a):
    store = config.open_store()
    print(verify.show(store, a.slug, a.id))
    if note := verify.freshness(projects.get(store, a.slug), tasks.get(store, a.slug, a.id))[1]:
        print(note)


def cmd_risk(a):
    store = config.open_store()
    project, task = projects.get(store, a.slug), tasks.get(store, a.slug, a.id)
    if not task["pr"]:
        raise Refused("PR이 있는 작업만 위험도를 계산합니다.")
    found = risk.judge(project, task, *risk.look(project, task))
    stale, note, _ = verify.freshness(project, task)
    if a.json:
        return print_json({**found, "verdict_stale": stale})
    print(risk.text(found))
    if note:
        print(note)


def cmd_guard(a):
    return guard_hook.run(sys.stdin.buffer, a.codex)


def cmd_guard_install(a):
    print_notes(guard_hook.install(a.slug))
    print(f"실행 전 검사를 켰습니다: {a.slug}\n끄려면 터미널에서 harness guard uninstall {a.slug}")


def cmd_guard_uninstall(a):
    if failed := guard_hook.uninstall(a.slug):
        print("검사를 껐지만 훅을 빼지 못한 폴더가 있습니다. 설정 파일에서 harness 훅을 직접 지워 주세요.\n" + "\n".join(failed))
        return 1
    print(f"실행 전 검사를 껐습니다: {a.slug}")


def cmd_guard_allow_merge(a):
    merge.allow(config.open_store(), a.slug, a.deploys)
    print(f"매니저의 병합을 켰습니다: {a.slug}\n검증을 통과한 PR만, 판정한 커밋 그대로 병합합니다. 🔴은 병합마다 확인 창을 띄웁니다."
          + (" 병합이 곧 운영 배포라서 병합마다 확인 창을 띄웁니다." if a.deploys else "") + "\n실행 전 검사의 훅이 있는 폴더에서 연 매니저 세션만 병합할 수 있습니다." + f"\n끄려면 harness guard block-merge {a.slug}")


def cmd_guard_block_merge(a):
    merge.block(a.slug)
    print(f"매니저의 병합을 껐습니다: {a.slug}")


def cmd_guard_stats(a):
    s = guard_hook.stats()
    if a.json:
        return print_json(s)
    if not s["total"]:
        print("기록이 없습니다.")
        return
    print(f"{s['since'][:10]}부터 도구 호출 {s['total']}번")
    for name, text in (("allow", "허용"), ("ask", "확인 요청"), ("deny", "막음"), ("pass", "도구에 맡김"), ("error", "검사 오류")):
        print(f"  {text} {s[name]}번 {s[name] / s['total']:.1%}")
    for rule, n in s["rules"].most_common():
        print(f"    {rule} {n}번")
    if merges := [f"{text} {s[name]}번" for name, text in (("merged", "성공"), ("failed", "실패"), ("unconfirmed", "확인 못 함")) if s[name]]:
        print(f"매니저의 병합: {', '.join(merges)}")


def cmd_decision_ask(a):
    store = config.open_store()
    did = decisions.ask(store, a.slug, read_input(a.file), a.task, get_runner() if a.task else None)
    print(report.decision(decisions.get(store, a.slug, did)))
    print(f"\n{did}의 답을 기다립니다. 기록은 harness decision answer {a.slug} {did} --answer <답>")


def cmd_decision_show(a):
    d = decisions.get(config.open_store(), a.slug, a.id)
    if a.json:
        return print_json(d)
    print(report.decision(d))


def cmd_learn_propose(a):
    lid = learn.propose(config.open_store(), a.slug, read_input(a.file))
    print(f"규칙 초안을 만들었습니다: {lid}\n사용자가 정하면 harness learn answer {a.slug} {lid} --answer approve")


def cmd_learn_answer(a):
    learn.answer(config.open_store(), a.slug, a.id, a.answer)
    print(f"기록했습니다: {a.id}" + (". 이제부터 지시문에 들어갑니다." if a.answer == "approve" else ""))


def cmd_learn_applied(a):
    learn.applied(config.open_store(), a.slug, a.id, a.pr)
    print(f"문서에 반영한 규칙으로 기록했습니다: {a.id}")


def cmd_learn_list(a):
    store = config.open_store()
    projects.get(store, a.slug)
    rows, new = learn.lessons(store, a.slug), learn.candidates(store, a.slug)
    if a.json:
        return print_json({"lessons": rows, "candidates": new})
    for r in rows:
        print(f"{r['id']}  {r['status']}  {r['rule']}")
    for r in new:
        print(f"초안 없음  {r['source']}  {r['task']}  {learn.CAUSES[r['cause']]}: {r['evidence']}")
    if new:
        print(f"다음: 규칙으로 남길 것이 있으면 harness learn propose {a.slug} --file <규칙.json>")
    elif not rows:
        print("배운 규칙이 없습니다.")


def cmd_report(a):
    print(report.project(config.open_store(), a.slug))


def cmd_check_run(a):
    rows = checks.run(config.open_store(), get_runner(), a.name)
    if a.json:
        print_json(rows)
    else:
        print("\n".join(r["text"] for r in rows) or "볼 것이 없습니다.")
    return int(bool(rows))


def cmd_decision_answer(a):
    print_notes(decisions.answer(config.open_store(), a.slug, a.id, a.answer, a.effect, get_runner()))
    print(f"답을 기록했습니다: {a.id}")
    store = config.open_store()
    if tid := decisions.get(store, a.slug, a.id)["task"]:
        task = tasks.get(store, a.slug, tid)
        if task.get("adopted") and (step := next_step(store, a.slug, task)):
            print(f"다음: {step}")


def cmd_decision_list(a):
    store = config.open_store()
    if a.slug:
        projects.get(store, a.slug)
    rows = [(s, d) for s, d in decisions.all_decisions(store, a.slug) if a.all or d["answer"] is None]
    if a.json:
        return print_json([{"project": s, **d} for s, d in rows])
    for s, d in rows:
        print(f"{s} {d['id']}  {d['problem']}  {'답: ' + d['answer'] if d['answer'] else '답 기다림'}")
    if not rows:
        print("기다리는 결정이 없습니다.")


NEXT = {"todo": "harness task start {0} {1}", "running": "끝나면 harness task finish {0} {1} --pr <번호>"}
WORKER = {"working": "일하는 중", "finished": "끝남", "failed": "실패", "unknown": "확인 못 함"}


def next_step(store, slug, t):
    if t["status"] == "blocked":
        d = decisions.get(store, slug, t["blocked_by"]["decision"])
        if d["answer"] is None:
            return f"결정 {d['id']}에 답하기: {d['problem']}"
        return f"harness task {'cancel' if d['effect'] == 'cancel' else 'resume'} {slug} {t['id']}"
    if t["status"] == "passed":
        if merge.mode(slug) and not merge.refusal(t):
            return f"harness task merge {slug} {t['id']}로 병합한 뒤 harness task done {slug} {t['id']}"
        what = "보고서를 사용자에게 전달한 뒤" if t["kind"] == "report" else "사용자가 병합한 뒤"
        return f"{what} harness task done {slug} {t['id']}"
    if t["status"] == "verifying":
        run = tasks.last_run(t, "verify")
        return f"harness verify {'record' if run and run['state'] == 'running' else 'start'} {slug} {t['id']}"
    if t["status"] == "running" and t.get("adopted"):
        if not t["request"]:  # 지적을 기각해 고칠 것이 없다
            return f"harness verify pr {slug} {t['pr']}"
        return f"harness task retry {slug} {t['id']}로 지적을 보고 고쳐 올린 뒤 harness verify pr {slug} {t['pr']}"
    if t["status"] == "running" and t["request"]:
        return f"harness task {'retry' if t['request']['kind'] == 'fix' else 'resume'} {slug} {t['id']}"
    if t["status"] == "running" and t["kind"] == "report":
        return f"끝나면 harness task finish {slug} {t['id']}"
    return NEXT.get(t["status"], "").format(slug, t["id"])


def worker_label(slug, t):
    run = next((r for r in reversed(t["runs"]) if r["state"] in tasks.LIVE), None)  # 되돌려 보내면 마지막 실행이 아닐 수 있다
    if t["status"] not in tasks.ACTIVE or not run:
        return ""
    if run["machine"] != config.machine():
        return f"워커: {run['machine']}에서 실행"
    return "워커: " + WORKER[tasks.worker_status(slug, t["id"], run, runners.get(run["runner"]))]


def cmd_status(a):
    store = config.open_store()
    rows = [projects.get(store, a.slug)] if a.slug else projects.all_projects(store)
    found = tasks.all_tasks(store, a.slug)
    if a.json:
        return print_json({"projects": rows, "tasks": [{"project": s, **t} for s, t in found]})
    for s, t in found:
        if t["status"] == "merged_unverified":
            print(f"⚠️  검증 없이 병합됨: {s} {t['id']} {t['title']}")
    for p in rows:
        print(f"{p['slug']}  {p['repo']}")
        if not p["test_command"]:
            print(f"  다음: 테스트 명령을 적으세요. harness project set {p['slug']} --test-command <명령>")
        for s, t in found:
            if s == p["slug"] and t["status"] not in tasks.CLOSED:
                print("  " + "  ".join(filter(None, (t["id"], t["status"], t["title"], worker_label(s, t), t["status"] == "passed" and verify.summary(t["verdict"])))))
                if step := next_step(store, s, t):
                    print(f"      다음: {step}")
    if not rows:
        print("등록한 프로젝트가 없습니다.\n다음: harness project add <이름> --repo <owner/name>")


def cmd_sync(a):
    if len(a.resolve) != len(a.use):
        raise HarnessError("--resolve와 --use는 짝을 맞춰 적으세요.")
    config.open_store().sync(dict(zip(a.resolve, a.use)))
    print("상태 폴더를 원격과 맞췄습니다.")


def build_parser():
    parser = argparse.ArgumentParser(prog="harness", description="AI 코딩 에이전트에게 맡긴 프로젝트와 작업의 상태를 관리한다.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="명령")

    def command(parent, name, fn, help, json_output=False):
        p = parent.add_parser(name, help=help, description=help)
        p.set_defaults(fn=fn)
        if json_output:
            p.add_argument("--json", action="store_true", help="JSON으로 출력")
        return p

    p = command(sub, "init", cmd_init, "사용자 설정과 상태 폴더를 준비한다")
    p.add_argument("--state-dir", required=True, metavar="경로")
    p.add_argument("--machine", metavar="이름", help="상태에 적을 기기 이름")
    p.add_argument("--replace", action="store_true", help="쓰던 상태 폴더를 다른 폴더로 바꾼다")

    command(sub, "doctor", cmd_doctor, "도구, 로그인, 상태 폴더를 점검한다", True)

    group = sub.add_parser("project", help="프로젝트를 등록하고 고친다").add_subparsers(dest="action", required=True, metavar="동작")
    for name, fn, text in (("add", cmd_project_add, "프로젝트를 등록한다"), ("set", cmd_project_set, "프로젝트 설정을 고친다")):
        p = command(group, name, fn, text)
        p.add_argument("slug", metavar="이름")
        p.add_argument("--repo", required=name == "add", metavar="owner/name")
        p.add_argument("--base-branch", metavar="브랜치")
        p.add_argument("--test-command", metavar="명령")
        p.add_argument("--local-path", metavar="경로", help="이 기기의 레포 위치. 상태 레포에는 저장하지 않는다")
        for flag, dest in (("--doc", "docs"), ("--sensitive-path", "sensitive_paths"),
                           ("--deploy-command", "deploy_commands"), ("--paid-command", "paid_commands")):
            p.add_argument(flag, dest=dest, action="append", metavar="값", help="여러 번 쓸 수 있다. 예전 목록을 바꾼다")
        if name == "set":
            p.add_argument("--clear", action="append", choices=LIST_FIELDS, help="목록을 비운다")
    command(group, "list", cmd_project_list, "프로젝트 목록을 보여 준다", True)

    group = sub.add_parser("task", help="작업을 등록하고 맡긴다").add_subparsers(dest="action", required=True, metavar="동작")

    def task_command(name, fn, text):
        p = command(group, name, fn, text)
        p.add_argument("slug", metavar="프로젝트")
        if name != "add":
            p.add_argument("id", metavar="작업")
        return p

    task_command("add", cmd_task_add, "작업을 등록한다").add_argument("--file", required=True, metavar="작업.json")
    task_command("brief", cmd_task_brief, "지시문을 미리 본다")
    p = task_command("start", cmd_task_start, "워커를 띄운다")
    p.add_argument("--replace", action="store_true", help="쓰던 워커를 멈추고 새 워커로 바꾼다")
    p.add_argument("--gone", action="store_true", help="예전 워커가 없다는 것을 직접 확인했다")
    p = task_command("finish", cmd_task_finish, "구현 완료를 기록한다")
    p.add_argument("--pr", type=int, metavar="번호")
    p.add_argument("--gone", action="store_true", help="워커가 끝났다는 것을 직접 확인했다")
    task_command("retry", cmd_task_retry, "검증에서 나온 문제를 같은 워커에 보낸다")
    p = task_command("merge", cmd_task_merge, "사용자가 켠 프로젝트에서, 검증이 판정한 커밋 그대로 병합하고 GitHub의 작업 브랜치를 지운다")
    p.add_argument("--ticket", help="실행 전 검사가 넣는 허가. 직접 적지 않는다")
    p = task_command("done", cmd_task_done, "병합된 커밋을 확인하고 마무리한다")
    p.add_argument("--gone", action="store_true", help="워커가 없다는 것을 직접 확인했다")
    p = task_command("cancel", cmd_task_cancel, "작업을 그만두고 정리한다")
    p.add_argument("--reason", required=True, metavar="이유")
    p.add_argument("--gone", action="store_true", help="워커가 없다는 것을 직접 확인했다")
    p = command(group, "clean", cmd_task_clean, "끝난 작업에 남은 터미널과 작업 폴더를 정리한다")
    p.add_argument("slug", nargs="?", metavar="프로젝트")
    p.add_argument("id", nargs="?", metavar="작업")
    p.add_argument("--stale", action="store_true", help="끝난 작업에 딸린 것을 모두 찾아 정리한다. 프로젝트를 적으면 그 프로젝트만이다")
    p.add_argument("--keep-folder", action="store_true", help="터미널만 닫고 폴더는 남긴다")
    p.add_argument("--here", action="store_true", help="이 기기만 정리한다")
    p.add_argument("--stop", action="store_true", help="아직 끝나지 않은 작업의 이 기기 세션만 멈춘다. 다른 기기의 task cancel이 부른다")
    p.add_argument("--report", action="store_true", help="다른 기기의 하네스가 읽을 모양으로 답한다")
    p.add_argument("--gone", action="store_true", help="워커가 없다는 것을 직접 확인했다")
    task_command("resume", cmd_task_resume, "답을 받은 작업을 이어 간다")

    group = sub.add_parser("verify", help="다른 세션으로 검증한다").add_subparsers(dest="action", required=True, metavar="동작")
    p = task_command("start", cmd_verify_start, "검증 워커를 띄운다")
    p.add_argument("--replace", action="store_true", help="하던 검증을 버리고 새로 시작한다")
    p.add_argument("--gone", action="store_true", help="예전 워커가 없다는 것을 직접 확인했다")
    p.add_argument("--agent", help="검증할 에이전트")
    p = command(group, "pr", cmd_verify_pr, "직접 연 세션이 올린 PR을 등록하고 검증한다. 고친 뒤 다시 부르면 이어서 검증한다")
    p.add_argument("slug", metavar="프로젝트")
    p.add_argument("number", type=int, metavar="PR번호")
    p.add_argument("--file", metavar="기준.json", help="목표와 재는 방법을 직접 정한다. 없으면 프로젝트의 테스트 명령을 쓴다")
    p = task_command("record", cmd_verify_record, "검증 결과를 검사하고 판정한다")
    p.add_argument("--gone", action="store_true", help="워커가 끝났다는 것을 직접 확인했다")
    task_command("show", cmd_verify_show, "검증 결과를 보여 준다")

    p = command(sub, "risk", cmd_risk, "바뀐 파일로 위험 점수를 계산해 보여 준다", True)
    p.add_argument("slug", metavar="프로젝트")
    p.add_argument("id", metavar="작업")

    top = command(sub, "guard", cmd_guard, "실행 전 검사. 하위 명령이 없으면 훅으로 동작한다")
    top.add_argument("--codex", action="store_true", help="Codex가 읽는 답으로 낸다")
    group = top.add_subparsers(dest="action", metavar="동작")
    for name, fn, text in (("install", cmd_guard_install, "프로젝트의 세션에 검사를 켠다"),
                           ("uninstall", cmd_guard_uninstall, "검사를 끈다")):
        command(group, name, fn, text).add_argument("slug", metavar="프로젝트")
    p = command(group, "allow-merge", cmd_guard_allow_merge, "매니저의 병합을 켠다. 사용자가 터미널에서 직접 한다")
    p.add_argument("slug", metavar="프로젝트")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--deploys", action="store_true", help="병합하면 운영에 배포되는 레포다. 병합마다 묻는다")
    how.add_argument("--no-deploys", action="store_true", help="병합해도 운영에 배포되지 않는 레포다")
    command(group, "block-merge", cmd_guard_block_merge, "매니저의 병합을 끈다").add_argument("slug", metavar="프로젝트")
    command(group, "stats", cmd_guard_stats, "확인 요청과 막은 횟수를 보여 준다", True)

    group = sub.add_parser("decision", help="사용자가 정할 일을 묻고 답을 기록한다").add_subparsers(dest="action", required=True, metavar="동작")
    p = command(group, "ask", cmd_decision_ask, "결정을 요청한다. 작업을 적으면 그 작업을 막는다")
    p.add_argument("slug", metavar="프로젝트")
    p.add_argument("--task", metavar="작업")
    p.add_argument("--file", required=True, metavar="결정.json")
    p = command(group, "answer", cmd_decision_answer, "사용자의 답을 기록한다")
    p.add_argument("slug", metavar="프로젝트")
    p.add_argument("id", metavar="결정")
    p.add_argument("--answer", required=True, metavar="답")
    p.add_argument("--effect", choices=decisions.EFFECTS, help="답이 작업에 주는 변화. 없으면 고른 선택지의 것을 쓴다")
    p = command(group, "list", cmd_decision_list, "기다리는 결정을 보여 준다", True)
    p.add_argument("slug", nargs="?", metavar="프로젝트")
    p.add_argument("--all", action="store_true", help="답한 것도 보여 준다")

    p = command(group, "show", cmd_decision_show, "결정 요청 형식으로 보여 준다", True)
    p.add_argument("slug", metavar="프로젝트")
    p.add_argument("id", metavar="결정")

    group = sub.add_parser("learn", help="지난 실수에서 규칙을 배운다").add_subparsers(dest="action", required=True, metavar="동작")
    p = command(group, "propose", cmd_learn_propose, "규칙 초안을 만든다")
    p.add_argument("slug", metavar="프로젝트")
    p.add_argument("--file", required=True, metavar="규칙.json")
    p = command(group, "answer", cmd_learn_answer, "사용자가 정한 것을 기록한다")
    p.add_argument("slug", metavar="프로젝트")
    p.add_argument("id", metavar="규칙")
    p.add_argument("--answer", required=True, choices=learn.ANSWERS)
    p = command(group, "applied", cmd_learn_applied, "레포 문서에 옮겨 적은 규칙으로 기록한다")
    p.add_argument("slug", metavar="프로젝트")
    p.add_argument("id", metavar="규칙")
    p.add_argument("--pr", type=int, required=True, metavar="번호")
    command(group, "list", cmd_learn_list, "규칙과 아직 초안이 없는 실패를 보여 준다", True).add_argument("slug", metavar="프로젝트")

    command(sub, "report", cmd_report, "한 일, 테스트 결과, 남은 일, 정할 것을 보고한다").add_argument("slug", metavar="프로젝트")

    group = sub.add_parser("check", help="예약 점검").add_subparsers(dest="action", required=True, metavar="동작")
    p = command(group, "run", cmd_check_run, "사람이 봐야 할 것을 찾는다. 있으면 종료 코드가 1이다", True)
    p.add_argument("name", nargs="?", choices=list(checks.CHECKS), help="하나만 할 때 이름. " + ", ".join(checks.CHECKS))

    p = command(sub, "status", cmd_status, "진행 상황과 다음 할 일을 보여 준다", True)
    p.add_argument("slug", nargs="?", metavar="이름")

    p = command(sub, "sync", cmd_sync, "상태 폴더를 원격과 맞춘다")
    p.add_argument("--resolve", action="append", default=[], metavar="파일", help="충돌한 파일. --use와 짝으로 쓴다")
    p.add_argument("--use", action="append", default=[], choices=("local", "remote"), help="남길 쪽")
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        args = build_parser().parse_args(argv)
        return args.fn(args) or 0
    except HarnessError as e:
        print(f"오류: {e}", file=sys.stderr)
        return e.code
    except OSError as e:
        print(f"오류: 파일을 다룰 수 없습니다: {e}", file=sys.stderr)
        return 2
