"""실행 전 검사의 판정. 상태, 네트워크, 파일을 건드리지 않고 입력만 보고 정한다.

정해진 항목만 찾는다. 모르는 명령은 허용한다.
"""
import posixpath
import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from harness.shell import parse

SECRET_FILES = (".env", ".env.*", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "*.pem", "*.p12", "*.pfx", "*.key", "*.keystore",
                ".netrc", ".git-credentials", "credentials.json", "service-account*.json")
SAFE_FILES = ("*.example", "*.sample", "*.template", "*.dist", "*.defaults", "*.pub")
SECRET_PATHS = ("*/.aws/credentials", "*/.config/gh/hosts.yml", "*/.docker/config.json", "*/.codex/auth.json", "*/.claude/.credentials.json")
SECRET_NAME = re.compile(r"(^|_)(TOKEN|SECRETS?|PASSWORD|PASSWD|PASSPHRASE|CREDENTIALS?|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY|KEY|PAT)($|_)", re.I)
READERS = {"cat", "less", "more", "head", "tail", "bat", "strings", "xxd", "od", "hexdump", "base64", "cut", "sort", "uniq", "nl", "tac", "rev", "paste",
           "diff", "column", "fold", "pbcopy", "open", "vim", "nano", "view"}
SEARCHERS = {"grep", "egrep", "fgrep", "rg", "ag", "sed", "awk", "gawk", "jq", "yq"}
TEXT = {"echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "sed", "awk", "cat"}
WRITERS = {"rm", "mv", "cp", "tee", "touch", "truncate", "ln", "mkdir", "rmdir", "install", "rsync", "dd", "chmod", "chown", "unlink"}
BYPASS = {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--dangerously-bypass-approvals-and-sandbox",
          "--dangerously-bypass-hook-trust", "--yolo"}
GIT_READ = {"log", "show", "status", "diff", "ls-files", "rev-parse", "rev-list", "cat-file", "blame", "grep", "remote", "fetch"}
HARNESS_READ = {"status", "doctor", "risk", "report", "--version", "--help", "-h"}
HARNESS_READ_PAIRS = {("task", "brief"), ("verify", "show"), ("decision", "list"), ("decision", "show"), ("project", "list"),
                      ("guard", "stats"), ("learn", "list")}
RUNNERS = {"npx", "bunx", "pnpx"}
DEPLOY = ("vercel promote", "vercel rollback", "vercel alias", "netlify deploy --prod", "firebase deploy", "fly deploy", "flyctl deploy", "railway up",
          "eas submit", "npm publish", "pnpm publish", "yarn publish", "yarn npm publish", "bun publish", "cargo publish", "twine upload", "uv publish",
          "poetry publish", "gh release create", "kubectl apply", "kubectl delete", "kubectl rollout", "kubectl set", "kubectl scale", "helm install",
          "helm upgrade", "helm uninstall", "helm rollback", "terraform apply", "terraform destroy", "pulumi up", "pulumi destroy", "wrangler deploy",
          "wrangler publish", "serverless deploy", "sls deploy", "cdk deploy", "sam deploy", "gcloud app deploy", "gcloud run deploy",
          "gcloud functions deploy", "aws s3 sync", "aws lambda update-function-code", "aws ecs update-service", "aws cloudformation deploy",
          "supabase db push", "supabase functions deploy", "supabase config push", "ansible-playbook", "gem push", "kamal deploy", "cap production")
PAID = ("vercel domains buy", "vercel buy", "supabase projects create", "supabase branches create", "aws ec2 run-instances", "aws rds create-db-instance",
        "gcloud compute instances create", "gcloud sql instances create", "fly machine run", "fly volumes create", "fly postgres create",
        "railway add", "heroku addons:create", "doctl compute droplet create")
MCP_DENY = re.compile(r"merge_pull_request|enable_pull_request_auto_merge")
MCP_DEPLOY = re.compile(r"__(deploy|publish_to_prod|promote|rollback)(_|$)|apply_migration|merge_branch|deploy_edge_function")
MCP_PAID = re.compile(r"__(create_project|restore_project|create_branch_paid|buy|purchase|checkout|upgrade_plan|confirm_cost)(_|$)")

REASONS = {
    "secret": "비밀값을 출력할 수 있어 막았습니다. 값이 필요하면 출력하지 말고 프로그램이 직접 읽게 하세요.",
    "bypass": "승인이나 검사를 건너뛰는 옵션이라 막았습니다. 옵션을 빼고, 검사가 실패하면 원인을 고치세요.",
    "protected-push": "보호 브랜치를 바꾸는 push라 막았습니다. 작업 브랜치에 올리고 PR을 만드세요.",
    "merge": "병합은 사용자가 합니다.",
    "harness-files": "하네스 설정과 상태는 harness 명령으로만 바꿉니다.",
    "uninstall": "검사를 끄는 것은 사용자가 터미널에서 직접 합니다.",
    "worker-harness": "워커는 하네스 상태를 바꾸지 않습니다. 결과를 보고하고 끝내면 매니저가 기록합니다.",
    "deploy": "운영 배포로 보입니다.",
    "paid": "유료 서비스로 보입니다.",
}
ASK = {"deploy", "paid"}


@dataclass
class Context:
    worker: bool = False
    cwd: str = "/"
    home: str = "/"
    protected: set = field(default_factory=lambda: {"main", "master"})
    closed: list = field(default_factory=list)  # 직접 쓰면 안 되는 폴더
    branch: object = lambda path: None          # 폴더의 현재 브랜치
    deploy: list = field(default_factory=list)
    paid: list = field(default_factory=list)


def secret_file(path):
    path = path.replace("\\", "/")
    name = path.rsplit("/", 1)[-1]
    if any(fnmatchcase(name, p) for p in SAFE_FILES):
        return False
    return any(fnmatchcase(name, p) for p in SECRET_FILES) or any(fnmatchcase("/" + path, p) for p in SECRET_PATHS)


def starts(words, text):
    want = text.split()
    return words[:len(want)] == want


class Scan:
    """한 도구 호출을 앞에서부터 읽는다. cd와 브랜치 바꾸기를 따라간다."""

    def __init__(self, ctx):
        self.ctx, self.cwd, self.switched = ctx, ctx.cwd, {}

    def path(self, text, base=None):
        text = re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/|$)", lambda m: self.ctx.home, text)
        text = text.replace("\\", "/")
        if re.match(r"[A-Za-z]:/", text):  # Windows의 절대 경로
            return posixpath.normpath(text)
        return posixpath.normpath(posixpath.join(base or self.cwd, text))

    def closed(self, text, base=None):
        p = self.path(text, base).casefold()
        return any(p == c.casefold() or p.startswith(c.casefold().rstrip("/") + "/") for c in self.ctx.closed)

    def rules(self, cmd):
        """이 명령에 걸린 규칙 이름."""
        words, name = cmd.words, cmd.name
        if any(secret_file(p) for p in cmd.reads) and name not in ("source", "."):
            yield "secret"
        if any(self.closed(p) for p in cmd.writes):
            yield "harness-files"
        if not words:
            return
        if name in RUNNERS or words[:2] in (["pnpm", "dlx"], ["yarn", "dlx"], ["npm", "exec"]):
            rest = [w for w in words[1 if name in RUNNERS else 2:] if w not in ("-y", "--yes", "--")]
            words = [re.sub(r"(?<=.)@[^/]*$", "", rest[0]), *rest[1:]] if rest else words
            name = words[0]
        args = words[1:]
        if self.secret(name, args):
            yield "secret"
        if name not in TEXT and (BYPASS & {a.split("=")[0] for a in args} or "--permission-mode=bypassPermissions" in args
                                 or ("--permission-mode" in args and "bypassPermissions" in args)):
            yield "bypass"
        if name in WRITERS or (name == "sed" and any(re.match(r"-[a-zA-Z]*i|--in-place", a) for a in args)):
            targets = [a for a in args if not a.startswith("-")]
            if any(self.closed(p) for p in (targets[-1:] if name in ("cp", "rsync", "install") else targets)):
                yield "harness-files"
        if name == "git":
            yield from self.git(args)
        elif name == "gh":
            yield from self.gh(args)
        elif name == "harness":
            yield from self.harness(args)
        elif re.fullmatch(r"python[\d.]*|py", name) and args[:2] == ["-m", "harness"]:
            yield from self.harness(args[2:])
        elif name == "cd" and args:
            self.cwd = self.path(args[-1])
        yield from self.money(name, [name, *args], words)

    def secret(self, name, args):
        if name == "printenv":
            return not args or any(SECRET_NAME.search(a) for a in args)
        if name == "env":
            return True  # 뒤에 명령이 있으면 이미 벗겨졌다
        if (name == "export" and "-p" in args) or (name in ("set", "export") and not args):
            return True
        if name in ("declare", "typeset") and re.fullmatch(r"-[px]*", "".join(args) or "-"):
            return True
        if name in ("echo", "printf") and any(SECRET_NAME.search(v) for a in args for v in re.findall(r"\$\{?([A-Za-z_]\w*)", a)):
            return True
        if name in READERS:
            if name == "open" and "-R" in args:  # Finder에서 위치만 보여 준다
                return False
            return any(secret_file(a) for a in args)
        if name in SEARCHERS:
            quiet = any(re.fullmatch(r"-[a-zA-Z]*[qcl][a-zA-Z]*|--(quiet|count|files-with-matches)", a) for a in args)
            files = [a for a in args if not a.startswith("-")]
            given = any(a in ("-e", "-f") or a.startswith("--regexp") for a in args)
            return not (quiet and name not in ("sed", "awk", "gawk", "jq", "yq")) and any(secret_file(a) for a in files[0 if given else 1:])
        return False

    def git(self, args):
        folder = self.cwd
        while args and args[0].startswith("-"):
            o, args = args[0], args[1:]
            if o in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path") and args:
                if o == "-C":
                    folder = self.path(args[0], folder)
                if o == "-c" and args[0].lower().startswith("core.hookspath="):
                    yield "bypass"
                args = args[1:]
        if not args:
            return
        sub, args = args[0], args[1:]
        if self.closed(folder) and sub not in GIT_READ:
            yield "harness-files"
        if "--no-verify" in options(args, "mFCct") or (sub == "commit" and any("n" in o for o in shorts(args, "mFCctS"))):
            yield "bypass"
        if sub in ("switch", "checkout"):
            names = [a for a in args if not a.startswith("-")]
            if names and (sub == "switch" or names[0] in self.ctx.protected or {"-b", "-B"} & set(args)) and "--" not in args:
                self.switched[folder] = names[0]
        if sub == "push" and self.protected_push(args, folder):
            yield "protected-push"
        if sub == "push" and any(a in ("heroku", "production", "dokku") for a in args[:3]):
            yield "deploy"

    def protected_push(self, args, folder):
        flags, names, args = set(), [], list(args)
        while args:
            a = args.pop(0)
            if a in ("-o", "--push-option", "--repo", "--receive-pack", "--exec"):
                args = args[1:]
            elif a.startswith("--"):
                flags.add(a.split("=")[0])
            elif a.startswith("-") and len(a) > 1:
                flags |= {f"-{c}" for c in a[1:]}
            else:
                names.append(a)
        if {"-n", "--dry-run"} & flags:
            return False
        if {"--mirror", "--all", "--branches"} & flags:
            return True
        current = self.switched.get(folder) or self.ctx.branch(folder)
        targets = []
        for ref in names[1:] or [current or ""]:
            ref = ref.lstrip("+").rsplit(":", 1)[-1]
            targets.append(re.sub(r"^refs/heads/", "", current or "" if ref in ("HEAD", "@") else ref))
        return any(t in self.ctx.protected for t in targets)

    def gh(self, args):
        plain, method, i = [], None, 0
        while i < len(args):
            a = args[i]
            if a in ("-R", "--repo", "-H", "--header", "-q", "--jq", "--hostname", "-b", "--body", "-t", "--title", "-F", "--body-file") and plain[:1] != ["auth"]:
                i += 1
            elif a in ("-X", "--method"):
                i += 1
                method = args[i].upper() if i < len(args) else None
            elif m := re.fullmatch(r"(?:-X|--method=)(\w+)", a):
                method = m[1].upper()
            elif not a.startswith("-"):
                plain.append(a)
            i += 1
        if plain[:2] == ["auth", "token"] or (plain[:2] == ["auth", "status"] and {"-t", "--show-token"} & set(args)):
            yield "secret"
        if plain[:2] == ["pr", "merge"]:
            yield "merge"
        if plain[:2] == ["workflow", "run"] and re.search(r"deploy|release|publish|prod", " ".join(plain[2:]), re.I):
            yield "deploy"
        if plain[:1] == ["api"]:
            text = " ".join(args)
            sends = method not in (None, "GET") or (method is None and any(re.match(r"-[fF]|--(raw-)?field|--input", a) for a in args))
            if sends and re.search(r"/pulls/[^/\s]+/merge\b|/merges\b", text) or re.search(r"mergePullRequest|enablePullRequestAutoMerge|mergeBranch", text):
                yield "merge"
            ref = re.search(r"/git/refs/heads/([^\s?]+)", text)
            if sends and ref and ref[1] in self.ctx.protected:
                yield "protected-push"

    def harness(self, args):
        pair = tuple(a for a in args if not a.startswith("-"))[:2]
        if pair == ("guard", "uninstall"):
            yield "uninstall"
        if self.ctx.worker and args and args[0] not in HARNESS_READ and pair not in HARNESS_READ_PAIRS and "--help" not in args:
            yield "worker-harness"

    def money(self, name, words, original):
        """운영 배포와 유료 서비스."""
        for rule, own, known in (("deploy", self.ctx.deploy, DEPLOY), ("paid", self.ctx.paid, PAID)):
            if any(starts(original, c) or starts(words, c) for c in own) or any(starts(words, c) for c in known):
                yield rule
        args = words[1:]
        plain = [a for a in args if not a.startswith("-")]
        if name == "vercel" and {"--prod", "--production", "--target=production"} & set(args):
            yield "deploy"
        if name == "eas" and plain[:1] == ["update"] and re.search(r"(--branch|--channel)[ =]prod", " ".join(args)):
            yield "deploy"
        if name in ("npm", "pnpm", "yarn", "bun"):
            script = (plain[1:2] if plain[:1] in (["run"], ["run-script"]) else plain[:1] if name != "npm" else [""]) or [""]
            if re.search(r"(^|[:_-])deploy($|[:_-])", script[0]):
                yield "deploy"
        if name == "make" and any(re.search(r"(^|-)deploy($|-)", a) for a in plain):
            yield "deploy"
        if name == "ssh" and re.search(r"systemctl\s+(re)?(start|stop|load)|deploy|docker\s+compose\s+(up|down|restart)|kubectl", " ".join(args)):
            yield "deploy"
        if name in ("scp", "rsync") and plain and re.match(r"[^/\s]+:", plain[-1]):
            yield "deploy"


def shorts(args, takes_value):
    """값을 뺀 짧은 옵션 묶음. -am x에서 am만 돌려준다."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a == "--":
            break
        elif re.match(r"-[a-zA-Z]", a):
            letters = ""
            for i, c in enumerate(a[1:]):
                if c in takes_value:
                    skip = i == len(a) - 2 and c != "S"
                    break
                letters += c
            out.append(letters)
        elif a in ("--message", "--file", "--author", "--date", "--template", "--reuse-message"):
            skip = True
    return out


def options(args, takes_value):
    """값을 뺀 긴 옵션."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a == "--":
            break
        elif re.match(r"-[a-zA-Z]", a):
            skip = a[-1] in takes_value and not any(c in takes_value for c in a[1:-1])
        elif a in ("--message", "--file", "--author", "--date", "--template", "--reuse-message"):
            skip = True
        else:
            out.append(a)
    return out


def find(tool, data, ctx):
    """걸린 규칙 이름들."""
    if tool == "Bash":
        scan = Scan(ctx)
        return [r for cmd in parse(data["command"]) for r in scan.rules(cmd)]
    file = data.get("file_path") or data.get("notebook_path") or data.get("path") or ""
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return ["harness-files"] if file and Scan(ctx).closed(file) else []
    if tool in ("Read", "Grep"):
        return ["secret"] if file and secret_file(file) else []
    if tool.startswith("mcp__"):
        return [r for r, p in (("merge", MCP_DENY), ("deploy", MCP_DEPLOY), ("paid", MCP_PAID)) if p.search(tool)]
    return []


def decide(tool, data, ctx):
    """(판정, 규칙, 이유). pass는 도구의 원래 동작에 맡긴다는 뜻이다."""
    if tool in ("AskUserQuestion", "ExitPlanMode", "EnterPlanMode"):
        return "pass", None, None
    found = find(tool, data, ctx)
    if not found:
        return "allow", None, None
    rule = max(found, key=lambda r: r not in ASK)
    if rule not in ASK:
        return "deny", rule, REASONS[rule]
    if ctx.worker:
        return "deny", rule, REASONS[rule] + " 워커는 실행하지 않습니다. 매니저에게 결정 요청을 올려 달라고 보고하고 멈추세요."
    return "ask", rule, REASONS[rule] + " 실행해도 되는지 확인해 주세요."
