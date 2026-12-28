"""명령 해석과 출력. 종료 코드는 0 성공, 1 조건을 만족하지 못해 거절, 2 입력이나 실행 오류."""
import argparse
import json
import sys
from pathlib import Path

from harness import __version__, config, doctor, projects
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


def cmd_status(a):
    store = config.open_store()
    rows = [projects.get(store, a.slug)] if a.slug else projects.all_projects(store)
    if a.json:
        return print_json({"projects": rows})
    for p in rows:
        print(f"{p['slug']}  {p['repo']}")
        if not p["test_command"]:
            print(f"  다음: 테스트 명령을 적으세요. harness project set {p['slug']} --test-command <명령>")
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
