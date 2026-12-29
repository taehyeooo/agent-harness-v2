"""실행 전 검사의 판정. 상태, 네트워크, 파일을 건드리지 않고 입력만 보고 정한다.

정해진 항목만 찾는다. 모르는 명령은 허용한다.
"""
import posixpath
import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from harness import web
from harness.shell import ASSIGN, CURRENT, LISTED, QUOTED, SHELLS, UNKNOWN, Command, expand, from_powershell, parse

SECRET_FILES = (".env", ".env.*", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "*.pem", "*.p12", "*.pfx", "*.key", "*.keystore",
                ".netrc", ".git-credentials", "credentials.json", "service-account*.json")
SAFE_FILES = ("*.example", "*.sample", "*.template", "*.dist", "*.defaults", "*.pub")
SECRET_PATHS = ("*/.aws/credentials", "*/.config/gh/hosts.yml", "*/.docker/config.json", "*/.codex/auth.json", "*/.claude/.credentials.json")
SECRET_NAME = re.compile(r"(^|_)(TOKEN|SECRETS?|PASSWORD|PASSWD|PASSPHRASE|CREDENTIALS?|API_?KEY|PRIVATE_?KEY|ACCESS_?KEY)($|_)"
                         r"(?!(COUNTS?|LIMIT|LEN|LENGTH|NAME|FILE|PATH|DIR|TYPE|URL|TTL|SIZE|USAGE|USED|BUDGET|EXPIR\w*)$)", re.I)
KEY_NAME = re.compile(r"(^|_)(KEY|PAT)$")  # 소문자 key와 pat은 반복문의 변수로 흔하다
SAMPLES = (".env", ".env.local", "id_rsa", "id_ed25519", "server.pem", "server.key")
READERS = {"cat", "less", "more", "head", "tail", "bat", "strings", "xxd", "od", "hexdump", "base64", "cut", "sort", "uniq", "nl", "tac", "rev", "paste",
           "diff", "column", "fold", "pbcopy", "open", "vim", "nano", "view"}
SEARCHERS = {"grep", "egrep", "fgrep", "rg", "ag", "sed", "gsed", "awk", "gawk", "jq", "yq"}
TEXT = {"echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "sed", "awk", "cat"}
WRITERS = {"rm", "mv", "cp", "tee", "touch", "truncate", "ln", "mkdir", "rmdir", "install", "rsync", "dd", "chmod", "chown", "unlink"}
BYPASS = {"--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--dangerously-bypass-approvals-and-sandbox",
          "--dangerously-bypass-hook-trust", "--yolo"}
GIT_SHOW = {"show", "diff", "log", "blame", "cat-file", "annotate"}
GIT_READ = {"log", "show", "status", "diff", "ls-files", "rev-parse", "rev-list", "cat-file", "blame", "grep", "remote", "fetch"}
HARNESS_READ = {"status", "doctor", "risk", "report", "--version", "--help", "-h"}
HARNESS_READ_PAIRS = {("task", "brief"), ("verify", "show"), ("decision", "list"), ("decision", "show"), ("project", "list"),
                      ("guard", "stats"), ("learn", "list")}
FD_VALUES = {"-E", "--exclude", "-t", "--type", "-e", "--extension", "-d", "--max-depth"}
FILTERS = {"grep", "egrep", "fgrep", "rg", "ag"}
RUNNERS = {"npx", "bunx", "pnpx"}
RUN_VALUES = {"--with", "--with-requirements", "--python", "-p", "--project", "--directory", "--extra", "--group", "--env-file", "--index-url", "--extra-index-url", "--index", "--default-index", "--find-links", "--package", "--cache-dir", "--config-file"}  # uv run의 옵션
PACKAGES = {"eas-cli": "eas", "firebase-tools": "firebase", "netlify-cli": "netlify", "@railway/cli": "railway"}  # 패키지 이름이 도구 이름과 다르다
RUNNER_PAIRS = {("pnpm", "dlx"), ("yarn", "dlx"), ("npm", "exec"), ("npm", "x"), ("pnpm", "exec"), ("yarn", "exec"), ("bun", "x")}
GREP_VALUES = {"-A", "-B", "-C", "-m", "-e", "-f", "-g", "-t", "-T", "-j", "-M", "-d", "-D", "--include", "--exclude", "--exclude-dir", "--glob",
               "--iglob", "--type", "--max-count", "--regexp", "--file", "--context", "--after-context", "--before-context"}
SEARCH_VALUES = {"sed": {"-e", "-f", "--expression", "--file"}, "gsed": {"-e", "-f", "--expression", "--file"},  "awk": {"-F", "-v", "-f", "-i"}, "gawk": {"-F", "-v", "-f", "-i"}, "jq": {"-f", "--indent"}, "yq": set()}
SSH_VALUES = {f"-{c}" for c in "bcDEeFIiJLlmOopQRSWw"}
GIT_GREP_VALUES = {"--max-count", "--max-depth", "--threads", "--context", "--after-context", "--before-context"}
GH_VALUES = {"-R", "--repo", "-H", "--header", "-q", "--jq", "--hostname", "-b", "--body", "-t", "--title", "--subject", "-F", "--body-file", "-A", "--author-email",
             "--match-head-commit", "-p", "--preview", "--input", "--cache"}
MERGE_SWITCHES = re.compile(r"-[smrd]+|--(squash|merge|rebase|delete-branch|auto|disable-auto|admin)")  # gh pr merge에서 값을 받지 않는다
DEPLOY_VALUES = {f"--{n}" for n in (  # 배포 명령에서 다음 단어를 값으로 받는 옵션
    "notes notes-file notes-start-tag title discussion-category message meta tag access otp env environment plan target version description config file filename "
    "values set set-string set-file namespace name project app image region profile channel branch platform output var var-file exclude include repo repository "
    "stack-name template-file function-name service cluster only host user context selector kustomize timeout").split()}
DEPLOY_SHORTS = {"gh": {"-n", "-t", "-F", "-R"}, "kubectl": {"-f", "-l", "-k", "-o", "-c"}, "helm": {"-f", "-o"}, "firebase": {"-m"}, "eas": {"-p", "-e", "-m"},
                 "terraform": {"-var", "-var-file", "-target"}, "netlify": {"-d", "-m", "-s", "-a"}}
SED = {"sed", "gsed"}
NO_NAMES = {"wc", "md5", "md5sum", "cksum", "shasum", "sha1sum", "sha256sum", "dirname"}  # 받은 이름을 그대로 넘기지 않는다
SAFE_WORDS = {"example", "sample", "template", "dist", "defaults", "pub"}
EXTENSIONS = {"ts", "tsx", "js", "jsx", "mjs", "py", "md", "txt", "java", "kt", "go", "rs", "swift", "sh", "css", "html", "sql", "json", "yml", "yaml", "toml"}
NAMES_ONLY = {"-q": "quiet", "-c": "count", "-l": "files-with-matches", "-L": "files-without-match", "--name-only": "files-with-matches"}
DOCKER_VALUES = {"-e", "--env", "-u", "--user", "-w", "--workdir", "--env-file", "--index"}
COMMON_VALUES = {"--token", "--access-token", "--auth-token", "--api-key", "--password", "--registry"}
VALUES = {  # 다음 단어를 값으로 받는 옵션
    "git": {"-C", "-c", "--git-dir", "--work-tree"},
    "kubectl": {"-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-s", "--server"},
    "helm": {"-n", "--namespace", "--kube-context", "--kubeconfig"},
    "aws": {"--profile", "--region", "--output", "--endpoint-url", "--query", "--exclude", "--include", "--acl", "--cache-control", "--content-type",
            "--content-encoding", "--content-disposition", "--metadata", "--metadata-directive", "--storage-class", "--sse", "--grants", "--page-size"},
    "rsync": {"-e", "--rsh", "-f", "--filter", "--exclude", "--exclude-from", "--include", "--include-from", "--files-from", "--port", "--log-file", "--rsync-path", "-T"},
    "scp": {f"-{c}" for c in "cDFiJloPSX"},
    "supabase": {"--workdir", "--profile", "--network-id"},
    "npm": {"--prefix", "-w", "--workspace", "-C"},
    "pnpm": {"--filter", "-F", "-C", "--dir"},
    "yarn": {"--cwd"},
    "bun": {"--cwd", "--filter"},
    "vercel": {"--cwd", "-S", "--scope", "-t", "--token", "-T", "--team", "-A", "--local-config", "-Q", "--global-config", "--target", "-e", "--env", "-b",
               "--build-env", "-m", "--meta"},
    "gcloud": {"--project", "--account", "--region", "--configuration"},
    "fly": {"-a", "--app", "-c", "--config"},
    "flyctl": {"-a", "--app", "-c", "--config"},
    "firebase": {"-P", "--project"},
    "wrangler": {"-c", "--config", "-e", "--env", "--cwd"},
    "gh": {"-R", "--repo"},
    "docker": {"-c", "--context", "-H", "--host"},
}
DEPLOY = ("vercel promote", "vercel rollback", "vercel alias set", "netlify deploy --prod", "firebase deploy", "fly deploy", "flyctl deploy", "railway up",
          "eas submit", "npm publish", "pnpm publish", "yarn publish", "yarn npm publish", "bun publish", "cargo publish", "twine upload", "uv publish",
          "poetry publish", "gh release create", "kubectl apply", "kubectl delete", "kubectl rollout restart", "kubectl rollout undo", "kubectl set", "kubectl scale", "helm install",
          "helm upgrade", "helm uninstall", "helm rollback", "terraform apply", "terraform destroy", "pulumi up", "pulumi destroy", "wrangler deploy",
          "wrangler publish", "serverless deploy", "sls deploy", "cdk deploy", "sam deploy", "gcloud app deploy", "gcloud run deploy",
          "gcloud functions deploy", "aws s3 sync", "aws lambda update-function-code", "aws ecs update-service", "aws cloudformation deploy",
          "supabase db push", "supabase functions deploy", "supabase config push", "ansible-playbook", "gem push", "kamal deploy", "cap production")
PAID = ("vercel domains buy", "vercel buy", "supabase projects create", "supabase branches create", "aws ec2 run-instances", "aws rds create-db-instance",
        "gcloud compute instances create", "gcloud sql instances create", "fly machine run", "fly volumes create", "fly postgres create",
        "railway add", "heroku addons:create", "doctl compute droplet create")
TOOLS = {c.split()[0] for c in DEPLOY + PAID} | {"vercel"}
MCP_DENY = re.compile(r"merge_pull_request|enable_pull_request_auto_merge")
MCP_DEPLOY = re.compile(r"__(deploy|publish_to_prod|promote|rollback)(_|$)|apply_migration|merge_branch|deploy_edge_function")
MCP_PAID = re.compile(r"__(create_project|restore_project|create_branch_paid|buy|purchase|checkout|upgrade_plan|confirm_cost)(_|$)")

DEPLOY_WORDS = re.compile(r"deploy|release|publish|prod", re.I)
# 배포를 승인하거나 시작하는 GitHub API. 프로젝트에 등록하지 않아도 묻는다
API_DEPLOY = re.compile(r"/(pending_deployments|deployment_protection_rule)/?$|/repos/[^/]+/[^/]+/(deployments|releases)/?$", re.I)
API_VALUES = GH_VALUES | {"-f", "--field", "--raw-field", "-X", "-iX", "--method", "--template"}
API_START = re.compile(r"/repos/[^/]+/[^/]+(/actions/workflows/[^/]+)?/dispatches/?$", re.I)
API_MERGE = re.compile(r"/pulls/[^/]+/merge/?$|/repos/[^/]+/[^/]+/merges/?$", re.I)
GRAPHQL_MERGE = re.compile(r"mergePullRequest|enablePullRequestAutoMerge|mergeBranch")
GRAPHQL_DEPLOY = re.compile(r"\b(approveDeployments|createDeployment)\b")

REASONS = {
    "secret": "비밀값을 출력할 수 있어 막았습니다. 값이 필요하면 출력하지 말고 프로그램이 직접 읽게 하세요.",
    "bypass": "승인이나 검사를 건너뛰는 옵션이라 막았습니다. 옵션을 빼고, 검사가 실패하면 원인을 고치세요.",
    "protected-push": "보호 브랜치를 바꾸는 push라 막았습니다. 작업 브랜치에 올리고 PR을 만드세요.",
    "merge": "병합은 사용자가 합니다.",
    "harness-files": "하네스 설정과 상태, 검사가 들어 있는 설정 파일은 harness 명령으로만 바꿉니다. 다른 설정이면 사용자에게 부탁하세요.",
    "uninstall": "검사를 끄는 것은 사용자가 터미널에서 직접 합니다.",
    "allow-merge": "매니저의 병합을 켜는 것은 사용자가 터미널에서 직접 합니다.",
    "worker-harness": "워커는 하네스 상태를 바꾸지 않습니다. 결과를 보고하고 끝내면 매니저가 기록합니다.",
    "secret-edit": "비밀값 파일을 고치는 명령입니다.",
    "deploy": "운영 배포로 보입니다.",
    "paid": "유료 서비스로 보입니다.",
}
ASK = {"secret-edit", "deploy", "paid"}


@dataclass
class Project:
    """명령이 향하는 레포의 규칙을 찾는 데 쓴다."""
    repo: str
    base: str = "main"
    deploy: list = field(default_factory=list)
    paid: list = field(default_factory=list)
    folders: list = field(default_factory=list)


@dataclass
class Context:
    worker: bool = False
    cwd: str = "/"
    home: str = "/"
    protected: set = field(default_factory=lambda: {"main", "master"})
    closed: list = field(default_factory=list)  # 직접 쓰면 안 되는 폴더
    branch: object = lambda path: None          # 폴더의 현재 브랜치
    root: object = lambda path: None            # 폴더가 든 레포의 최상위
    origin: object = lambda path: None          # 폴더가 든 레포의 origin 주소
    is_branch: object = lambda path, name: "/" in name
    deploy: list = field(default_factory=list)
    paid: list = field(default_factory=list)
    projects: list = field(default_factory=list)  # 등록된 모든 프로젝트
    merge_deploys: set = field(default_factory=set)  # 병합하면 운영에 배포되는 프로젝트 이름


def secret_name(name):
    return bool(SECRET_NAME.search(name) or KEY_NAME.search(name))


def secret_file(path):
    path = path.replace("\\", "/")
    names = [path]
    while len(names) < 64 and (m := re.search(r"\{([^{}]*,[^{}]*)\}", names[0])):  # .env{,.local}. 묶음마다 곱으로 늘어나 끝을 둔다
        names = [n[:m.start()] + part + n[m.end():] if n[m.start():m.end()] == m[0] else n for n in names for part in m[1].split(",")]
    return any(map(_secret_file, names))


def _secret_file(path):
    name = path.rsplit("/", 1)[-1]
    if any(fnmatchcase(name, p) for p in SAFE_FILES):
        return False
    if re.search(r"[*?\[]", name) and len(re.sub(r"[*?\[\]]", "", name)) > 2 and any(fnmatchcase(s, name) for s in SAMPLES):
        return True
    return any(fnmatchcase(name, p) for p in SECRET_FILES) or any(fnmatchcase("/" + path, p) for p in SECRET_PATHS)


def git_secret(text):
    """git에 준 경로나 HEAD:경로가 비밀값 파일인지. :!와 :(exclude)는 빼라는 뜻이다."""
    if m := re.match(r":\(([^)]*)\)|:([/!^]+):?", text):
        magic, path = (m[1] or "").split(","), text[m.end():]
        return "exclude" not in magic and not set("!^") & set(m[2] or "") and secret_file(path.lower() if "icase" in magic else path)
    return secret_file(text.rsplit(":", 1)[-1])


def shows_content(sub, args):
    """git show, diff, log 등이 파일 내용을 보여 주는지. --stat은 -p와 함께 쓰면 내용도 나온다."""
    opts = {a.split("=")[0] for a in args[:args.index("--") if "--" in args else None] if a.startswith("-")}
    if sub in ("blame", "annotate"):
        return True
    if sub == "cat-file":
        return not {"-s", "-t", "-e"} & opts
    if {"--name-only", "--name-status", "--quiet"} & opts:
        return False
    if any(re.match(r"-[pucUL]|--(patch(-with-\w+)?|unified|cc)$", o) for o in opts):
        return True
    return sub != "log" and not {"--stat", "--numstat", "--shortstat", "--raw", "--no-patch", "-s"} & opts


def git_excluded(text):
    return text.startswith((":!", ":^")) or bool(re.match(r":\([^)]*exclude", text))


def perl(args):
    """(파일을 줄마다 읽는지, 그 자리에서 고치는지, 파일들). 옵션은 첫 파일 앞까지만 읽는다."""
    args, reads, edits, script = list(args), False, False, False
    while args and args[0].startswith("-") and args[0] != "-":
        a = args.pop(0)
        if a == "--":
            break
        rest = a[1:]
        while rest:
            c, rest = rest[0], rest[1:]
            if c in "npaF":  # -a와 -F는 -n을 켠다
                reads = True
            elif c == "i":
                edits = True
                break  # 나머지는 백업 파일의 확장자다
            elif c in "eE":
                script, args = True, args if rest else args[1:]
                break
            if c in "MmIFxDdC":
                args = args[1:] if c == "I" and not rest else args
                break
            elif c in "0l":
                rest = re.sub(r"^(x[0-9a-fA-F]+|\d+)", "", rest)
    return reads, edits and reads, args if script else args[1:]


def edits_in_place(name, args):
    """파일을 고치기만 하고 내용을 화면에 내지 않는지. macOS의 sed는 첫 파일 뒤의 -i를 파일 이름으로 읽는다."""
    if any(re.search(r"/dev/(stdout|stderr|tty|fd)" + ("|STDOUT|STDERR" if name == "perl" else ""), a) for a in args):
        return False
    if name == "perl":
        return perl(args)[1]
    if name == "yq":
        return any(re.fullmatch(r"-[a-zA-Z]*i|--inplace", a) for a in args)
    if name not in SED | {"awk", "gawk"}:
        return False
    args, takes = list(args), SEARCH_VALUES[name]
    while args and args[0].startswith("-") and args[0] not in ("-", "--"):
        a = args.pop(0)
        if re.fullmatch(r"-[nErsuza]*[iI].*|--in-place.*", a) if name in SED else a in ("-iinplace", "--include=inplace") or (a in ("-i", "--include") and args[:1] == ["inplace"]):
            return True
        if a in takes or name in SED and re.fullmatch(r"-[nErsuza]*[ef]", a):
            args = args[1:]
    return False


def anywhere(path):
    """어느 폴더에 있는지 모르는 이름. 이미 자리를 적은 경로는 그대로 둔다."""
    return path if path.startswith(("*", "/", "~", "$", "./", UNKNOWN)) else "*/" + path


def shapes(pattern):
    """정규식이 찾는 이름의 모양. '(^|/)\\.env.*'에서 .env를 꺼낸다."""
    def pick(m):  # (example|local)에서는 비밀값일 수 있는 local을 본다
        words = re.findall(r"\w+", m[0])
        return next((w for w in words if w not in SAFE_WORDS), words[0])
    pattern = re.sub(r"\\?\(\w+(\\?\|\w+)*\\?\)", pick, pattern[:1000].replace(QUOTED, "$"))
    pieces = re.split(r"\\?[|()]", pattern)
    return [re.sub(r"^(\.[*+])+|((\.|\[[^\]]*\])?[*+?])+$", "", q.strip("^$/")).replace("\\", "") for q in pieces]


def picks(patterns, args, names):
    """grep을 지난 뒤 남을 수 있는 이름. 이름은 실제 경로가 아닐 수 있어, 확실히 빠지는 것만 뺀다."""
    options = [a for a in args if a.startswith("-") and len(a) > 1 and a not in patterns]
    if len(patterns) != 1 or not all(re.fullmatch(r"-[vieEF]+|--(invert-match|ignore-case|regexp|colou?r(=\w+)?)", o) for o in options):
        return names
    pattern = patterns[0].replace(QUOTED, "$")
    start, end = pattern.startswith("^"), pattern.endswith("$")
    text = pattern.removeprefix("^").removesuffix("$").replace("\\.", ".")
    if not re.fullmatch(r"[\w./-]+", text):
        return names
    if any(re.fullmatch(r"-[a-zA-Z]*v[a-zA-Z]*|--invert-match", o) for o in options):
        real = {n: n.removeprefix("*/") for n in names}  # */는 폴더를 몰라 붙인 것이라 실제 출력에는 없을 수 있다
        return [n for n in names if re.search(r"[\[{]", n) or text not in real[n] or start and not n.startswith(text) or end and not n.endswith(text)]
    word = text.rsplit(".", 1)[-1]
    if word not in EXTENSIONS | SAFE_WORDS:
        return names
    if end and pattern.endswith("\\." + word + "$"):
        return [n for n in names if re.search(r"[\[{]", n) or n.endswith("." + word)]
    # 폴더와 이름을 다 아는 것만 뺀다. .env*는 .env로 시작하는 이름으로 본다
    return [n for n in names if not re.fullmatch(r"[\w./-]*?(\.env[\w.-]*\*)?", n) or text.lower() in n.lower()]


def script_given(name, args, values):
    """찾을 글자나 스크립트를 옵션으로 줘서 첫 인수부터 파일인지."""
    if any(o[-1] in "ef" and not o.startswith("--") or o in ("--regexp", "--file", "--expression") for o, _ in values):
        return True
    glued = r"-[nErsuza]*[ef].|--(expression|file)=" if name in SED else r"-[^-efABCmgtTdDjM]*[ef].|--(expression|file|regexp)="
    return name in FILTERS | SED and any(re.match(glued, a) for a in args)


def asks_help(args, i, switches):
    """args[i]의 --help나 --dry-run이 정말 그 옵션인지. switches는 값을 받지 않는 옵션이다. 앞 단어가 값을 받는 옵션일 수 있으면 아니라고 본다."""
    before = args[i - 1] if i else ""
    if any(a.startswith("--help=") for a in args):
        return False
    alone = bool(switches and switches.fullmatch(before)) or before.startswith("--") and "=" in before
    return not (before.startswith("-") and not alone or re.search(rf"[${{*?\[{UNKNOWN}{CURRENT}]", before))


def split_values(args, takes):
    """(위치 인수, 옵션의 값). takes에 든 옵션은 다음 단어를 값으로 받는다. grep -rnA 3처럼 묶은 것도 본다."""
    plain, values, i = [], [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            plain += args[i:]
            break
        if not a.startswith("-") or a == "-":
            plain.append(a)
        elif a in takes or (re.fullmatch(r"-[a-zA-Z]{2,}", a) and "-" + a[-1] in takes):
            values.append((a, args[i] if i < len(args) else ""))
            i += 1
        elif "=" in a:
            values.append(tuple(a.split("=", 1)))
    return plain, values


def positional(words):
    """옵션을 뺀 명령. kubectl -n prod apply는 kubectl apply가 된다."""
    return [words[0], *split_values(words[1:], VALUES.get(words[0], set()) | COMMON_VALUES)[0]] if words else []


def python_module(args):
    """python -u -m harness처럼 모듈을 부르면 모듈 이름 다음의 자리. 아니면 0이다."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if re.fullmatch(r"-[a-zA-Z]*m", args[i]):
            return i + 2 if i + 1 < len(args) else 0
        i += 2 if args[i] in ("-W", "-X") else 1
    return 0


def through_runner(words):
    """npx, pnpm exec, yarn <도구>처럼 다른 도구를 부르는 앞부분을 벗긴다."""
    if not words:
        return words
    name, rest = words[0], None
    if name in RUNNERS:
        rest = words[1:]
    elif name in ("pnpm", "yarn", "npm", "bun"):
        plain = positional(words)[1:]
        if name == "yarn" and plain[:1] == ["workspace"] and len(plain) > 2:
            at = words.index(plain[1], words.index("workspace") + 1)
            return through_runner([name, *words[at + 1:]])
        if plain[:1] and (name, plain[0]) in RUNNER_PAIRS:
            rest = words[words.index(plain[0]) + 1:]
        elif plain[:1] and name != "npm" and plain[0] in TOOLS:
            rest = words[words.index(plain[0]):]
    elif name in ("uv", "poetry", "pipenv", "pdm", "rye") and words[1:2] == ["run"]:
        rest = words[2:]
        while rest and rest[0].startswith("-") and rest[0] != "-":
            rest = rest[2 if rest[0] in RUN_VALUES else 1:]
        return ["python", *rest] if rest[:1] == ["-"] else rest or words
    while rest and rest[0].startswith("-"):
        rest = rest[2 if rest[0] in ("-p", "--package") else 1:]
    if not rest:
        return words
    tool = re.sub(r"(?<=.)@[^/]*$", "", rest[0])
    return [PACKAGES.get(tool, tool), *rest[1:]]


SCRIPT = re.compile(r"\.(sh|bash|zsh|py|js|mjs|cjs|ts|rb|pl|ps1|bat|cmd)$", re.I)


def script_first(words):
    """bash -x scripts/deploy.sh처럼 스크립트를 부르는 앞부분을 벗긴다. 문법만 보는 bash -n과 코드를 바로 받는 -c는 그대로 둔다."""
    name = re.sub(r"(?i)\.exe$", "", re.split(r"[/\\]", words[0])[-1])
    shell = name in SHELLS | {"source", "."}
    if not shell and not re.fullmatch(r"(python[\d.]*|py|node|ruby|perl)", name):
        return words
    i = 1
    while i < len(words) and words[i].startswith(("-", "+") if shell else "-"):
        if re.fullmatch(r"-[a-zA-Z]*[cns][a-zA-Z]*|-" if shell else r"-[a-zA-Z]*[cemp][a-zA-Z]*|-", words[i]):
            return words
        i += 2 if re.fullmatch(r"-[a-zA-Z]*[oO]|--(rcfile|init-file)" if shell else r"-[WXr]", words[i]) else 1
    return words[i:] or words


def unit(words):
    """service api restart와 systemctl restart api.service를 systemctl restart api로 맞춘다."""
    if words[0] == "service" and len(words) == 3:
        words = ["systemctl", words[2], words[1]]
    return [re.sub(r"\.service$", "", w) for w in words] if words[0] == "systemctl" else words


def only_reads(args):
    """gh api가 읽기만 하는지. args는 변수를 채운 값이다."""
    if any(a in ("-X", "--method") and b.upper() == "GET" for a, b in zip(args, args[1:])) or any(re.fullmatch(r"(?i)-i?X=?GET|--method=GET", a) for a in args):
        return True
    return "graphql" in args and not re.search(rf"(?i)mutation|--input|=@|[{UNKNOWN}{LISTED}]", " ".join(args))


def matches(words, want):
    """words가 want로 시작하는 명령인지. 앞에 낀 옵션은 건너뛰고, 스크립트는 파일 이름으로 견준다."""
    if not words or not want:
        return False
    words, want = unit(script_first(words)), unit(script_first(want))
    if "/" in want[0] or SCRIPT.search(want[0]):
        words, want = [re.split(r"[/\\]", w[0])[-1:] + w[1:] for w in (words, want)]
    if words[:len(want)] == want:
        return True
    plain = positional(want)
    return positional(words)[:len(plain)] == plain and all(w in words for w in want if w.startswith("-"))


def repo_name(url):
    """origin 주소의 owner/repo. 견주기 쉽게 소문자로 준다."""
    parts = re.split(r"[/:\\]", re.sub(r"\.git$", "", url.strip().rstrip("/")))
    return "/".join(parts[-2:]).casefold() if len(parts) > 1 and all(parts[-2:]) else None


def registered(text):
    """프로젝트에 적은 배포나 유료 명령을 견줄 수 있는 모양으로 바꾼다."""
    return [through_runner(c.words) for c in parse(text) if c.words and c.name not in ("cd", "echo", "export", "set", "source", ".", "true")]


class Scan:
    """한 도구 호출을 앞에서부터 읽는다. cd, 변수, 브랜치 바꾸기를 따라간다."""

    def __init__(self, ctx):
        self.ctx, self.cwd, self.switched, self.vars = ctx, ctx.cwd, {}, {}
        self.lost, self.origins = False, {}  # 모르는 폴더로 옮겨 갔는지, 폴더마다 origin의 레포
        self.tops, self.listed = {}, []  # 치환 안에서 물어본 레포의 최상위, 앞에서 찾거나 읽은 파일
        self.notes = {}  # Q=$(cat <<EOF ...)로 담은 글
        self.said = ""  # 바로 앞 명령이 파이프로 넘길 수 있는 글
        self.shells, self.fed = [], {}  # 들어온 괄호마다 (번호, 그 밖의 폴더), 치환 안에서 cat에 준 글
        self.found, self.loops, self.braces, self.lister = {}, set(), None, ""  # 파이프마다 find가 찾는 이름, for의 변수

    def value(self, text):
        """같은 명령 안에서 정한 변수를 채운다. 모르는 변수는 모르는 값으로 바꾼다."""
        return re.sub(r"\$(?:\{(\w+)[^}]*\}|(\w+))", lambda m: self.vars.get(m[1] or m[2], UNKNOWN), text)

    def splat(self, arg):
        """변수를 채운 인수. PowerShell의 @params는 담아 둔 이름과 값을 옵션으로 푼다."""
        held = self.vars.get(arg[1:], "") if arg.startswith("@") else ""
        if not held.startswith("@{"):
            return [self.value(arg)]
        return [w for k, v in re.findall(r"""(\w+)\s*=\s*('[^']*'|"[^"]*"|[^\s;}]+)""", held) for w in (f"-{k}", self.value(v.strip("'\"")))]

    def path(self, text, base=None):
        text = self.value(re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/|$)", lambda m: self.ctx.home, text)).replace("\\", "/")
        if text == "-" or UNKNOWN in text:
            return base or self.cwd  # 모르면 있던 자리로 본다
        if re.match(r"/[A-Za-z]/", text) and re.match(r"[A-Za-z]:/", self.ctx.home):  # Git Bash의 /c/
            text = f"{text[1]}:{text[2:]}"
        if re.match(r"[A-Za-z]:/", text):  # Windows의 절대 경로
            return posixpath.normpath(text)
        return posixpath.normpath(posixpath.join(base or self.cwd, text))

    def closed(self, text, base=None):
        p = self.path(text, base).casefold()
        return any(p == c.casefold() or p.startswith(c.casefold().rstrip("/") + "/") for c in self.ctx.closed)

    def at(self, folder):
        """이 폴더가 든 프로젝트. 등록한 폴더가 아니면 origin 주소로 안다."""
        low = folder.casefold()
        return ([p for p in self.ctx.projects if any(low == d.casefold() or low.startswith(d.casefold().rstrip("/") + "/") for d in p.folders)]
                or [p for p in self.ctx.projects if p.repo.casefold() == self.origin(folder)])

    def origin(self, folder):
        if folder not in self.origins:
            self.origins[folder] = repo_name(self.ctx.origin(folder) or "")
        return self.origins[folder]

    def aimed(self, name, args, env, request=None):
        """GitHub를 부르는 명령이 향하는 프로젝트. 폴더와 적은 레포로 안다. 둘 다 모르거나 적은 레포를 읽을 수 없으면 모든 프로젝트로 본다."""
        found, names = self.at(self.cwd), []
        if name == "gh":
            given = next((e.split("=", 1)[1] for e in reversed(env) if e.startswith("GH_REPO=")), None) or self.vars.get("GH_REPO")
            names = [given] if given else []
            for path in api_paths(map(self.value, args)):
                owner, repo = path.split("/")[2:4]
                if not (owner in ("{owner}", ":owner") and repo in ("{repo}", ":repo")):  # 둘 다면 GH_REPO나 지금 폴더의 레포다
                    names.append(f"{owner}/{repo}")
            for i, a in enumerate(args):
                if a in ("-R", "--repo"):
                    names += args[i + 1:i + 2]
                elif m := re.match(r"--repo=(.+)|-R=?(.+)", a):
                    names.append(m[1] or m[2])
                elif m := re.match(r"(?:https?://github\.com/|git@github\.com:)([^/]+/[^/?#]+)", self.value(a)):
                    names.append(m[1])
        elif request:
            names = ["/".join(p.split("/")[2:4]) for p in map(api_path, filter(None, (web.github(u) for u, _ in request))) if p]
        if not names and (self.lost or not found and not self.origin(self.cwd)):
            return found if args[:1] == ["api"] and only_reads(list(map(self.value, args))) else self.ctx.projects
        for text in map(self.value, names):
            text = re.sub(r"\.git$", "", text.rstrip("/")).casefold()
            unclear = re.search(rf"[{UNKNOWN}{QUOTED}{LISTED}{CURRENT}${{}}:*]", text.split("://")[-1].replace("github.com:", ""))
            repo = "/".join(re.split(r"[/:]", text)[-2:])
            found += [p for p in self.ctx.projects if unclear or p.repo.casefold() == repo]
        return found

    def branch(self, folder):
        """이 명령 안에서 옮겨 간 브랜치. 없으면 실제 브랜치."""
        root = self.ctx.root(folder)
        for p in (folder, *map(str, PurePosixPath(folder).parents)):
            if p in self.switched:
                return self.switched[p]
            if p == root:
                break
        return self.ctx.branch(folder)

    def rules(self, cmd):
        """이 명령에 걸린 규칙 이름."""
        while self.shells and self.shells[-1][0] not in cmd.subshell:
            self.cwd, self.lost = self.shells.pop()[1]
        self.shells += [(n, (self.cwd, self.lost)) for n in cmd.subshell[len(self.shells):]]
        fed, top = self.fed.pop(cmd.level + 1, ""), self.tops.pop(cmd.level + 1, None)
        said, self.said = self.said if cmd.after else "", ""  # echo '...' | curl -d @-
        used = " ".join(cmd.words)
        kept = [t for k, t in self.notes.items() if re.search(rf"\$\{{?{k}\b", used)]
        body = " ".join([cmd.stdin or "", fed, said, *kept])
        if cmd.name in ("echo", "printf", "jq", "cat", "tee", "ConvertTo-Json") or cmd.name.startswith("@{"):
            self.said = " ".join([*map(self.value, cmd.words), body])[:200_000]
            if cmd.level:  # 한 명령에 $( )가 여럿일 수 있다
                self.fed[cmd.level] = f"{self.fed.get(cmd.level, '')} {self.said}"[:200_000]
        if not cmd.after:
            self.found.pop(cmd.level, None)
        for e in cmd.env if not cmd.words else [w for w in cmd.words[1:] if ASSIGN.match(w)] if cmd.name in ("export", "local", "readonly") else []:
            k, v = e.split("=", 1)
            self.notes.pop(k, None)
            if UNKNOWN in v and fed:
                self.notes[k] = fed
            # 지금 브랜치를 담아 두고 다른 브랜치로 옮기는 일이 흔해, 담을 때의 이름으로 적는다
            self.vars[k.rstrip("+")] = self.value(v).replace(CURRENT, (CURRENT in v and self.branch(self.cwd)) or CURRENT)
            if v == UNKNOWN and top:  # R=$(git rev-parse --show-toplevel)
                self.vars[k] = top
            if UNKNOWN in v and self.found.get(cmd.level + 1):  # f=$(ls .env*)
                self.vars[k.rstrip("+")] = " ".join(self.found[cmd.level + 1])
        if any(map(self.secret_arg, cmd.reads)) and cmd.name not in ("source", "."):
            yield "secret"
        if any(self.closed(p) for p in cmd.writes):
            yield "harness-files"
        if not cmd.words:
            return
        words = through_runner(cmd.words)
        if self.braces and cmd.level <= self.braces[0]:
            self.braces = None
        elif self.braces:  # ls .env* | xargs -I{} sh -c 'cat {}'
            words = [re.sub(r"\{\}|\$[@*0-9]|^%$", lambda _: self.braces[1], w) for w in words]
        if cmd.piped and cmd.name in SHELLS and self.found.get(cmd.level):
            self.braces = cmd.level, self.found[cmd.level][0]
        name, args = re.sub(r"(?i)\.exe$", "", words[0].rsplit("/", 1)[-1]), words[1:]
        filled = [w for a in args for w in self.splat(a)]
        request = web.call(name, filled, bool(cmd.after or cmd.stdin or cmd.reads)) or web.script(name, filled, body)
        # 배포 스크립트는 명령에 레포가 적혀 있지 않고, 배포할 커밋만 담은 폴더처럼 등록하지 않은 곳에서도 돈다. 그래서 어디서든 모든 프로젝트의 것과 견준다
        aimed = self.aimed(name, args, cmd.env, request) if name == "gh" or request else self.ctx.projects
        handed = self.found.get(cmd.level + 1, []) if self.takes_names(name, args) else []  # cat $(ls .env*)
        given = args + handed + (self.found.get(cmd.level, []) if cmd.piped else [])
        if self.secret(name, given):
            yield "secret-edit" if edits_in_place(name, given) else "secret"
        self.found[cmd.level] = self.names(name, args, cmd, self.found.get(cmd.level, []))
        if name == "read" and args:  # ls .env* | while read f
            self.vars.pop(args[-1], None)
            if self.found[cmd.level]:
                self.vars[args[-1]] = self.found[cmd.level][0]
        if name not in TEXT and (BYPASS & {a.split("=")[0] for a in args} or "--permission-mode=bypassPermissions" in args
                                 or ("--permission-mode" in args and "bypassPermissions" in args)):
            yield "bypass"
        if (name not in TEXT | READERS | SEARCHERS | SHELLS | {"git", "gh", "harness", "for", "find", "perl"} and (name != "orca" or "terminal" in args)
                and any(re.search(r"^allow-merge$|\bguard\W+allow-merge\b", self.value(a)) for a in args) and not {"--help", "-h"} & set(args)):
            yield "allow-merge"  # script나 orca terminal send처럼 다른 터미널로 넘기는 모양
        if name in WRITERS or name in SED and any(re.match(r"-[a-zA-Z]*i|--in-place", a) for a in args) or edits_in_place(name, args):
            targets = [a for a in args if not a.startswith("-")]
            if any(self.closed(p) for p in (targets[-1:] if name in ("cp", "rsync", "install") else targets)):
                yield "harness-files"
        if name == "git":
            yield from self.git(args)
        elif name == "gh":
            yield from self.gh(args, aimed, body)
        elif request:
            yield from self.http(request, args, aimed, body)
        elif re.fullmatch(r"(?i)(powershell|pwsh)(\.exe)?", name) and (at := next((i for i, a in enumerate(args) if re.fullmatch(r"(?i)-c(o(m(m(a(nd?)?)?)?)?)?", a)), None)) is not None:
            for c in parse(from_powershell(" ".join(args[at + 1:]).replace(QUOTED, "$")), cmd.level + 1, cmd.subshell):
                yield from self.rules(c)
        elif name == "harness":
            yield from self.harness(args)
        elif re.fullmatch(r"python[\d.]*(\.exe)?|py", name) and (at := python_module(args)) and args[at - 1] == "harness":
            yield from self.harness(args[at:])
        elif re.fullmatch(r"(?i)cd|pushd|chdir|sl|(set|push)-location", name) and args:
            if args[-1] == UNKNOWN and top:
                args = [top]
            to = self.value(re.sub(r"^(~|\$HOME|\$\{HOME\})(?=/|$)", lambda m: self.ctx.home, args[-1]))
            self.lost = to == "-" or UNKNOWN in to or self.lost and not re.match(r"[/\\]|[A-Za-z]:", to)
            self.cwd = self.path(args[-1])
        elif name == "find":
            yield from self.find(args, cmd.level)
        elif name in ("fd", "fdfind") and (at := next((i for i, a in enumerate(args) if a in ("-x", "--exec", "-X", "--exec-batch")), None)) is not None:
            names = self.names(name, args[:at], Command(args), [])
            inner = [w.replace("{}", names[0]) if names else w for w in args[at + 1:]] + ([] if any("{}" in a for a in args) else names)
            for c in expand([Command(inner, subshell=tuple(n for n, _ in self.shells))]):
                yield from self.rules(c)
        elif name == "for" and args:
            self.loops.add(args[0])
            self.vars.pop(args[0], None)
            if hidden := [w for a in args[2:] for w in self.value(a).split() if secret_file(w)] + handed:
                self.vars[args[0]] = hidden[0]
        elif name in ("ssh", "docker", "kubectl"):
            yield from self.remote(name, args, cmd.stdin)
        if name == "git" and args == ["rev-parse", "--show-toplevel"]:
            self.tops[cmd.level] = self.ctx.root(self.cwd) or self.cwd
        yield from self.money(name, [name, *args], words, aimed if name == "gh" else self.ctx.projects, self.scripts(name, words, cmd))
        if name in ("ls", "find", "fd", "echo", "printf", "cat", "realpath", "readlink", "for"):
            self.listed += [[v] for a in args for v in self.value(a).split() if SCRIPT.search(v)][:50]

    def scripts(self, name, words, cmd):
        """이름이 명령에 바로 적혀 있지 않은 스크립트. bash "$(ls */deploy.sh)", cat deploy.sh | bash, bash < deploy.sh를 알아본다."""
        rest = script_first([self.value(w) for w in words])
        runs = name in SHELLS and all(a.startswith("-") and not re.fullmatch(r"-[a-zA-Z]*[cn][a-zA-Z]*", a) for a in words[1:])
        held = self.listed if UNKNOWN in rest[0].rsplit("/", 1)[-1] or runs and (cmd.after or cmd.piped) else []
        return held + ([[self.value(r)] for r in cmd.reads] if runs or name == "ssh" else [])

    def find(self, args, level):
        """-exec 뒤의 명령. {} 자리에는 찾는 이름을 넣어 본다. 빼라고 한 이름은 찾는 이름이 아니다."""
        found, group = [], []
        for i, a in enumerate(args):
            if a in ("-name", "-iname", "-path") and args[i + 1:] and args[i - 1:i] not in (["!"], ["-not"]):
                group.append(args[i + 1] if a == "-path" else anywhere(args[i + 1]))
            elif a == "-prune":
                group = []
            elif a in ("-o", "-or"):
                found, group = found + group, []
        found += group
        for i, a in enumerate(args):
            if a in ("-exec", "-execdir", "-ok"):
                inner = []
                for w in args[i + 1:]:
                    if w in (";", "+"):
                        break
                    inner += found if w == "{}" else [w.replace("{}", found[0]) if found else w]
                for c in expand([Command(inner, subshell=tuple(n for n, _ in self.shells))]):
                    yield from self.rules(c)
        self.found[level] = found

    def remote(self, name, args, stdin):
        """다른 기기나 컨테이너에서 도는 명령. 폴더와 브랜치 규칙은 이 기기의 것이라 보지 않는다."""
        if name == "ssh":
            host = next((i for i, a in enumerate(args) if not a.startswith("-") and (not i or args[i - 1] not in SSH_VALUES)), len(args))
            rest = args[host + 1:]
            inner = parse(" ".join(rest).replace(QUOTED, "$"), 1)
            told = " ".join(rest).split()  # ssh h 'bash -s'
            if stdin and (not told or told[0].rsplit("/", 1)[-1] in SHELLS and "-c" not in told):
                inner += parse(stdin, 1)
        else:
            if "exec" not in args:
                return
            rest = args[args.index("exec") + 1:]
            if "--" in rest:
                rest = rest[rest.index("--") + 1:]
            else:
                while rest and rest[0].startswith("-"):
                    rest = rest[2 if rest[0] in DOCKER_VALUES else 1:]
                rest = rest[1:]
            inner = expand([Command(rest, stdin=stdin)], 1)
        scan = Scan(self.ctx)
        scan.vars = dict(self.vars)  # ssh h "cat $F"는 이쪽에서 채운 값으로 간다
        for c in inner:
            yield from (r for r in scan.rules(c) if r in ("secret", "secret-edit", "deploy", "paid"))
            if name == "ssh" and c.words and not only_looks(c.name, c.words[1:], {"--dry-run", "--help"}):
                script = c.words[1] if c.name in SHELLS and len(c.words) > 1 else c.words[0]
                if (c.name == "systemctl" and {"start", "stop", "restart", "reload"} & set(c.words)
                        or c.words[0].startswith("docker") and "compose" in " ".join(c.words[:2]) and {"up", "down", "restart"} & set(c.words)
                        or "deploy" in script.rsplit("/", 1)[-1]):
                    yield "deploy"

    def secret(self, name, args):
        if name == "printenv":
            return not args or any(secret_name(a) for a in args)
        if name == "env":
            return True  # 뒤에 명령이 있으면 이미 벗겨졌다
        if (name == "export" and "-p" in args) or (name in ("set", "export") and not args):
            return True
        if name in ("declare", "typeset") and re.fullmatch(r"-[px]*", "".join(args) or "-"):
            return True
        if name in ("echo", "printf") and any(secret_name(v) and v not in self.loops for a in args for v in re.findall(r"\$(?!\{\w+:?\+)\{?([A-Za-z_]\w*)", a)):
            return True
        if name in READERS:
            if name == "open" and "-R" in args:  # Finder에서 위치만 보여 준다
                return False
            return any(map(self.secret_arg, args))
        if name == "perl":
            reads, _, files = perl(args)
            return reads and any(map(self.secret_arg, files))
        if name in SEARCHERS:
            edits = name not in ("grep", "egrep", "fgrep", "rg", "ag")
            quiet = "qcl" if name in ("rg", "ag") else "qclL"  # rg의 -L은 링크를 따라가는 옵션이다
            if not edits and any(re.fullmatch(rf"-[a-zA-Z]*[{quiet}][a-zA-Z]*|--(quiet|count|files|files-with(out)?-match(es)?)", a) for a in args):
                return False
            if name == "jq":
                args = jq_files(args)
            plain, values = split_values(args, SEARCH_VALUES.get(name, GREP_VALUES))
            given = script_given(name, args, values)
            globs = [v for o, v in values if o in ("-g", "--glob", "--iglob", "--include") and not v.startswith("!")]
            return any(map(self.secret_arg, plain[0 if given else 1:] + globs))
        return False

    def names(self, name, args, cmd, before):
        """다음 명령에 넘겨줄 이름 가운데 비밀값 파일. ls .env* | xargs cat을 알아본다."""
        rows = []
        if name in ("ls", "echo", "printf"):
            rows = [w for a in args if not a.startswith("-") for w in self.value(a).split()]
        elif name in ("fd", "fdfind"):
            rows = [anywhere(q) for a in split_values(args, FD_VALUES)[0] for q in [a, *shapes(a)]]
        elif name == "git" and "ls-files" in args:
            rows = [a for a in split_values(args[args.index("ls-files") + 1:], {"-x", "--exclude", "-X", "--exclude-from"})[0] if not git_excluded(a)]
        elif name in FILTERS:
            plain, values = split_values(args, GREP_VALUES)
            patterns = [self.value(v) for o, v in values if o in ("-e", "--regexp")]
            patterns, files = (patterns, plain) if patterns else (list(map(self.value, plain[:1])), plain[1:])
            if any(re.fullmatch(r"-[a-zA-Z]*l[a-zA-Z]*|--(files|files-with-matches|name-only)", a) for a in args):
                rows = files + [anywhere(v) for o, v in values if o in ("-g", "--glob", "--iglob", "--include") and not v.startswith("!")]
            elif cmd.after and not files and not any(re.fullmatch(r"-[a-zA-Z]*[rRcq][a-zA-Z]*|--(recursive|count|quiet)", a) for a in args):
                if before or any(re.fullmatch(r"-[a-zA-Z]*v[a-zA-Z]*|--invert-match", a) for a in args):
                    return picks(patterns, args, before)
                # 어떤 이름에서 고르는지 모르면 패턴으로 짐작한다. ls가 낸 이름에는 폴더가 없다
                rows = [q if self.lister == "ls" else anywhere(q) for p in patterns for q in shapes(p)]
                rows = [r + "*" if secret_file(r) and re.search(r"(^|/)\.env$", r) and not re.search(r"env[$" + QUOTED + "]$", patterns[0]) else r for r in rows]  # .env.local도 고른다
            else:
                return []
        elif cmd.after and name not in NO_NAMES:
            return list(map(anywhere, before)) if name in ("realpath", "readlink") else before
        self.lister = "" if cmd.piped or any(re.search(r"[*?\[]", a) for a in args) else name
        return [r for r in map(self.value, rows) if secret_file(r)] + (before if cmd.piped and name not in NO_NAMES else [])

    def takes_names(self, name, args):
        """$( )의 결과를 파일 이름으로 받는지. grep의 첫 인수는 찾을 글자다."""
        if name in FILTERS:
            plain, values = split_values(args, GREP_VALUES)
            args = plain if script_given(name, args, values) else plain[1:]
        return any(UNKNOWN in a and LISTED not in a for a in args)

    def secret_arg(self, text):
        """변수를 채운 뒤 비밀값 파일인지 본다. 따옴표 없는 변수에는 이름이 여럿 들어 있을 수 있다."""
        text, whole = self.value(text), text
        return any(map(secret_file, text.split() if "$" in whole else [text]))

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
        if args[:1] == ["--help"] or args == ["-h"]:
            return
        if self.closed(folder) and sub not in GIT_READ:
            yield "harness-files"
        if sub in GIT_SHOW and shows_content(sub, args):
            if any(map(git_secret, (a[2:] if a.startswith("-L") else a for a in args if not a.startswith("-") or a.startswith("-L")))):
                yield "secret"
        if sub == "grep" and self.git_grep(args):
            yield "secret"
        if any(o.startswith("--no-veri") and "--no-verify".startswith(o) for o in options(args, "mFCct")) or (sub == "commit" and any("n" in o for o in shorts(args, "mFCctSu"))):
            yield "bypass"
        if sub in ("switch", "checkout"):
            names = [self.value(a) for a in args if not a.startswith("-")]
            tracks = {"-t", "--track"} & set(args) and len(names) == 1
            if tracks:
                names = [names[0].split("/", 1)[-1]]
            moves = sub == "switch" or tracks or {"-b", "-B"} & set(args) or len(names) == 1 and (
                names[0] in self.protected(self.at(folder)) or self.ctx.is_branch(folder, names[0]))
            if names and moves and "--" not in args:
                self.switched[folder] = names[0]
        if sub == "worktree" and args[:1] == ["add"]:
            plain, values = split_values(args[1:], {"-b", "-B", "--reason"})
            made = next((v for o, v in values if o in ("-b", "-B")), None) or (plain[1] if len(plain) > 1 else None)
            if plain:
                self.switched[self.path(plain[0], folder)] = made or posixpath.basename(plain[0])
        if sub == "push" and self.protected_push(args, folder):
            yield "protected-push"
        if sub == "push" and any(a in ("heroku", "production", "dokku") for a in args[:3]):
            yield "deploy"

    def git_grep(self, args):
        """추적하는 비밀값 파일의 내용을 보여 주는 검색. 파일 이름이나 개수만 보여 주면 아니다. -O는 찾은 파일을 통째로 연다."""
        names, pager, given = set(), False, False
        plain, args = [], list(args)
        while args:
            a = args.pop(0)
            if a == "--":
                plain += args
                break
            if not a.startswith("-") or a == "-":
                plain.append(a)
            elif a.startswith("--"):
                pager = pager or a.startswith("--op")
                name = a[5:] if a.startswith("--no-") else a[2:]
                name = NAMES_ONLY.get("--" + name, name)
                if name in NAMES_ONLY.values():
                    names = names - {name} if a.startswith("--no-") else names | {name}
                if a in GIT_GREP_VALUES:
                    args = args[1:]
            else:  # 묶은 옵션은 값을 받는 글자에서 끝나고, 뒤에 붙은 것이 없으면 다음 단어가 값이다
                flags, takes, value = re.match(r"-([^efABCmO]*)([efABCmO]?)(.*)", a, re.S).groups()
                names = names | {NAMES_ONLY["-" + c] for c in flags if c in "qclL"}
                pager, given = pager or takes == "O", given or takes in ("e", "f")
                if takes and takes != "O" and not value:
                    args = args[1:]
        return (pager or not names) and any(map(git_secret, plain[0 if given else 1:]))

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
        if "--tags" in flags and not names[1:]:
            return False  # 태그만 올린다
        current = self.branch(folder)
        targets = []
        for ref in names[1:] or [current or ""]:
            ref = re.sub(r"^refs/heads/", "", self.value(ref).lstrip("+").rsplit(":", 1)[-1])
            targets.append(current or "" if ref in ("HEAD", "@", CURRENT, UNKNOWN) else ref)
        return any(t in self.protected(self.at(folder)) for t in targets)

    def protected(self, aimed):
        return self.ctx.protected | {p.base for p in aimed}

    def gh(self, args, aimed=(), given=""):
        plain, method, i = [], None, 0
        while i < len(args):
            a = args[i]
            if (a == "--help" or a == "-h" and plain[:1] != ["auth"]) and asks_help(args, i, MERGE_SWITCHES if plain[:2] == ["pr", "merge"] else None):  # auth의 -h는 호스트를 받는다
                return
            if a == "--":
                plain += args[i + 1:]
                break
            if a in GH_VALUES and plain[:1] != ["auth"]:
                i += 1
            elif a in ("-X", "-iX", "--method"):
                i += 1
                method = args[i].upper() if i < len(args) else None
            elif m := re.fullmatch(r"(?:-i?X=?|--method=)(\w+)", a):
                method = m[1].upper()
            elif not a.startswith("-"):
                plain.append(a)
            i += 1
        if plain[:2] == ["auth", "token"] or (plain[:2] == ["auth", "status"] and {"-t", "--show-token"} & set(args)):
            yield "secret"
        if plain[:2] == ["pr", "checkout"]:
            self.switched[self.cwd] = "(PR)"
        if plain[:2] == ["pr", "merge"]:
            yield "merge"
        if plain[:2] == ["workflow", "run"] and DEPLOY_WORDS.search(" ".join(plain[2:])):
            yield "deploy"
        if plain[:1] == ["api"]:
            text = " ".join(args)
            if "graphql" in plain:  # 변수나 heredoc으로 준 질의도 본다
                text = " ".join([text, *map(self.value, args), given])
            sends = method not in (None, "GET") or (method is None and any(re.match(r"-[fF]|--(raw-)?field|--input", a) for a in args))
            if sends and re.search(r"/pulls/[^/\s]+/merge\b|/merges\b", text) or GRAPHQL_MERGE.search(text):
                yield "merge"
            ref = re.search(r"/git/refs/heads/([^\s?]+)", text)
            if sends and ref and ref[1] in self.protected(aimed):
                yield "protected-push"
            paths = api_paths(map(self.value, args))
            if sends and api_deploys(paths, [a for a in args if not api_path(self.value(a))]) or "graphql" in plain and GRAPHQL_DEPLOY.search(text):
                yield "deploy"

    def http(self, request, args, aimed, given):
        """curl 같은 도구로 GitHub API를 직접 부르는 명령."""
        found = [(p, sends) for u, sends in request if (p := web.github(u))]
        paths = [path for p, sends in found if sends and (path := api_path(p))]
        if any(re.fullmatch(r"/graphql/?", p, re.I) for p, _ in found):
            text = " ".join([*args, *map(self.value, args), given])
            if GRAPHQL_MERGE.search(text):
                yield "merge"
            if GRAPHQL_DEPLOY.search(text):
                yield "deploy"
        if any(API_MERGE.search(p) for p in paths):
            yield "merge"
        if any((m := re.search(r"/git/refs/heads/(.+)", p, re.I)) and m[1].rstrip("/") in self.protected(aimed) for p in paths):
            yield "protected-push"
        if api_deploys(paths, [*(a for a in args if not web.github(self.value(a))), given]):
            yield "deploy"

    def harness(self, args):
        args = [self.value(a) for a in args]
        pair = tuple(a for a in args if not a.startswith("-"))[:2]
        if pair == ("guard", "uninstall") and not {"--help", "-h"} & set(args):
            yield "uninstall"
        if pair == ("guard", "allow-merge") and not {"--help", "-h"} & set(args):
            yield "allow-merge"
        if pair == ("task", "merge") and self.ctx.merge_deploys:
            if any(n in self.ctx.merge_deploys or re.search(rf"[{UNKNOWN}{QUOTED}{LISTED}{CURRENT}{{}}]", n) for n in args):
                yield "deploy"
        if self.ctx.worker and args and args[0] not in HARNESS_READ and pair not in HARNESS_READ_PAIRS and "--help" not in args:
            yield "worker-harness"

    def money(self, name, words, original, aimed=(), scripts=()):
        """운영 배포와 유료 서비스."""
        args = words[1:]
        if only_looks(name, args, {"--dry-run", "--dryrun", "--help"}) or (name == "make" and "-n" in args):
            return
        plain = positional(words)[1:]
        filled = [v for w in original for v in (self.value(w).split() if w.startswith("$") else [self.value(w)])]  # D=scripts/deploy.sh; bash $D
        for rule, own in (("deploy", [*self.ctx.deploy, *(t for p in aimed for t in p.deploy)]), ("paid", [*self.ctx.paid, *(t for p in aimed for t in p.paid)])):
            if any(matches(w, want) for text in own for want in registered(text) for w in (original, words, filled, *scripts)):
                yield rule
        if name != "rsync" and only_looks(name, args, {"-h"}):  # rsync의 -h는 크기를 읽기 쉽게 보여 준다. 등록한 스크립트에서는 호스트를 받는 옵션일 수 있어 위에서 먼저 본다
            return
        down = name == "aws" and plain[:2] == ["s3", "sync"] and plain[2:] and plain[2].startswith("s3://") and not any(
            p.startswith(("s3://", UNKNOWN, "$")) for p in plain[3:])
        for rule, known in (("deploy", DEPLOY), ("paid", PAID)):
            if not down and any(matches(words, c.split()) for c in known):
                yield rule
        prod = {"--prod", "--production", "--target=production"} & set(args) or ("--target", "production") in zip(args, args[1:])
        if name == "vercel" and prod and plain[:1] not in [[c] for c in ("logs", "ls", "list", "inspect", "env", "build", "pull", "link", "domains")]:
            yield "deploy"
        if name == "eas" and plain[:1] == ["update"] and re.search(r"(--branch|--channel)[ =]prod", " ".join(args)):
            yield "deploy"
        if name in ("npm", "pnpm", "yarn", "bun"):
            script = (plain[1:2] if plain[:1] in (["run"], ["run-script"]) else plain[:1] if name != "npm" else [""]) or [""]
            if re.search(r"(^|[:_-])deploy($|[:_-])", script[0]):
                yield "deploy"
        if name == "make" and any(re.search(r"(^|-)deploy($|-)", a) for a in plain):
            yield "deploy"
        if name in ("scp", "rsync") and plain and re.match(r"[^/\s]+:", plain[-1]):
            yield "deploy"


def api_deploys(paths, others):
    """배포를 승인하거나 시작하는 주소인지. 워크플로 실행은 이름이나 입력에 배포를 뜻하는 단어가 있을 때만이다."""
    starts = any(API_START.search(p) for p in paths) and DEPLOY_WORDS.search(" ".join([*(p.split("/", 4)[-1] for p in paths), *others]))
    return bool(starts or any(API_DEPLOY.search(p) for p in paths))


def api_path(text):
    """gh api가 받는 레포 주소를 /repos/<owner>/<repo>/... 모양으로 맞춘다. 레포 주소가 아니면 빈 글이다."""
    text = re.sub(r"^https?://[^/]+(/api/v3)?", "", text).split("?")[0].split("#")[0]
    if m := re.match(rf"[^/=]*{UNKNOWN}[^/=]*(?=/|$)(?:/repos(?=/))?(.*)", text):  # 앞부분이 모르는 변수다
        text = m[1] if re.match(r"/[^/]+/[^/]+/", m[1]) and "/repos/" in text else f"/{UNKNOWN}/{UNKNOWN}{m[1]}"
        return f"/repos{text}"
    text = "/" + text.lstrip("/")
    text = re.sub(rf"(?i)^/repos/[^/]*{UNKNOWN}[^/]*(?=/(actions|deployments|releases|dispatches)(/|$))", f"/repos/{UNKNOWN}/{UNKNOWN}", text)
    if m := re.match(r"/repositories/([^/]+)(.*)", text, re.I):  # 번호로는 어느 레포인지 모른다
        return f"/repos/{UNKNOWN}/{m[1]}{m[2]}"
    return text if re.match(r"/repos/[^/]+/[^/]+", text, re.I) else ""


def api_paths(args):
    """gh api가 부르는 레포 주소들. 옵션의 값으로 준 글은 주소로 보지 않는다."""
    args = list(args)
    if "api" not in args:
        return []
    rest = [a for a in args[args.index("api") + 1:] if not re.fullmatch(r"-i?X=?\w+", a) or a == "-iX"]  # -XPATCH의 H는 -H가 아니다
    plain, _ = split_values(rest, API_VALUES)
    return [p for p in map(api_path, plain) if p]


def only_looks(name, args, flags):
    """도움말이나 연습 실행이라 배포하지 않는지. gh release create v1 --notes --help는 정말 배포한다."""
    takes = VALUES.get(name, set()) | COMMON_VALUES | DEPLOY_VALUES | DEPLOY_SHORTS.get(name, set())
    if any(re.fullmatch(r"--(help|dry-?run)=(false|none)", a) for a in args):
        return False
    skip = False
    for a in args:
        if skip:
            skip = False
        elif a in flags or "--dry-run" in flags and a.startswith("--dry-run="):
            return True
        else:
            skip = a in takes or name in ("rsync", "scp") and bool(re.fullmatch(r"-[a-zA-Z]{2,}", a)) and "-" + a[-1] in takes
    return False


def jq_files(args):
    """jq에서 이름과 값을 받는 옵션을 뺀다. 파일을 읽는 옵션은 파일을 남긴다."""
    out, i = [], 0
    while i < len(args):
        if args[i] in ("--arg", "--argjson"):
            i += 3
        elif args[i] in ("--slurpfile", "--rawfile"):
            out += [".", *args[i + 2:i + 3]] if not out else args[i + 2:i + 3]
            i += 3
        else:
            out.append(args[i])
            i += 1
    return out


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
                    skip = i == len(a) - 2 and c not in "Su"  # 값을 붙여서만 받는다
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
    if isinstance(data.get("command"), str) and not tool.startswith("mcp__"):  # Bash, PowerShell, Monitor
        scan = Scan(ctx)
        found = [r for cmd in parse(data["command"]) for r in scan.rules(cmd)]
        if tool == "PowerShell":  # 그대로 읽은 것에 더해, PowerShell 문법을 풀어서도 읽는다
            scan = Scan(ctx)
            found += [r for cmd in parse(from_powershell(data["command"])) for r in scan.rules(cmd)]
        return found
    file = data.get("file_path") or data.get("notebook_path") or data.get("path") or ""
    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return ["harness-files"] if file and Scan(ctx).closed(file) else []
    if tool == "Grep" and data.get("output_mode") == "content" and secret_file(str(data.get("glob") or "")):
        return ["secret"]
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


def outline(command):
    """기록에 남길 명령의 뼈대. 인수에는 비밀값이 있을 수 있어 이름만 남긴다."""
    parts = []
    for c in parse(command):
        if c.words:
            words, rest = [c.name], c.words[1:]
            while rest and rest[0].startswith("-"):
                o = rest.pop(0)
                if o in VALUES.get(c.name, set()) | COMMON_VALUES:
                    rest = rest[1:]
                elif "=" not in o:
                    rest = []  # 값을 받는 옵션인지 몰라 다음 단어를 남기지 않는다
            if c.name in VALUES and c.name not in ("rsync", "scp") or c.name in ("harness", "orca"):
                words += rest[:1]
            parts.append(" ".join(w if re.fullmatch(r"[\w.@:-]{1,30}", w) else "?" for w in words))
    return "; ".join(parts)
