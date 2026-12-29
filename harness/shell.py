"""셸 명령을 실행될 조각으로 나눈다. 안전을 증명하지 않고, 무엇을 부르는지만 읽는다."""
import itertools
import re
from dataclasses import dataclass, field

QUOTED = "\ue000"  # 작은따옴표나 역슬래시로 글자가 된 $
UNKNOWN = "\ue001"  # 실행해 봐야 아는 값
LISTED = "\ue003"  # <( )로 받은 결과. 이름이 아니라 내용이다
CURRENT = "\ue002"  # 현재 브랜치 이름
ASKS_BRANCH = (["git", "branch", "--show-current"], ["git", "rev-parse", "--abbrev-ref", "HEAD"], ["git", "symbolic-ref", "--short", "HEAD"])
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "time", "!", "{", "}", "(", ")", "coproc"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
WRAPPERS = {"sudo": "ugCDhpRrTt", "command": "", "exec": "a", "nohup": "", "setsid": "", "arch": "", "gtimeout": "ks", "nice": "n", "env": "uSC", "timeout": "ks", "stdbuf": "ioe",
            "xargs": "InPLsEd", "caffeinate": "tw", "builtin": ""}
ASSIGN = re.compile(r"[A-Za-z_]\w*\+?=")
DEPTH = 6
SHELL_IDS = itertools.count(1)


@dataclass
class Command:
    words: list = field(default_factory=list)
    env: list = field(default_factory=list)
    writes: list = field(default_factory=list)
    reads: list = field(default_factory=list)
    stdin: str = None
    piped: bool = False  # xargs로 앞 명령의 결과를 받는다
    after: bool = False  # 파이프로 앞 명령에 이어졌다
    level: int = 0       # 치환 안쪽으로 들어간 깊이
    subshell: tuple = ()  # 이 명령을 감싼 괄호와 치환. 안에서 옮긴 폴더는 밖으로 나오면 되돌아간다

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
    """inside면 $( 안쪽을 읽는 중이고, 짝이 맞는 )에서 멈춘다. heredoc과 따옴표를 아는 채로 짝을 찾는다."""

    def __init__(self, text, depth, i=0, inside=False, subshell=()):
        self.subshell = subshell
        self.text, self.depth, self.i, self.inside = text, depth, i, inside
        self.parens, self.cases = 0, []  # cases는 열린 case마다 시작할 때의 괄호 깊이
        self.out, self.cmd, self.word, self.bare, self.redirect = [], Command(level=depth), None, True, None
        self.heredocs = []

    def add(self, s):
        self.word = (self.word or "") + s

    def nested(self, text, i=0, inside=False):
        """안쪽 명령을 읽어 더하고, 끝난 위치와 결과로 들어갈 글자를 돌려준다."""
        if self.depth >= DEPTH:
            return (close(text, i, ")") if inside else len(text)), UNKNOWN
        r = Reader(text, self.depth + 1, i, inside, (*self.subshell, next(SHELL_IDS)))
        found = r.read()
        self.out += found
        return r.i, CURRENT if len(found) == 1 and found[0].words in ASKS_BRANCH else UNKNOWN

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
            self.cmd.subshell = self.subshell
            self.out.append(self.cmd)
            first = next((w for w in self.cmd.words if w not in KEYWORDS), "")
            if first == "case" and "in" in self.cmd.words:
                self.cases.append(self.parens)
            elif first == "esac" and self.cases:
                self.cases.pop()
        self.cmd = Command(level=self.depth)

    def inside_text(self, text):
        """따옴표 없는 heredoc처럼 글자이지만 치환은 실행되는 부분."""
        r = Reader(text, self.depth, subshell=self.subshell)
        r.out = self.out
        while r.i < len(text):
            if text[r.i] == "\\":
                r.i += 2
            elif not r.substitution():
                r.i += 1

    def arithmetic(self):
        """(( 식 )). 안의 <<는 heredoc이 아니다. 겹친 괄호면 읽지 않고 거짓."""
        j = close(self.text, self.i + 2, ")")
        if self.word is not None or any(w not in KEYWORDS and w != "for" for w in self.cmd.words) or self.text[j:j + 2] != "))":
            return False
        self.inside_text(self.text[self.i + 2:j])
        self.add(UNKNOWN)
        self.i = j + 2
        return True

    def dollar_quoted(self):
        """$'...'. 역슬래시로 따옴표를 넣을 수 있다."""
        t, i, out = self.text, self.i + 2, []
        while i < len(t) and t[i] != "'":
            if t[i] == "\\" and i + 1 < len(t):
                out.append({"n": "\n", "t": "\t"}.get(t[i + 1], t[i + 1] if t[i + 1] in "\\'\"" else t[i:i + 2]))
                i += 1
            else:
                out.append(t[i])
            i += 1
        self.add("".join(out).replace("$", QUOTED))
        self.bare, self.i = False, i + 1

    def substitution(self):
        """$( 나 백틱 안쪽을 명령으로 읽는다. 읽었으면 참."""
        t, i = self.text, self.i
        if t.startswith("$(", i):
            j, value = self.nested(t, i + 2, True)
        elif t[i] == "`":
            j = i + 1
            while j < len(t) and t[j] != "`":
                j += 2 if t[j] == "\\" else 1
            _, value = self.nested(t[i + 1:j].replace("\\`", "`"))
        else:
            return False
        self.add(value)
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
                self.inside_text(cmd.stdin)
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
            elif t.startswith("$'", self.i):
                self.dollar_quoted()
            elif self.substitution() or t.startswith("((", self.i) and self.arithmetic():
                pass
            elif c in "<>" and t.startswith("(", self.i + 1):
                j, _ = self.nested(t, self.i + 2, True)
                self.add(UNKNOWN + LISTED)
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
                if c == ")" and self.inside and not self.parens and not self.cases:
                    return self.out
                if c == "(":
                    self.subshell = (*self.subshell, next(SHELL_IDS))
                    self.parens += 1
                elif c == ")" and self.parens and self.cases[-1:] != [self.parens]:  # case x in a)의 괄호는 닫는 괄호가 아니다
                    self.subshell = self.subshell[:-1]
                    self.parens -= 1
                pipe = re.match(r"\|\||\|&?", t[self.i:self.i + 2])
                self.cmd.after = bool(pipe) and pipe[0] != "||"
                self.i += len(pipe[0]) if pipe else 1
                if c == "\n" and self.heredocs:
                    self.bodies()
            else:
                self.add(c)
                self.i += 1
        self.end_command()
        return self.out


def from_powershell(text):
    """PowerShell 명령을 이 파일이 읽는 모양으로 바꾼다. 변수에 받는 명령, 블록, 백틱을 푼다."""
    escapes = lambda t: re.sub(r"`(\r?\n|.)", lambda m: "\\\n" if m[1][-1] == "\n" else "\\" + m[1], t)

    def swap(m):
        t = m[0]
        if t == "\\":
            return "\\\\"
        if m["here"]:
            body = t[2:-2].strip("\r\n")
            return "'" + body.replace("'", "'\\''") + "'" if t[1] == "'" else '"' + escapes(body.replace('"', '`"')) + '"'
        if m["set"]:  # 글을 담으면 변수로 기억하고, 명령의 결과를 담으면 그 명령만 남긴다
            return f"\n{m['var']}=" if re.match(r"@?['\"]", text[m.end():m.end() + 2]) or text.startswith("@{", m.end()) else "\n"
        if m["hash"] and re.search(r"\$(?:\w+:)?\w+[ \t]*=[ \t]*$", text[max(0, m.start() - 80):m.start()]):  # 변수에 담은 묶음은 글로 기억한다
            return "'" + t.replace("'", "'\\''") + "'"
        if m["hash"]:
            return escapes(re.sub(r"[;\r\n]+", " ", t))
        return "\n" if m["block"] else escapes(t.replace("\\", "\\\\") if t[0] == '"' else t)  # 역슬래시는 보통 글자다

    return re.sub(r"""(?P<here>@'\r?\n.*?\n'@|@"\r?\n.*?\n"@)|'[^']*'|"(?:`.|[^"`])*"|(?<!\S)\#[^\n]*|(?P<hash>@\{(?:'[^']*'|"[^"]*"|[^{}'"]|@?\{[^{}]*\})*\})|\$\{\w+\}"""
                  r"""|(?P<set>(?:^|(?<=[\n;{(]))[ \t]*(?:\[[\w.\[\]]+\][ \t]*)?\$(?:\w+:)?(?P<var>\w+)[ \t]*\+?=(?!=)[ \t]*)"""
                  r"""|(?P<block>\b(?:try|finally|else|do)\s*\{|\bcatch\b[^{\n]{0,200}\{|\breturn\b|[{}])|`(?:\r?\n|.)|\\""", swap, text, flags=re.S | re.I)


def unwrap(cmd):
    """앞에 붙은 예약어, 변수, sudo 같은 감싸는 명령을 벗긴다."""
    words, env, piped = list(cmd.words), list(cmd.env), cmd.piped
    while words:
        name = words[0].rsplit("/", 1)[-1]
        if words[0] in KEYWORDS:
            words.pop(0)
        elif ASSIGN.match(words[0]):
            env.append(words.pop(0))
        elif name in WRAPPERS and len(words) > 1:
            rest = words[1:]
            if name == "command" and rest[0] in ("-v", "-V"):
                break  # 어디 있는지만 묻는다
            piped = piped or name == "xargs"
            while rest and rest[0].startswith("-"):
                o = rest.pop(0)
                if o == "--":
                    break
                if not o.startswith("--") and o[-1] in WRAPPERS[name] and rest:
                    rest.pop(0)
            if name in ("timeout", "gtimeout") and rest:
                rest.pop(0)
            if name in ("env", "command") and not [w for w in rest if not ASSIGN.match(w)]:
                break  # 값만 정하거나 환경 변수를 보여 주는 명령이다
            words = rest
        else:
            break
    return Command(words, env, cmd.writes, cmd.reads, cmd.stdin, piped, cmd.after, cmd.level, cmd.subshell)


def parse(text, depth=0, subshell=()):
    """실행되는 순서대로 Command 목록을 돌려준다. bash -c와 eval 안쪽도 나눈다."""
    return expand(Reader(text, depth, subshell=subshell).read(), depth) if depth <= DEPTH else []


def expand(commands, depth=0):
    out = []
    for cmd in map(unwrap, commands):
        out.append(cmd)
        if cmd.name in SHELLS:
            script = next((cmd.words[i + 1] for i, w in enumerate(cmd.words[:-1]) if re.fullmatch(r"-[a-z]*c", w)), cmd.stdin)
            if script:
                out += parse(script.replace(QUOTED, "$"), depth + 1, (*cmd.subshell, next(SHELL_IDS)))
        elif cmd.name == "eval":
            out += parse(" ".join(cmd.words[1:]).replace(QUOTED, "$"), depth + 1, cmd.subshell)
    return out
