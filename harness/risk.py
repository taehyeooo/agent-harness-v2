"""바뀐 파일로 위험 점수를 계산한다. 점수를 밖에서 넣는 길은 없다."""
import json
import re
from fnmatch import fnmatchcase
from functools import cache
from importlib import resources
from pathlib import PurePosixPath

from harness import github
from harness.store import HarnessError

GRADES = ("green", "orange", "red")
MARKS = {"green": "🟢", "orange": "🟠", "red": "🔴"}


def worst(*grades):
    return max((g for g in grades if g), key=GRADES.index, default="green")


@cache
def rules():
    return json.loads(resources.files("harness").joinpath("risk.json").read_text(encoding="utf-8"))


def matches(path, patterns, exact=False):
    """`/`로 끝나면 폴더이고, `/`로 시작하면 레포 맨 위에 있는 것만이다. `/`가 없으면 파일 이름, 나머지는 전체 경로로 비교한다. 대소문자는
    구분하지 않는다. exact면 구분한다. Contest.java는 *Test.java가 아니다."""
    same = str if exact else str.casefold
    path = same(path)
    name = path.rsplit("/", 1)[-1]
    for p in map(same, patterns):
        if p.endswith("/"):
            if f"/{path}".startswith(p) if p.startswith("/") else f"/{p}" in f"/{path}":
                return True
        elif fnmatchcase(path if "/" in p else name, p):
            return True
    return False


def words(path):
    """경로를 낱말로 나눈다. PaymentService는 payment와 service다. author는 auth가 아니다."""
    return {w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", path)}


def inside(path, folder):
    path, folder = (PurePosixPath(p.casefold()).parts for p in (path, folder))
    return path[:len(folder)] == folder


def names(file):
    return [n for n in (file["filename"], file.get("previous_filename")) if n]


def is_test(path):
    return matches(path, rules()["tests"], exact=True)


def runs_by_name(path):
    """이름 때문에 테스트로 실행되는 파일. tests/ 안의 도우미 파일은 아니다."""
    return matches(path, [p for p in rules()["tests"] if not p.endswith("/")], exact=True)


def lost_test(file):
    """이름을 바꿔 더는 실행되지 않는 테스트."""
    old, new = file.get("previous_filename"), file["filename"]
    if not old or not is_test(old):
        return False
    return not is_test(new) or (runs_by_name(old) and not runs_by_name(new) and not matches(new, ["__tests__/"]))


def kind_of(path, sensitive):
    gate, agent, secret, settings, code, light = rules()["kinds"]
    if matches(path, gate["match"]):
        return gate
    if matches(path, agent["match"]):
        return agent
    if matches(path, secret["match"]) or any(inside(path, s) for s in sensitive):
        return secret
    if matches(path, settings["match"]):
        return settings
    if is_test(path) or matches(path, rules()["documents"]):
        return light
    if matches(path, secret["also"]) or words(path) & set(secret["words"]):
        return secret
    return code


def score(files, sensitive=()):
    """{"score", "grade", "reasons": [[점수, 이유]]}"""
    if not files:
        raise HarnessError("바뀐 파일이 없습니다.")
    r = rules()
    rows = [(kind_of(n, sensitive), n) for f in files for n in names(f)]
    kind, path = max(rows, key=lambda row: row[0]["score"])
    more = sum(k is kind for k, _ in rows) - 1
    reasons = [[kind["score"], f"{kind['name']}: {path}" + (f" 외 {more}개" if more else "")]]
    lines = sum(f["additions"] + f["deletions"] for f in files if not matches(f["filename"], r["generated"]))
    deleted = sum(f["deletions"] for f in files if is_test(names(f)[-1]))
    for key, value, text in (("lines", lines, "바뀐 줄 {}줄"), ("files", len(files), "바뀐 파일 {}개"),
                             ("deleted_test_lines", deleted, "지운 테스트 {}줄")):
        limit, points = r["extras"][key]
        if value > limit:
            reasons.append([points, text.format(value)])
    lost = [f["previous_filename"] for f in files if lost_test(f)]
    if lost and deleted <= r["extras"]["deleted_test_lines"][0]:
        reasons.append([r["extras"]["deleted_test_lines"][1], f"테스트가 아닌 이름으로 바꿈: {lost[0]}"])
    total = min(100, sum(p for p, _ in reasons))
    grade = next((g for g in ("red", "orange") if total >= r["grades"][g]), "green")
    return {"score": total, "grade": grade, "reasons": reasons}


def paths(files):
    """바뀐 파일 이름. 옮긴 파일은 예전 이름도 넣는다."""
    return sorted({n for f in files for n in names(f)})


def outside(files, owned):
    """맡은 경로 밖에서 바뀐 파일."""
    return sorted({n for f in files for n in names(f) if not any(inside(n, o) for o in owned)})


def label_grade(labels):
    """서비스 레포 Actions가 붙인 등급. 모르는 등급은 가장 높게 본다."""
    found = [n["name"] for n in labels if n["name"].startswith("risk:")]
    return worst(*(rules()["labels"].get(n, "red") for n in found)) if found else None


def judge(project, task, files, info):
    """검증 결과와 합치기 전의 판정 재료. 보고서 작업은 위험도를 매기지 않는다."""
    if task["kind"] == "report":
        return None
    return {"risk": score(files, project["sensitive_paths"]), "outside": outside(files, task["owned_paths"]),
            "actions_grade": label_grade(info["labels"])}


def look(project, task):
    """(파일 목록, PR 정보). 파일을 먼저 읽어야, 그사이 올라온 커밋을 PR head에서 알아챌 수 있다."""
    files = github.pull_files(project["repo"], task["pr"])
    return files, github.pull_request(project["repo"], task["pr"])


def text(found):
    r = found["risk"]
    lines = [f"위험 점수 {r['score']} {MARKS[r['grade']]}", *(f"  +{p} {why}" for p, why in r["reasons"])]
    if found["outside"]:
        lines.append(f"맡은 경로 밖 {MARKS['orange']}: {', '.join(found['outside'])}")
    if found["actions_grade"]:
        lines.append(f"Actions 등급 {MARKS[found['actions_grade']]}")
    return "\n".join(lines)
