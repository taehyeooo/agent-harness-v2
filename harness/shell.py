"""셸 명령을 실행될 조각으로 나눈다. 안전을 증명하지 않고, 무엇을 부르는지만 읽는다."""
import re
from dataclasses import dataclass, field

QUOTED = "\ue000"  # 작은따옴표나 역슬래시로 글자가 된 $
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "time", "!", "{", "}", "(", ")", "coproc"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
WRAPPERS = {"sudo": "ugCDhpRrTt", "command": "", "exec": "a", "nohup": "", "nice": "n", "env": "uSC", "timeout": "ks", "stdbuf": "ioe",
            "xargs": "InPLsEd", "caffeinate": "tw", "builtin": ""}
ASSIGN = re.compile(r"[A-Za-z_]\w*\+?=")
DEPTH = 6


@dataclass
class Command:
    words: list = field(default_factory=list)
    env: list = field(default_factory=list)
    writes: list = field(default_factory=list)
    reads: list = field(default_factory=list)
    stdin: str = None

    @property
    def name(self):
        return self.words[0].rsplit("/", 1)[-1] if self.words else ""


def close(text, i, end):
    """text[i]부터 짝이 맞는 end의 위치. 따옴표 속은 건너뛴다."""
    depth, quote = 0, None
    while i < len(text):
        c = text[i]
        if c == "\\" and quote != "'":
            i += 1
        elif quote:
            quote = None if c == quote else quote
        elif c in "'\"":
            quote = c
        elif c == "(" and end == ")":
            depth += 1
        elif c == end:
            if not depth:
                return i
            depth -= 1
        i += 1
    return len(text)


class Reader:
    def __init__(self, text, depth):
        self.text, self.depth, self.i = text, depth, 0
        self.out, self.cmd, self.word, self.bare, self.redirect = [], Command(), None, True, None
        self.heredocs = []

    def add(self, s):
        self.word = (self.word or "") + s

    def nested(self, text):
        self.out += parse(text, self.depth + 1)

    def end_word(self):
        if self.word is None:
            return
        word, self.word = self.word, None
        kind, self.redirect = self.redirect, None
        if kind is None:
            self.cmd.words.append(word)
        elif kind == "<<<":
            self.cmd.stdin = word
        elif kind.startswith("<<"):
            self.heredocs.append((self.cmd, word, not self.bare, kind == "<<-"))
        elif not word.isdigit() and word != "-" or not kind.endswith("&"):
            (self.cmd.reads if kind[0] == "<" else self.cmd.writes).append(word)
        self.bare = True

    def end_command(self):
        self.end_word()
        self.redirect = None
        if self.cmd.words or self.cmd.writes or self.cmd.reads:
            self.out.append(self.cmd)
        self.cmd = Command()

    def substitution(self):
        """$( 나 백틱 안쪽을 명령으로 읽는다. 읽었으면 참."""
        t, i = self.text, self.i
        if t.startswith("$(", i):
            j = close(t, i + 2, ")")
            self.nested(t[i + 2:j])
        elif t[i] == "`":
            j = i + 1
            while j < len(t) and t[j] != "`":
                j += 2 if t[j] == "\\" else 1
            self.nested(t[i + 1:j].replace("\\`", "`"))
        else:
            return False
        self.add("\ue001")  # 실행해 봐야 아는 값
        self.i = j + 1
        return True

    def double_quoted(self):
        t = self.text
        self.i += 1
        self.add("")
        while self.i < len(t) and t[self.i] != '"':
            c = t[self.i]
            if c == "\\" and self.i + 1 < len(t):
                n = t[self.i + 1]
                self.add(QUOTED if n == "$" else n if n in '"\\`' else "" if n == "\n" else c + n)
                self.i += 2
            elif not self.substitution():
                self.add(c)
                self.i += 1
        self.i += 1

    def bodies(self):
        """줄이 끝나면 기다리던 heredoc 본문을 읽는다."""
        for cmd, end, literal, tabs in self.heredocs:
            lines = []
            while self.i < len(self.text):
                j = self.text.find("\n", self.i)
                j = len(self.text) if j < 0 else j
                line, self.i = self.text[self.i:j], j + 1
                if (line.lstrip("\t") if tabs else line) == end:
                    break
                lines.append(line)
            cmd.stdin = "\n".join(lines)
            if not literal and unwrap(cmd).name not in SHELLS:
                for m in re.finditer(r"\$\(|`", cmd.stdin):
                    self.nested(cmd.stdin[m.end():close(cmd.stdin, m.end(), ")" if m[0] == "$(" else "`")])
        self.heredocs = []

    def read(self):
        t = self.text
        while self.i < len(t):
            c = t[self.i]
            if c == "\\":
                n = t[self.i + 1:self.i + 2]
                if n != "\n":
                    self.add(QUOTED if n == "$" else n)
                    self.bare = False
                self.i += 2
            elif c == "'":
                j = t.find("'", self.i + 1)
                j = len(t) if j < 0 else j
                self.add(t[self.i + 1:j].replace("$", QUOTED))
                self.bare, self.i = False, j + 1
            elif c == '"':
                self.bare = False
                self.double_quoted()
            elif self.substitution():
                pass
            elif c in "<>" and t.startswith("(", self.i + 1):
                j = close(t, self.i + 2, ")")
                self.nested(t[self.i + 2:j])
                self.add("\ue001")
                self.i = j + 1
            elif c in "<>" or t.startswith(("&>", "&>>"), self.i):
                if self.word and self.word.isdigit():
                    self.word = None
                self.end_word()
                self.redirect = re.match(r"<<<|<<-|<<|&>>|&>|>>|>\||>&|<&|<>|>|<", t[self.i:])[0]
                self.i += len(self.redirect)
                self.redirect = self.redirect if self.redirect[0] != "&" else ">"
            elif c in " \t\r":
                self.end_word()
                self.i += 1
            elif c == "#" and self.word is None:
                j = t.find("\n", self.i)
                self.i = len(t) if j < 0 else j
            elif c in ";&|()\n":
                self.end_command()
                self.i += 1
                if c == "\n" and self.heredocs:
                    self.bodies()
            else:
                self.add(c)
                self.i += 1
        self.end_command()
        return self.out


def unwrap(cmd):
    """앞에 붙은 예약어, 변수, sudo 같은 감싸는 명령을 벗긴다."""
    words, env = list(cmd.words), list(cmd.env)
    while words:
        name = words[0].rsplit("/", 1)[-1]
        if words[0] in KEYWORDS:
            words.pop(0)
        elif ASSIGN.match(words[0]):
            env.append(words.pop(0))
        elif name in WRAPPERS and len(words) > 1:
            rest = words[1:]
            while rest and rest[0].startswith("-"):
                o = rest.pop(0)
                if o == "--":
                    break
                if not o.startswith("--") and o[-1] in WRAPPERS[name] and rest:
                    rest.pop(0)
            if name == "timeout" and rest:
                rest.pop(0)
            if name in ("env", "command") and not [w for w in rest if not ASSIGN.match(w)]:
                break  # 값만 정하거나 환경 변수를 보여 주는 명령이다
            words = rest
        else:
            break
    return Command(words, env, cmd.writes, cmd.reads, cmd.stdin)


def parse(text, depth=0):
    """실행되는 순서대로 Command 목록을 돌려준다. bash -c와 eval 안쪽도 나눈다."""
    if depth > DEPTH:
        return []
    out = []
    for cmd in map(unwrap, Reader(text, depth).read()):
        out.append(cmd)
        if cmd.name in SHELLS:
            script = next((cmd.words[i + 1] for i, w in enumerate(cmd.words[:-1]) if re.fullmatch(r"-[a-z]*c", w)), cmd.stdin)
            if script:
                out += parse(script.replace(QUOTED, "$"), depth + 1)
        elif cmd.name == "eval":
            out += parse(" ".join(cmd.words[1:]).replace(QUOTED, "$"), depth + 1)
    return out
