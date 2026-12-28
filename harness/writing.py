"""커밋과 PR 글쓰기 검사. 대시 남발과 괄호 풀이를 찾는다.

git 훅: python -m harness.writing <메시지 파일>
CI: python -m harness.writing --range <시작>..<끝>, 또는 --env <환경 변수 이름>...
"""
import os
import re
import subprocess
import sys

MAX_DASHES = 1
# 검사하지 않는 부분: 코드, 링크 주소, 주소, 꼬리말
SKIP = [r"```.*?(```|\Z)", r"`[^`\n]*`", r"<!--.*?-->", r"(?<=\])\([^)\s]*\)", r"https?://\S+",
        r"(?m)^[A-Za-z-]+-[Bb]y: .*$", r"\A\w+\([^)\n]*\)!?(?=:)", r"\|\s*[-—–]\s*(?=\|)"]
RANGE = re.compile(r"\d\S{0,2}[–~-](?=\d)")
DASH = re.compile(r"[—–]|(?<=\S) -{1,2} (?=\S)|(?<=[가-힣])--(?=[가-힣])")
# 한글이 든 괄호, 또는 한글 뒤에 붙은 영어 괄호
GLOSS = re.compile(r"[\w)\]*`] ?[(（][^()（）\n]*[가-힣][^()（）\n]*[)）]|[가-힣`] ?[(（][A-Za-z][^()（）\n]*[)）]")


def problems(text):
    for pattern in SKIP:
        text = re.sub(pattern, "`", text, flags=re.S if pattern.startswith(("```", "<!--")) else 0)
    text = RANGE.sub("0", text)
    found = []
    dashes = len(DASH.findall(text))
    if dashes > MAX_DASHES:
        found.append(f"대시를 {dashes}번 썼습니다. 문장을 마침표로 끊으세요.")
    found += [f"괄호 풀이를 빼고 쉬운 말 하나로 쓰세요: {m.group().strip()}" for m in GLOSS.finditer(text)]
    return found


def clean_commit(text):
    """git이 커밋에 넣지 않는 부분을 뺀다. 주석 줄과 git commit -v가 붙인 diff다."""
    text = re.split(r"(?m)^# -+ >8 -+", text)[0]
    return "\n".join(line for line in text.splitlines() if not line.startswith("#"))


def sources(argv):
    if argv[:1] == ["--range"] and len(argv) == 2:
        out = subprocess.run(["git", "log", "--no-merges", "--format=%h%x00%B%x01", argv[1]],
                             check=True, capture_output=True, encoding="utf-8").stdout
        return [tuple(c.strip().split("\0", 1)) for c in out.split("\x01") if c.strip()]
    if argv[:1] == ["--env"] and len(argv) > 1:
        return [(name, os.environ.get(name, "")) for name in argv[1:]]
    if len(argv) == 1 and not argv[0].startswith("-"):
        with open(argv[0], encoding="utf-8") as f:
            return [("커밋 메시지", clean_commit(f.read()))]
    raise SystemExit(__doc__)


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    failed = False
    for name, text in sources(sys.argv[1:] if argv is None else argv):
        for p in problems(text):
            failed = True
            print(f"{name}: {p}", file=sys.stderr)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
