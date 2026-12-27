"""프로젝트 등록과 조회."""
import re
from pathlib import PurePosixPath

from harness.store import HarnessError, Refused, SCHEMA

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{1,38}")
REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
DEFAULTS = {"base_branch": "main", "test_command": None, "docs": [], "sensitive_paths": [],
            "deploy_commands": [], "paid_commands": []}


def rel(slug):
    if not SLUG.fullmatch(slug):
        raise HarnessError("프로젝트 이름은 소문자, 숫자, 하이픈으로 2자에서 39자까지 씁니다.")
    return f"projects/{slug}/project.json"


def clean_path(text):
    p = PurePosixPath(text)
    if p.is_absolute() or ".." in p.parts or re.search(r"[\\*?:]", text):
        raise HarnessError(f"경로는 레포 안의 폴더나 파일로 적습니다: {text}")
    return p.as_posix() + ("/" if text.endswith("/") else "")


def _check(fields):
    if "sensitive_paths" in fields:
        fields["sensitive_paths"] = [clean_path(p) for p in fields["sensitive_paths"]]
    if not REPO.fullmatch(fields.get("repo", "o/r")):
        raise HarnessError("레포는 owner/name 모양으로 적습니다.")
    _check_commands(fields)


def _check_commands(fields):
    from harness import guard
    for text in [*fields.get("deploy_commands", []), *fields.get("paid_commands", [])]:
        if len(guard.registered(text)) != 1:
            raise HarnessError(f"배포와 유료 명령은 하나씩 적습니다. 여러 명령을 이으면 견줄 수 없습니다: {text}")


def add(store, slug, **fields):
    _check(fields)
    path = rel(slug)
    with store.transaction(f"project: {slug} 등록") as tx:
        if tx.read(path):
            raise Refused(f"이미 있는 프로젝트입니다: {slug}")
        tx.write(path, {"schema": SCHEMA, "slug": slug, **DEFAULTS, **fields})


def update(store, slug, **fields):
    _check(fields)
    path = rel(slug)
    with store.transaction(f"project: {slug} 설정 변경") as tx:
        tx.write(path, {**require(tx.read(path), slug), **fields})


def get(store, slug):
    return require(store.read(rel(slug)), slug)


def require(project, slug):
    if not project:
        raise Refused(f"없는 프로젝트입니다: {slug}")
    return project


def all_projects(store):
    return [store.read(f) for f in store.files("*/project.json")]
