"""작업 파일로 지시문을 만든다."""
from importlib import resources

COMMON = "common.md"


def template(name):
    return resources.files("harness").joinpath("templates", name).read_text(encoding="utf-8")


def bullets(items):
    return "\n".join(f"- {i}" for i in items) or "- 없음"


def table(head, rows):
    def cell(text):
        return str(text).replace("|", "\\|").replace("\n", " ")
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return "\n".join(lines + ["| " + " | ".join(map(cell, r)) + " |" for r in rows])


def findings(rows):
    return table(("심각도", "위치", "문제", "상황"), [(f["severity"], f["location"], f["summary"], f["scenario"]) for f in rows])


def problems(review):
    """검증 결과에서 실패한 검사와 지적."""
    failed = [(c["id"], c["evidence"]) for c in review["checks"] if c["result"] == "fail"]
    return ([table(("번호", "실패한 근거"), failed)] if failed else []) + ([findings(review["findings"])] if review["findings"] else [])


def fill(name, **values):
    """틀의 {{이름}}을 한 번만 바꾼다. 값 속의 {{이름}}은 건드리지 않는다."""
    text, out = template(name), []
    while "{{" in text:
        before, _, rest = text.partition("{{")
        key, _, text = rest.partition("}}")
        out += [before, str(values[key])]
    return "".join(out) + text


def measures(task):
    return table(("번호", "명령이나 방법", "목표"), [(m["id"], m["command"], m["target"]) for m in task["measures"]])


def scenarios(task):
    if not task["scenarios"]:
        return f"없음. {task['no_scenario_reason']}"
    return table(("번호", "종류", "상황", "정상 결과"), [(s["id"], s["kind"], s["do"], s["expect"]) for s in task["scenarios"]])


def context(settled, continued, rules=()):
    """새 워커가 알아야 할 지난 일."""
    parts = []
    if continued:
        parts.append("## 이어받는 작업\n앞선 워커의 일을 이어받는다. 브랜치에 있는 커밋과 변경을 먼저 읽고, 맞는 것은 살려서 이어 간다.")
    if settled:
        parts.append("## 정해진 결정\n" + "\n\n".join(settled))
    if rules:
        parts.append("## 지난 일에서 배운 규칙\n" + bullets(rules))
    return "".join(p + "\n\n" for p in parts)


def implement(project, task, settled=(), continued=False, rules=()):
    report = task["kind"] == "report"
    return fill("implement.md" if not report else "report.md",
                title=task["title"], goal=task["goal"], paths=", ".join(f"`{p}`" for p in task["owned_paths"]) or "없음",
                constraints=bullets(task["constraints"]), measures=measures(task), scenarios=scenarios(task),
                context=context(settled, continued, rules), references=bullets(task["references"]), branch=task["branch"], base=project["base_branch"],
                common=template(COMMON))
