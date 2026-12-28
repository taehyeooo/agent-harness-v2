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


PUT = "requests.put('https://api.github.com/repos/acme/site/pulls/3/merge')"
ALLOW += [f"python3 check.py /dev/stdin <<'EOF'\n{PUT}\nEOF", f"echo \"{PUT}\" | python3 check.py", f'python3 check.py "{PUT}"']
DENY += [f"python3 <<'EOF'\nimport requests\n{PUT}\nEOF", f'python3 -uc "{PUT}"', f'deno eval "{PUT}"', f'echo "{PUT}" | python3 -']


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

    def test_reading_and_other_servers_pass(self):
        self.check("allow", ALLOW)


if __name__ == "__main__":
    unittest.main()
