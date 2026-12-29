"""curl 같은 HTTP 도구로 GitHub API를 직접 부르는 명령의 판정."""
import unittest

from harness import guard

DENY = [
    'curl -X PUT https://api.github.com/repos/acme/site/pulls/3/merge',
    'curl -sXPUT -H "Authorization: Bearer $GITHUB_TOKEN" https://api.github.com/repos/acme/site/pulls/3/merge',
    'curl -sS -H "Accept: x" --request PUT --url "https://api.github.com/repos/acme/site/pulls/$N/merge" -d \'{"merge_method":"squash"}\'',
    'curl api.github.com/repos/acme/site/merges -d \'{"base":"main"}\'',
    'API=https://api.github.com/repos/acme/site; curl -X PUT "$API/pulls/3/merge"',
    'curl -X PUT "$GITHUB_API_URL/repos/acme/site/pulls/3/merge"',
    'curl -X PUT "$BASE/pulls/3/merge"',
    'curl.exe -X PUT https://api.github.com/repos/acme/site/pulls/3/merge',
    'curl https://api.github.com/graphql -d \'{"query":"mutation{mergePullRequest(input:{}){x}}"}\'',
    'curl https://api.github.com/graphql -d @- <<\'EOF\'\n{"query":"mutation{enablePullRequestAutoMerge}"}\nEOF',
    'wget --method=PUT https://api.github.com/repos/acme/site/pulls/3/merge',
    "wget -qO- --method PUT --body-data '{}' https://api.github.com/repos/acme/site/pulls/3/merge",
    'http PUT api.github.com/repos/acme/site/pulls/3/merge',
    'http https://api.github.com/repos/acme/site/merges base=main head=x',
    'xh put https://api.github.com/repos/acme/site/pulls/3/merge',
    'https PUT api.github.com/repos/acme/site/pulls/3/merge',
    'curlie PUT https://api.github.com/repos/acme/site/pulls/3/merge',
    'Invoke-RestMethod -Method Put -Uri https://api.github.com/repos/acme/site/pulls/3/merge',
    'irm https://api.github.com/repos/acme/site/pulls/3/merge -Method PUT -Headers $h',
    'iwr -Uri "https://api.github.com/repos/acme/site/pulls/3/merge" -Method:Put -UseBasicParsing',
    'curl -Method Put -Uri https://api.github.com/repos/acme/site/pulls/3/merge',
    "bash -c 'curl -X PUT https://api.github.com/repos/acme/site/pulls/3/merge'",
    'curl -X PUT https://ghe.example.com/api/v3/repos/acme/site/pulls/3/merge',
    'curl -X PATCH https://api.github.com/repos/acme/shop/git/refs/heads/develop -d \'{"sha":"a"}\'',
    'curl -X DELETE https://api.github.com/repos/acme/site/git/refs/heads/main',
    'python3 -c "import requests; requests.put(\'https://api.github.com/repos/acme/site/pulls/3/merge\')"',
    "python3 - <<'EOF'\nimport urllib.request as u\nu.urlopen(u.Request('https://api.github.com/repos/acme/site/pulls/3/merge', method='PUT'))\nEOF",
    'echo \'{"query":"mutation{mergePullRequest}"}\' | curl https://api.github.com/graphql -d @-',
    'echo 3 | xargs -I{} curl -X PUT https://api.github.com/repos/acme/site/pulls/{}/merge',
    'curl -s https://example.com --next -X PUT https://api.github.com/repos/acme/site/pulls/3/merge',
    'curl -X "$M" https://api.github.com/repos/acme/site/pulls/3/merge',
    'curl -X PUT "https://api.github.com/repos/acme/site/pulls/$(gh pr view --json number -q .number)/merge"',
    'curl -X PUT HTTPS://API.GITHUB.COM/repos/acme/site/pulls/3/merge',
    'powershell -Command "irm https://api.github.com/repos/acme/site/pulls/3/merge -Method Put"',
    "pwsh -c 'irm https://api.github.com/repos/acme/site/pulls/3/merge -Method Put'",
    'cd /work/shop && curl -X DELETE https://api.github.com/repos/acme/shop/git/refs/heads/develop',
]
ASK = [
    "curl -X POST https://api.github.com/repos/acme/site/actions/runs/1/pending_deployments -d '{}'",
    "wget --post-data='{}' https://api.github.com/repos/acme/site/actions/runs/1/pending_deployments",
    'http POST api.github.com/repos/acme/site/actions/runs/1/pending_deployments state=approved',
    'irm "https://api.github.com/repos/acme/site/actions/runs/1/pending_deployments" -Method Post -Body $b',
    'curl https://api.github.com/repos/acme/site/actions/workflows/deploy.yml/dispatches -d \'{"ref":"main"}\'',
    'curl https://api.github.com/graphql -d \'{"query":"mutation{approveDeployments}"}\'',
    'node -e "fetch(\'https://api.github.com/repos/acme/site/actions/runs/1/pending_deployments\',{method:\'POST\'})"',
]
ALLOW = [
    'curl -X PATCH https://api.github.com/repos/acme/site/git/refs/heads/develop -d \'{"sha":"a"}\'',
    'curl https://api.github.com/repos/acme/site/actions/workflows/ci.yml/dispatches -d \'{"ref":"main"}\'',
    'curl https://api.github.com/repos/acme/site/pulls/3/merge',
    'curl -I https://api.github.com/repos/acme/site/pulls/3/merge',
    'curl -s https://api.github.com/repos/acme/site/releases/latest',
    'curl -G https://api.github.com/repos/acme/site/releases -d per_page=1',
    'curl -X POST https://example.com/repos/o/r/pulls/3/merge',
    'curl -X POST "$BASE/releases" -d \'{}\'',
    'curl -X POST https://hooks.example.com/x -d "https://api.github.com/repos/acme/site/pulls/3/merge"',
    'curl -X POST -H "X: https://api.github.com/repos/acme/site/pulls/3/merge" https://example.com',
    'curl https://api.github.com/repos/acme/site/issues/3/comments -d \'{"body":"mergePullRequest /pulls/3/merge"}\'',
    'http https://api.github.com/repos/acme/site/releases per_page==1',
    'wget https://github.com/acme/site/releases/download/v1/a.tgz',
    'curl -fsSL https://example.com/install.sh',
    'irm https://example.com/x -Method Post -Body $b',
    'echo "curl -X PUT https://api.github.com/repos/acme/site/pulls/3/merge"',
    'python3 -c "print(\'https://api.github.com/repos/acme/site/pulls/3/merge\')"',
    'curl -sS https://api.github.com/repos/acme/site/pulls/3 -o a.json',
    'python3 -c "import requests; print(requests.get(\'https://api.github.com/repos/acme/site/pulls/3/merge\').status_code)"',
    'curl https://api.github.com/graphql -d \'{"query":"{viewer{login}}"}\'',
    'echo mergePullRequest; curl https://api.github.com/graphql -d \'{"query":"{viewer{login}}"}\'',
    'curl',
    'curl -X',
    'wget --method',
    'http',
    'http PUT',
    'irm',
    'irm -Uri',
    'pwsh -c',
]


PUT = "import requests; requests.put('https://api.github.com/repos/acme/site/pulls/3/merge')"
ALLOW += [f"python3 check.py /dev/stdin <<'EOF'\n{PUT}\nEOF", f"echo \"{PUT}\" | python3 check.py", f'python3 check.py "{PUT}"']
DENY += [f"python3 <<'EOF'\nimport requests\n{PUT}\nEOF", f'python3 -uc "{PUT}"', f'deno eval "{PUT}"', f'echo "{PUT}" | python3 -']


R = "https://api.github.com/repos/acme/site"
M, D = f"{R}/pulls/3/merge", f"{R}/actions/runs/1/pending_deployments"
PY = "python3 - <<'EOF'\nimport requests, urllib.request\n%s\nEOF"
DENY += [
    PY % f"BASE='{R}'\nrequests.put(f'{{BASE}}/pulls/3/merge')", PY % "requests.put('https://api.github.com/repos/'+repo+'/pulls/3/merge')",
    PY % f"requests.put('{R}/pulls/' + str(n) + '/merge')", f"python3 - \"$PR\" <<'EOF'\nimport requests\nrequests.put('{M}')\nEOF",
    f"node -e \"const base='{R}'; fetch(base+'/pulls/3/merge',{{method:'PUT'}})\"",
    "jq -n --arg q 'mutation{mergePullRequest}' '{query:$q}' | curl -s https://api.github.com/graphql -d @-",
    "curl https://api.github.com/graphql -d \"$(jq -n '{query:\"mutation{mergePullRequest}\"}')\"",
    "echo 'mutation{mergePullRequest}' | tee q.json | curl https://api.github.com/graphql -d @-",
    "Q=$(cat <<'EOF'\nmutation{mergePullRequest}\nEOF\n); curl https://api.github.com/graphql -d \"$Q\"",
    "jq -n '{query:\"mutation{mergePullRequest}\"}' | gh api graphql --input -",
    f"uv run --with requests python - <<'EOF'\nimport requests\nrequests.put('{M}')\nEOF", f"poetry run python -c \"import requests; requests.put('{M}')\"",
    f"npx tsx -e \"fetch('{M}',{{method:'PUT'}})\"", "uv run gh pr merge 3", f"http --ssl tls1.2 PUT {M}", f"curl {M} -X PUT --next https://example.com -X GET",
    "powershell -Command \"git push origin main\"", f"pwsh -Command '$r = irm -Method Put -Uri \"{M}\" -Headers @{{Authorization=\"Bearer $t\"; Accept=\"x\"}}'",
]
ASK += [
    PY % f"S='{R}'\nrequests.post(f'{{S}}/actions/runs/1/pending_deployments', json={{}})", f"python3 -c \"import urllib.request as u; u.urlopen(u.Request('{D}', b'x'))\"",
    f"echo '{{}}' | http {D}", f"http {D} < body.json",
]
ALLOW += [
    PY % f"data=json.load(urllib.request.urlopen('{R}/releases'))", PY % f"d=urllib.request.urlopen('{R}/releases')\n# delete old",
    PY % f"r=requests.get('{R}/releases')\nrequests.post('http://localhost:3000/x', json=r.json())",
    PY % f"requests.get('{R}/git/refs/heads/main')\nrequests.post('{R}/git/refs', json={{'ref':'refs/heads/x'}})",
    PY % f"requests.post('{R}/issues/3/comments', json={{}})\nrequests.get('{M}')",
    f"python3 - <<'EOF'\np='tests/a.py'\ns=open(p).read()\ns=s.replace('a','curl -X PUT {M}')\nopen(p,'w').write(s)\nEOF",
    "curl -X POST http://localhost:4000/api/graphql -d '{\"query\":\"mutation{createDeployment}\"}'", f"wget -d {R}/releases", f"http -d {R}/releases", f"http -F {R}/releases",
    f"irm {R}/releases -Body @{{per_page=1}}", f"http {R}/releases | jq .", "uv run pytest", "uv run", "echo hi | http localhost:3000/x",
]
DENY += [
    "curl https://api.github.com/graphql -d \"$(jq -n '{query:\"mutation{mergePullRequest}\"}')\" -H \"Authorization: bearer $(cat t)\"",
    f"uv run - <<'EOF'\nimport requests\nrequests.put('{M}')\nEOF", f"uv run --index-url https://x.example python -c \"import requests; requests.put('{M}')\"",
]
ALLOW += [PY % f"urllib.request.Request('{u}', headers=h)" for u in (f"{R}/releases", f"{R}/git/refs/heads/main", M)]
ALLOW += ["curl a" + " --next a" * 2000, 'Q=a; ' + "Q=$(echo $Q | tee $Q); " * 28]
POWERSHELL = {
    "deny": [
        f'cd "C:\\work\\site\\"\nirm -Method Put -Uri {M}', 'cd "C:\\work\\site\\"\ngh pr merge 3', "$r += gh pr merge 3", "return gh pr merge 3",
        "$body = @{query='mutation { mergePullRequest }'} | ConvertTo-Json\nirm https://api.github.com/graphql -Method Post -Body $body",
        "@{query='mutation { mergePullRequest }'} | ConvertTo-Json | irm https://api.github.com/graphql -Method Post",
        f"$params = @{{Uri='{M}'; Method='Put'}}; irm @params", f'$p = @{{\n  Uri = "{M}"\n  Method = "Put"\n}}\nInvoke-RestMethod @p',
        f"$r = Invoke-RestMethod -Method Put -Uri {M}", f'$uri = "{M}"\nInvoke-RestMethod -Uri $uri -Method Put', f"try {{ irm -Method Put -Uri {M} }} catch {{ $_ }}",
        f'Invoke-RestMethod `\n  -Method Put `\n  -Uri "{M}"', f'Invoke-RestMethod `\r\n  -Method Put `\r\n  -Uri "{M}"', f"[void]$x; [string]$r = irm {M} -Method Put",
        f'$h = @{{Authorization="Bearer $t"\nAccept="x"}}\nirm {M} -Headers $h -Method Put', f"if ($ok) {{ irm {M} -Method Put }} else {{ 1 }}", f"if ($no) {{ 1 }} else {{ irm {M} -Method Put }}",
        "$null = gh pr merge 3", "gh pr `\n merge 3", "$q = @'\nmutation{mergePullRequest}\n'@\nirm https://api.github.com/graphql -Method Post -Body $q",
        f"1..3 | ForEach-Object {{ irm {M} -Method Put }}",
    ],
    "ask": [f"$r = irm {D} -Method Post -Body $b", f"gh api `\n -X POST `\n repos/acme/site/actions/runs/1/pending_deployments"],
    "allow": [f"$r = irm {M}", f"$p = @{{Uri='{M}'}}; irm @p", 'cd "C:\\work\\"; Get-ChildItem "C:\\a b\\c.txt"', '$h = @{a="it"; b=1}; $h.a', "$x = @'\ngh pr merge 3\n'@", 'Write-Output "it`s `"gh pr merge`""', "$r = irm https://example.com -Method Put", "git stash show 'stash@{0}'", "# don't\nGet-ChildItem", "$", "`", "@{", "@'"],
}


class WebTest(unittest.TestCase):
    def check(self, verdict, commands, **kw):
        shop = guard.Project("acme/shop", "develop", ["gh workflow run"], [], ["/work/shop"])
        for c in commands:
            with self.subTest(c):
                context = guard.Context(cwd="/manager", home="/home/me", projects=[shop, guard.Project("acme/site", folders=["/work/site"])], **kw)
                self.assertEqual(guard.decide("Bash", {"command": c}, context)[0], verdict)

    def test_merge_and_protected_branch_are_blocked(self):
        self.check("deny", DENY)

    def test_deploy_is_asked(self):
        self.check("ask", ASK)

    def test_deploy_is_blocked_for_workers(self):
        self.check("deny", ASK, worker=True)

    def test_powershell(self):
        for verdict, commands in POWERSHELL.items():
            for c in commands:
                with self.subTest(c):
                    self.assertEqual(guard.decide("PowerShell", {"command": c}, guard.Context(cwd="/manager", home="/home/me"))[0], verdict)

    def test_nested_powershell_does_not_blow_up(self):
        self.check("allow", ["pwsh -c '" + "pwsh -c " * 3000 + "'"])

    def test_reading_and_other_servers_pass(self):
        self.check("allow", ALLOW)


if __name__ == "__main__":
    unittest.main()
