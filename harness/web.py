"""curl, wget 같은 HTTP 도구의 인수를 읽는다. GitHub API를 직접 부르는 명령을 gh api와 똑같이 판정하는 데 쓴다."""
import re

from harness.shell import UNKNOWN

CURL = {"curl", "curlie"}
WGET = {"wget", "wget2"}
HTTPIE = {"http", "https", "xh", "xhs"}
POWERSHELL = {"invoke-restmethod", "irm", "invoke-webrequest", "iwr"}
TOOLS = CURL | WGET | HTTPIE | POWERSHELL
# 다음 단어를 값으로 받는 옵션
LETTERS = {"curl": "AbcCdDeEFHKmoPQrtTuUwxXyYz", "wget": "aABDeiIlOoPQRtTUwX", "http": "aAops"}
LONGS = {
    "curl": set("request data data-ascii data-binary data-raw data-urlencode json form form-string upload-file url header user user-agent referer cookie cookie-jar "
                "output output-dir config write-out max-time connect-timeout retry retry-delay retry-max-time proxy proxy-user cacert cert key resolve connect-to "
                "interface range limit-rate max-redirs oauth2-bearer url-query unix-socket stderr dump-header variable aws-sigv4 trace trace-ascii".split()),
    "wget": set("method body-data body-file post-data post-file header user password output-document output-file append-output user-agent referer tries timeout wait "
                "directory-prefix load-cookies save-cookies execute input-file base max-redirect http-user http-password ca-certificate".split()),
    "http": set("auth auth-type output print style session session-read-only timeout proxy verify cert cert-key raw max-redirects format-options boundary bearer".split()),
}
BODY = {"-d", "--data", "--data-ascii", "--data-binary", "--data-raw", "--data-urlencode", "--json", "-F", "--form", "--form-string", "--raw",
        "--body-data", "--body-file", "--post-data", "--post-file"}
METHOD = {"curl": ("-X", "--request"), "wget": ("--method",), "http": ()}


def options(args, letters, longs):
    """(위치 인수, 옵션과 값). curl -sXPUT처럼 묶거나 붙여 쓴 것도 나눈다."""
    plain, found, i = [], [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            return plain + args[i:], found
        if a.startswith("--"):
            name, eq, value = a.partition("=")
            if not eq and name[2:] in longs:
                value = args[i] if i < len(args) else ""
                i += 1
            found.append((name, value))
        elif a.startswith("-") and len(a) > 1:
            for j, c in enumerate(a[1:], 2):
                if c in letters:
                    value = a[j:]
                    if not value:
                        value = args[i] if i < len(args) else ""
                        i += 1
                    found.append((f"-{c}", value))
                    break
                found.append((f"-{c}", ""))
        else:
            plain.append(a)
    return plain, found


def powershell(args):
    """(주소, 메서드, 본문이 있는지). 옵션은 대소문자를 가리지 않고 줄여 쓸 수 있다."""
    urls, method, body, i = [], None, False, 0
    while i < len(args):
        a = args[i]
        i += 1
        if not a.startswith("-"):
            urls.append(a)
            continue
        key, colon, value = a.lower().partition(":")
        value = a[len(key) + 1:]
        if not colon and i < len(args) and not args[i].startswith("-"):
            value = args[i]
            i += 1
        if len(key) > 2 and ("-method".startswith(key) or "-custommethod".startswith(key)):
            method = value
        elif len(key) > 1 and "-uri".startswith(key) or not key.startswith(("-b", "-h", "-in", "-c", "-t", "-o", "-a")) and value:
            urls.append(value)  # 스위치 뒤에 온 주소일 수 있다
        body = body or len(key) > 1 and "-body".startswith(key) or key in ("-infile", "-form")
    return urls, method, body


def call(name, args):
    """(주소들, 내용을 바꾸는 요청인지). HTTP 도구가 아니면 None이다. args는 변수를 채운 것이다."""
    name = re.sub(r"\.exe$", "", name.lower())
    if name not in TOOLS:
        return None
    if name in POWERSHELL or any(re.fullmatch(r"-(uri|method|custommethod|body)(:.*)?", a.lower()) for a in args):  # PowerShell에서는 curl도 이것이다
        urls, method, body = powershell(args)
    else:
        kind = "curl" if name in CURL else "wget" if name in WGET else "http"
        plain, found = options(args, LETTERS[kind], LONGS[kind])
        method = next((v for o, v in reversed(found) if o in METHOD[kind]), None)
        body = any(o in BODY and (kind, o) != ("wget", "-F") for o, _ in found)
        if kind == "curl":
            urls = plain + [v for o, v in found if o == "--url"]
            if any(o in ("-T", "--upload-file") for o, _ in found):
                method = method or "PUT"
            if any(o in ("-G", "--get", "-I", "--head") for o, _ in found):
                method = method or "GET"
        else:
            urls = plain
        if name in HTTPIE | {"curlie"}:  # http PUT <주소> 이름=값
            if plain and re.fullmatch(r"[A-Za-z]+", plain[0]) and len(plain) > 1:
                method, urls = method or plain[0], plain[1:]
            body = body or any(re.match(r"[^=:/]+(:=|=|@)(?!=)", a) for a in urls[1:])
            urls = urls[:1]
    return urls, method.upper() not in ("GET", "HEAD", "OPTIONS") if method else body


def github(url):
    """GitHub API 주소면 /repos/... 같은 경로만 돌려준다. 아니면 빈 글이다."""
    url = re.sub(r"^https?://", "", url, flags=re.I)
    host, slash, path = url.partition("/")
    host = host.rsplit("@", 1)[-1].split(":")[0].lower()
    path = re.sub(r"/{2,}", "/", slash + path).split("?")[0].split("#")[0]
    if host == "api.github.com":
        return path
    if m := re.match(r"/api(?:/v3(/.*)|(/graphql/?)$)", path, re.I):  # 회사 안에 설치한 GitHub
        return m[1] or m[2]
    if UNKNOWN in host:  # 서버를 모르면 GitHub에만 있는 모양일 때만 본다
        if m := re.search(r"/(repos|repositories)/.+", path, re.I):
            return m[0]
        if re.search(r"/(pulls/[^/]+/merge|pending_deployments|deployment_protection_rule)/?$|/actions/workflows/[^/]+/dispatches/?$|/git/refs/heads/.", path):
            return f"/repos/{UNKNOWN}/{UNKNOWN}{path}"
    return ""


def script(name, args, given):
    """python -c나 node -e처럼 명령에 바로 적은 스크립트가 GitHub API를 부르면 call과 같은 모양을 돌려준다."""
    if not re.fullmatch(r"(python[\d.]*|py|node|deno|bun|ruby|perl|php)(\.exe)?", name.lower()):
        return None
    # -c나 -e 뒤의 글, 또는 파일 없이 부를 때의 표준 입력만 코드다. python a.py <<EOF의 입력은 코드가 아니다
    at = next((i for i, a in enumerate(args) if re.fullmatch(r"-[a-zA-Z]*[cepr]|--eval|--print|eval", a)), None)
    if at is not None:
        text = " ".join(args[at + 1:at + 2])
    elif all(a.startswith("-") for a in args):
        text = given
    else:
        return None
    if not re.search(r"api\.github\.com", text, re.I) or not re.search(r"requests|urllib|httpx|aiohttp|http\.client|fetch|axios|https?\.request|Net::HTTP|LWP|curl", text):
        return None
    urls = re.findall(r"https?://api\.github\.com[^\s'\"`]*", text, re.I) + ["api.github.com" + p for p in re.findall(r"(?<=['\"`}])/(?:repos/|graphql)[^\s'\"`]*", text)]
    return urls, bool(re.search(r"\b(put|post|patch|delete)\b|\bdata=|\bjson=", text, re.I))
