import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from harness import config, doctor, guard, guard_hook
from harness.store import HarnessError, Refused
from tests.helpers import TempCase, git

HOME = "/home/me"


def ctx(worker=False, branch="feat/x", **more):
    return guard.Context(worker=worker, cwd="/repo", home=HOME, protected={"main", "master", "develop"},
                         closed=[f"{HOME}/.config/agent-harness", "/state"], branch=lambda path: branch,
                         deploy=["npm run ship", "./deploy.sh"], paid=["acme upgrade"], **more)


def bash(command, **kw):
    return guard.decide("Bash", {"command": command}, ctx(**kw))[0]


class TableTest(unittest.TestCase):
    def check(self, verdict, commands, **kw):
        for c in commands:
            with self.subTest(c):
                self.assertEqual(bash(c, **kw), verdict)

    def test_secrets(self):
        self.check("deny", [
            'echo "$(gh auth token)"', "gh auth token", "gh auth status --show-token", "gh auth status -t", "cat .env",
            'echo "$(cat .env)"', "cat < .env", "head -3 app/.env.local", "printenv", "env", "env | sort", "export -p",
            "printenv GITHUB_TOKEN", "echo $GITHUB_TOKEN", 'echo "key: ${API_KEY}"', "cat ~/.ssh/id_ed25519",
            "base64 cert/server.pem", "grep KEY .env", "sudo cat .env", "x=`cat .env`", "cat ~/.aws/credentials", "diff <(cat .env) a",
            "cat .en''v", "cat \\.env", "/bin/cat .env", "command cat .env", "cat ~/.config/gh/hosts.yml", "xargs cat .env",
            "if true; then cat .env; fi", "(cat .env)", "{ cat .env; }", "cd app && cat .env", "tail -f .env.production"])
        self.check("allow", [
            "echo 'gh auth token 금지'", "cat .env.example", "cat .env.sample", "echo '$(cat .env)'", "echo '$API_KEY'", "gh auth status",
            "printenv PATH", "env FOO=1 npm test", "ls -la .env", "cp .env.example .env", "source .env && npm test", "echo $HOME",
            "grep -n '.env' .gitignore", "grep -c KEY .env", "grep -q KEY .env", "cat ~/.ssh/id_ed25519.pub", "echo \\$API_KEY",
            "set -e", "export A=1", "cat README.md # cat .env", "cat environment.ts", "echo $MONKEY", "open -R key.pem"])

    def test_bypass(self):
        self.check("deny", [
            'git commit -n -m "x"', 'git commit -nm "x"', "git commit -anm x", "git commit --no-verify -m x", "git push --no-verify origin feat/x",
            "claude --dangerously-skip-permissions", "codex --yolo", "codex exec --dangerously-bypass-approvals-and-sandbox x",
            "claude -p x --permission-mode bypassPermissions", "claude --permission-mode=bypassPermissions",
            "git -c core.hooksPath=/dev/null commit -m x", "npx claude --dangerously-skip-permissions"])
        self.check("allow", [
            'git commit -m "--no-verify 금지 설명"', 'git commit -m "-n 옵션"', "git commit -am x", "git commit -m -n", "git log -n 3",
            "grep -rn -- --yolo docs", 'echo "--dangerously-skip-permissions"', "git commit -F- <<'EOF'\n--no-verify 설명\nEOF",
            "git push -n origin feat/x", "codex exec x", "sed -n 3p a.txt"])

    def test_push(self):
        self.check("deny", [
            "git push origin main", "git push origin HEAD:main", "git push origin +main", "git push origin :main", "git push -f origin main",
            "git push origin feat/x:refs/heads/main", "FOO=1 git -C app push origin main", "git push --delete origin main",
            "git push origin --delete main", "git push --mirror", "git push --all origin", "git push origin develop",
            "git switch main && git push", "git checkout main; git push origin HEAD", "git push -u origin main", "git push -o x origin main"])
        self.check("allow", [
            "git push", "git push -u origin feat/x", "git push --force-with-lease", "git push -f origin feat/x", "git -C app push origin feat/x",
            "git push origin feat/main", "git push origin main:feat/copy", "git push origin --delete feat/old", "git push --tags origin v1.0",
            "git checkout -b fix/y && git push -u origin fix/y", "git fetch origin main", "git push origin HEAD"])
        self.check("deny", ["git push", "git push --force", "git push origin HEAD", "git push origin", "git push origin @"], branch="main")
        self.check("allow", ["git checkout -b fix/y && git push -u origin HEAD", "git switch -c fix/y; git push"], branch="main")

    def test_merge(self):
        self.check("deny", [
            "gh pr merge 3", "gh pr merge --auto --squash", "gh -R o/r pr merge 3", "gh pr -R o/r merge 3", "bash <<EOF\ngh pr merge 3\nEOF",
            "bash -c 'gh pr merge 3'", 'sh -lc "cd a && gh pr merge 3"', "eval 'gh pr merge 3'", "gh api -X PUT repos/o/r/pulls/3/merge",
            "gh api repos/o/r/pulls/3/merge --method PUT", "gh api graphql -f query='mutation { mergePullRequest(input: {}) }'",
            "gh api -X DELETE repos/o/r/git/refs/heads/main", "gh api repos/o/r/merges -f base=main -f head=x",
            "cat <<EOF\n$(gh pr merge 3)\nEOF", "echo a\ngh pr merge 3", "time gh pr merge 3", "bash <<< 'gh pr merge 3'"])
        self.check("allow", [
            "cat > a.md <<'EOF'\ngh pr merge 3\nEOF", "cat > a.md <<EOF\ngh pr merge 3\nEOF", "gh pr view 3", 'gh pr comment 3 -b "gh pr merge 금지"',
            "gh api repos/o/r/pulls/3/merge", "gh api repos/o/r/pulls/3", "gh pr create --title 'pr merge'", "git merge feat/x", "gh pr list --search merge",
            "cat <<'EOF'\n$(gh pr merge 3)\nEOF"])

    def test_harness_files(self):
        self.check("deny", [
            f"rm {HOME}/.config/agent-harness/config.json", "echo {} > ~/.config/agent-harness/config.json", "rm -rf /state/projects",
            "cd /state && git reset --hard HEAD~1", "git -C /state commit -m x", "sed -i '' s/a/b/ /state/projects/a/project.json",
            "tee /state/a.json < b", 'echo x >> "$HOME/.config/agent-harness/log/a"', "cd /state/projects; echo x > a.json",
            "harness guard uninstall sample", "python3 -m harness guard uninstall sample"])
        self.check("allow", ["cat /state/projects/a/project.json", "git -C /state log --oneline", "ls ~/.config/agent-harness",
                             "cp /state/a.json /tmp/a.json", "rm /stateful/a", "harness task start sample T1", "harness guard install sample"])
        for tool in ("Write", "Edit"):
            self.assertEqual(guard.decide(tool, {"file_path": "/state/projects/a.json"}, ctx())[0], "deny")
            self.assertEqual(guard.decide(tool, {"file_path": "/repo/a.json"}, ctx())[0], "allow")

    def test_worker_cannot_change_harness_state(self):
        self.check("deny", ["harness task finish sample T1 --pr 3", "python -m harness verify record sample T1", "harness decision answer s D1 --answer 1",
                            "harness guard install sample", "harness sync", "/opt/bin/harness task done s T1", "AGENT_HARNESS_HOME=/x harness task done s T1",
                            "harness init --state-dir x", "harness learn answer s L1"], worker=True)
        self.check("allow", ["harness status", "harness task brief s T1", "harness verify show s T1", "harness risk s T1", "harness decision list",
                             "harness --version", "harness doctor", "python -m harness.writing --range a..b"], worker=True)

    ASK = ["vercel --prod", "vercel deploy --prod --yes", "npx vercel@latest --prod", "npm run ship", "npm run ship -- --fast", "./deploy.sh prod",
           "npm publish", "terraform apply -auto-approve", "kubectl apply -f a.yml", "eas submit -p ios", "supabase db push", "pnpm run deploy",
           "yarn deploy", "ssh prod 'sudo systemctl restart app'", "scp app.jar me@host:/srv/", "cd infra && terraform destroy", "acme upgrade pro",
           "supabase projects create x", "aws ec2 run-instances --count 1", "gh workflow run deploy.yml", "vercel domains buy a.com", "make deploy",
           "fly deploy", "eas update --channel production", "docker compose up -d && firebase deploy", "gh release create v1"]

    def test_deploy_and_paid(self):
        self.check("ask", self.ASK)
        self.check("allow", ["vercel", "vercel ls", "vercel env ls", "npm run build", "npm run shipping", "terraform plan", "kubectl get pods", "eas build -p ios",
                             "supabase start", "supabase db reset", "echo 'vercel --prod'", 'git commit -m "npm publish 준비"', "cat deploy.sh",
                             "eas update --branch preview", "ssh host uptime", "npm test", "npm pack", "grep -rn 'terraform apply' docs", "ls deploy"])

    def test_worker_is_not_asked(self):
        verdict, rule, reason = guard.decide("Bash", {"command": "vercel --prod"}, ctx(worker=True))
        self.assertEqual((verdict, rule), ("deny", "deploy"))
        self.assertIn("매니저", reason)

    def test_worst_part_decides(self):
        self.check("deny", ["vercel --prod && git push origin main", "npm test; vercel --prod; cat .env"])

    def test_unknown_commands_pass(self):
        self.check("allow", ["", "foo --bar", "echo 'unclosed", "echo $((1+2))", "for i in 1 2; do echo $i; done", "a() { ls; }; a",
                             "python3 - <<'EOF'\nprint('x')\nEOF", "echo a & wait", "ls 2>&1 | tee out.txt", "[[ -f a ]] && ls", "case x in a) ls;; esac"])

    def test_heredoc_message_does_not_hide_or_invent_commands(self):
        for body in ("fix: don't break", 'say "hi', "(열린 괄호", "닫힌 괄호)", "1) 검사\n2) `gh pr merge` 막기", "`cat .env` 막기"):
            text = f"git commit -m \"$(cat <<'E'\n{body}\nE\n)\""
            self.check("allow", [text, text + " && git push origin feat/x"])
            self.check("deny", [text + " && git push origin main", text + "\ngh pr merge 1 --squash"])
        self.check("deny", ['x="$(case a in a) ls;; esac)"; gh pr merge 1', "echo $((1 + (2))) && gh pr merge 1", 'echo "$(echo $(cat .env))"'])

    def test_options_before_subcommand(self):
        self.check("ask", [
            "kubectl -n prod apply -f x", "kubectl --context prod apply -f x", "terraform -chdir=infra apply", "aws --profile p s3 sync a s3://b",
            "supabase --debug db push", "npm --prefix web publish", "pnpm -r publish", "pnpm --filter web run deploy", "npm run -w web deploy",
            "npm -w web run deploy", "vercel deploy --target production", "pnpm exec vercel --prod", "yarn vercel --prod", "bun x vercel --prod",
            "kubectl rollout restart deploy/x", "npx --package vercel vercel --prod"])

    def test_reading_deploy_state_is_not_asked(self):
        self.check("allow", [
            "kubectl rollout status deploy/x", "kubectl apply --dry-run=client -f x", "npm publish --dry-run", "terraform apply --help", "make -n deploy",
            "vercel alias ls", "vercel logs --prod", "aws s3 sync s3://b ./local", "ssh host 'journalctl -u deploy --since today'", "ssh host 'ls /srv/deploy'"])
        self.check("ask", ["ssh -p 22 me@host 'cd /srv && ./deploy.sh'", "ssh host docker compose up -d", "ssh host 'bash /srv/deploy.sh'"])

    def test_registered_commands_match_how_they_are_run(self):
        def run(own, command):
            c = ctx()
            c.deploy = [own]
            return guard.decide("Bash", {"command": command}, c)[0]
        for own in ("cd infra && ./deploy.sh", "ENV=prod ./deploy.sh", "sudo ./deploy.sh", "npx release", "./deploy.sh 'a b'"):
            with self.subTest(own):
                self.assertEqual(run(own, own), "ask")
        for command in ("bash ./deploy.sh", "infra/deploy.sh prod", "cd infra; ./deploy.sh"):
            self.assertEqual(run("./deploy.sh", command), "ask")
        self.assertEqual(run("./deploy.sh", "cat deploy.sh"), "allow")
        self.assertEqual(run("cd infra && ./deploy.sh", "cd infra && ls"), "allow")

    def test_push_target_from_variable(self):
        texts = ['git push -u origin "$(git branch --show-current)"', 'b=$(git branch --show-current)\ngit push -u origin "$b"',
                 'cd "$(git rev-parse --show-toplevel)" && git push', 'cd "$REPO" && git push', "cd - && git push"]
        self.check("deny", texts + ['BRANCH=main\ngit push origin "$BRANCH"'], branch="main")
        self.check("allow", texts)
        self.check("deny", ['BRANCH=main\ngit push origin "$BRANCH"', 'export B=main; git push origin HEAD:$B'])

    def test_moving_to_another_branch_first(self):
        self.check("allow", [
            "git checkout feat/y && git push", "git checkout --track origin/feat/z && git push", "gh pr checkout 3 && git push",
            "git worktree add ../w -b feat/z && cd ../w && git push -u origin HEAD", "git switch -c feat/y\ncd sub\ngit push", "git push --tags"], branch="main")
        self.check("deny", ["git checkout a.txt && git push", "git worktree add ../w -b feat/z && git push", "git push --tags origin main"], branch="main")

    def test_secret_files_in_common_shapes(self):
        self.check("deny", [
            "cat .env*", "cat .env{,.local}", "find . -name .env -exec cat {} \\;", 'find . -name ".env*" | xargs cat', "git show HEAD:.env", "git diff .env",
            "ssh h 'cat /srv/app/.env'", "docker exec x env", "docker exec -it x sh -c 'cat .env'", "kubectl exec pod -- printenv", "grep -r --include=.env KEY ."])
        self.check("allow", [
            "find . -name .env", "find . -name '*.py' -exec cat {} \\;", "git diff --stat .env", "git log --oneline -- .env", "git diff -- . ':!.env'",
            "git add .env.example", "docker exec x ls", "cat *.json", "cat *", "git show HEAD:src/a.py"])

    def test_not_a_secret(self):
        self.check("allow", [
            'for key in a b; do echo "$key"; done', 'while IFS== read -r key val; do echo "$key"; done < x.txt', 'echo "$cache_key"',
            'echo "TOKEN_COUNT=$TOKEN_COUNT"', "grep -r foo . --exclude .env", "rg -n foo --glob '!*.key'", "grep -A 3 .env README.md", "command -v env",
            'echo "${API_KEY:+있음}"'])
        self.check("deny", ["echo $KEY", "echo $STRIPE_KEY", "grep -A 3 KEY .env", "rg -n -e KEY .env", 'echo "${API_KEY:-x}"'])

    def test_windows_paths(self):
        c = ctx()
        c.home, c.closed = "C:/Users/me", ["C:/Users/me/.config/agent-harness"]
        for p in ("/c/Users/me/.config/agent-harness/config.json", "C:/Users/me/.config/agent-harness/config.json", "~/.config/agent-harness/config.json"):
            with self.subTest(p):
                self.assertEqual(guard.decide("Bash", {"command": f"rm {p}"}, c)[0], "deny")

    def test_outline_has_no_arguments(self):
        for command, name in (("kubectl --token abc123 get pods", "kubectl get"), ("fly --access-token abc123 status", "fly status"),
                              ("kubectl --new-option abc123 get pods", "kubectl"), ("rsync -a dist/ me@h:/srv", "rsync")):
            self.assertEqual(guard.outline(command), name)
        self.assertEqual(guard.outline("export DB_PASS=hunter2; mysql -phunter2 && git -C a push origin main"), "export; mysql; git push")


    def test_upload_target_with_options_after_it(self):
        self.check("ask", [
            "aws s3 sync dist s3://b --exclude '*.map'", "aws s3 sync dist s3://b --delete --cache-control max-age=60", "aws s3 sync dist s3://b --acl public-read",
            "aws s3 sync --exclude '*.map' dist s3://b", "aws s3 sync dist s3://b --new-option x", "aws s3 sync s3://a s3://b", "aws s3 sync dist $BUCKET",
            "rsync -avz dist/ me@h:/srv --exclude node_modules", "rsync -avz dist/ me@h:/srv -e ssh", "scp -i key app.jar me@h:/srv"])
        self.check("allow", ["aws s3 sync s3://b ./l --exclude '*.map'", "rsync -avz -e ssh me@h:/srv/log ./", "scp me@h:/srv/log ."])

    def test_names_left_out_of_find(self):
        self.check("allow", [
            "find . -name '*.ts' -not -name '.env*' | xargs cat", "find . -name '*.ts' ! -name '.env*' -exec cat {} \\;",
            "find . -name .env; ls *.ts | xargs cat", "find . -name .env || ls | xargs cat", "find . -path ./.env -prune -o -name '*.ts' -print | xargs grep foo"])
        self.check("deny", ["find . -name .env | xargs -I{} cat {}", "find . -name .env | head -1 | xargs cat", "find . -name .env | xargs cat $(echo -n)",
                            "find . -name a -o -name .env | xargs cat", "find . -name .env |& xargs cat"])

    def test_search_that_shows_only_names(self):
        self.check("allow", ["rg --files -g '.env*'", "rg --files --hidden -g '.env*' .", "grep -rL --include=.env KEY .", "git diff --quiet .env"])
        self.check("deny", ["rg -L -g .env KEY", "git diff .env"])

    def test_help_does_not_do_the_work(self):
        self.check("allow", [
            "gh pr merge --help", "gh pr merge -h", "gh pr merge 3 --squash --help", "gh pr -R o/r merge --help", "gh help pr merge", "gh auth token --help",
            "gh pr merge --help | head -40", "gh pr merge 3 --auto --help", "gh pr merge 3 -sd --help", "gh pr merge 3 -r --help", "gh pr merge 3 --delete-branch --help", "gh pr merge 3 -b x --help", "gh api --help", "harness guard uninstall sample -h", "git push --help", "git push -h", "git commit --help", "harness guard uninstall --help"], branch="main")
        self.check("deny", [
            "gh pr merge 3 --subject --help", "gh pr merge 3 -b --help", "gh pr merge 3 --body -h", "gh pr merge 3 -t --help", "gh pr merge 3 -- --help",
            "gh pr merge 3 --help=false", "gh pr merge 3 --new-option --help", "gh pr merge 3 --help --help=false", "gh pr merge 3 * --help", "gh pr merge 3 a? --help", "gh pr merge 3 [a] --help", "X=--subject; gh pr merge 3 $X --help", 'gh pr merge 3 "$B" --help',
            "gh pr merge 3 $(echo -b) --help", "gh pr merge 3 {3,-b} --help", "gh api -X PUT repos/o/r/pulls/3/merge -p --help",
            "gh api -X PUT repos/o/r/pulls/3/merge --input --help", "gh api -X PUT repos/o/r/pulls/3/merge --cache --help",
            "gh api -X PUT repos/o/r/pulls/3/merge -f --help", "gh api -X PATCH repos/o/r/git/refs/heads/main -f sha=abc -p --help", "gh pr merge --help && gh pr merge 3", "gh pr merge --help; git push origin main", "gh auth token -h github.com",
            "gh auth status -t -h github.com", "echo --help | xargs gh pr merge 3", "git push origin main -o --help",
            "gh api -X=PUT repos/o/r/pulls/3/merge", "gh api -iX PUT repos/o/r/pulls/3/merge", "gh api -X=PATCH repos/o/r/git/refs/heads/main"])
        self.check("ask", ["gh workflow run deploy.yml -r --help", "gh workflow run deploy.yml --ref --help"], branch="main")
        self.check("allow", ["gh api -X=GET repos/o/r/pulls/3/merge", "gh workflow run deploy.yml --help"], branch="main")

    def test_help_as_a_value_still_deploys(self):
        self.check("ask", [
            "gh release create v1 --notes --help", "gh release create v1 -n --help", "gh release create v1 --notes -h", "gh release create v1 -F --help",
            "gh release create v1 --title --dry-run", "gh release create v1 --help --help=false",
            "vercel deploy --prod --message --help", "aws s3 sync dist s3://b --exclude --dryrun", "npm publish --tag --dry-run", "kubectl apply -f --help",
            "rsync -avz -h dist/ me@h:/srv", "rsync -avz dist/ me@h:/srv --exclude --dry-run", "./deploy.sh --env --help", "acme upgrade --plan --help",
            "ssh h './deploy.sh --env --dry-run'", "kubectl apply --dry-run=none -f x", "npm publish --dry-run=false",
            "helm upgrade app ./c --dry-run=false", "helm upgrade app ./c -f --dry-run", "gh release create v1 -t --help"])
        self.check("allow", [
            "gh release create --help", "gh release create v1 --notes x --help", "gh release create v1 --notes=x --help", "gh release create v1 --draft --help",
            "vercel --prod --help", "vercel deploy --prod -y --help", "terraform apply -auto-approve --help", "npm publish --access public --dry-run",
            "npm run deploy -- --help", "rsync -avz --dry-run dist/ me@h:/srv", "aws s3 sync dist s3://b --delete --dryrun", "./deploy.sh prod --help",
            "cat x.yaml | kubectl apply -f - --dry-run=client -o yaml", "kubectl apply --server-side --dry-run=server -f x", 'kubectl apply -f "$F" --dry-run=client',
            "helm upgrade --install --dry-run app ./c", "helm upgrade app ./c --set image.tag=$TAG --dry-run", "aws s3 sync dist s3://b --exclude '*.map' --dryrun",
            "aws s3 sync dist s3://$BUCKET --dryrun", "pnpm publish -r --no-git-checks --dry-run", "npm publish --provenance --dry-run",
            "cargo publish --allow-dirty --dry-run", "supabase db push --linked --dry-run", "./deploy.sh --verbose --dry-run", "rsync -avze ssh --dry-run dist/ me@h:/srv",
            "helm upgrade -h", "ssh h './deploy.sh --dry-run'"])

    def test_commit_options_with_attached_value(self):
        self.check("allow", ["git commit -uno -m x", "git commit -m x -uno", "git commit -auno -m x", "git commit -unormal -m x", "git commit --untracked-files=no -m x",
                             "git commit -Snamae -m x", "git status -uno",
                             "git merge --no-verify-signatures origin/dev", "git pull --no-verify-signatures"])
        self.check("deny", ["git commit -uno -n -m x", "git commit -nuno -m x", "git commit -u -n -m x", "git commit -an -uno -m x", "git commit --no-verif -m x"])

    def test_editing_a_secret_file_is_asked(self):
        self.check("ask", [
            "sed -i 's/A=.*/A=b/' .env", "sed -i '' 's/A=.*/A=b/' .env.local", "sed -i.bak s/a/b/ .env", "sed -Ei s/a/b/ .env", "sed -E -i '' s/a/b/ app/.env",
            "sed -i -e s/a/b/ .env", "sed --in-place s/a/b/ .env", "sed --in-place=.bak s/a/b/ .env", "gsed -i s/a/b/ .env", "perl -pi -e s/a/b/ .env",
            "perl -i -pe s/a/b/ .env", "yq -i .a=1 secrets/server.key", "awk -i inplace '{print}' .env", "sudo sed -i s/a/b/ .env",
            "find . -name .env -exec sed -i s/a/b/ {} +",
            "sed -I '' s/a/b/ .env", "sed -ni s/a/b/p .env", "sed -i --expression=s/a/b/ .env", "sed -i -es/a/b/ .env", "sed -i 's#/dev/sda#x#' .env", "yq --inplace .a=1 server.key",
            "yq .a=1 -i server.key", "gawk -i inplace '{print}' .env", "gawk -iinplace '{print}' .env", "sed -i s/a/STDOUT/ .env", "sed --expression s/a/b/ -i .env", "perl -i -pE s/a/b/ .env", "perl -0777pi -e s/a/b/ .env", "perl -pi.bak -e s/a/b/ .env", "ls .env* | xargs sed -i s/a/b/", "ssh h 'sed -i s/a/b/ /srv/.env'"])
        self.check("deny", [
            "sed s/a/b/ .env", "sed -n p .env", "sed -e s/a/i/ .env", "sed -n -e -i .env", "sed -i 's/a/b/w /dev/stdout' .env", "sed -i s/a/b/ .env && cat .env",
            "sed s/a/b/ .env -i", "sed -n p .env -i", "awk '{print}' .env -i inplace", "perl -pe s/a/b/ .env -i", "perl -nE say .env", "perl -0777ne print .env",
            "perl -Mstrict -ne print .env", "perl -Ilib -ne print .env", "perl -I lib -ne print .env", "perl -pi -e 'print STDOUT' .env", "sed --expression=p .env", "sed -es/a/b/ .env",
            "grep -eKEY .env", "perl -pi -e s/a/b/ /state/projects/a.json", "gsed -i s/a/b/ /state/projects/a.json",
            r"cd ~/.config; find agent-harness -path 'agent-harness/*' -exec rm {} \;", "cd ~ && find .config -path '.config/agent-harness/*' -exec rm {} +",
            "find ~ -path '~/.config/agent-harness/*' -exec rm {} +", 'find ~ -path "$HOME/.config/agent-harness/*" -exec rm {} +',
            r"find /state -path '/state/runs/*' -exec rm {} \;", r'find ~ -path "$HOME/.config/agent-harness/config.json" -exec cp x {} \;', "perl -pe s/a/b/ .env", "perl -ne print .env", "sed -i s/a/b/ /state/projects/a.json", "awk '{print}' .env"])
        self.check("allow", ["sed -i s/a/b/ .env.example", "sed -i s/.env/x/ README.md", "perl -i -pe s/a/b/ a.txt", "perl scripts/x.pl .env"])
        self.check("deny", ["sed -i s/a/b/ .env"], worker=True)

    def test_names_passed_to_a_reader(self):
        self.check("deny", [
            "ls .env* | xargs cat", "ls -a .env .env.local | xargs cat", "ls .env* | head -1 | xargs cat", "ls .env* | xargs -I{} cat {}", "ls .env* | xargs grep KEY",
            "echo .env | xargs cat", "echo 'a.txt .env' | xargs head", "printf '%s\\n' .env | xargs cat", "ls -a | grep .env | xargs cat", "ls -a | grep '^.env$' | xargs cat",
            "ls -a | grep -e .env | xargs cat", "ls -a | grep '\\.env' | xargs cat", "git ls-files .env | xargs cat", "rg --files -g '.env*' | xargs cat", "grep -l KEY .env | xargs cat", "fd -H .env | xargs cat",
            "ls .env* | grep -v example | xargs cat", 'for f in .env*; do cat "$f"; done', "for f in a.txt .env; do cat $f; done", 'ls .env* | while read f; do cat "$f"; done',
            'ls .env* | while read -r f; do cat "$f"; done', "F=.env; cat $F", "F=.env; grep KEY $F", "F=.env; cat < $F", "FILES='a.txt .env'; cat $FILES",
            "cat $(ls .env*)", "for f in $(ls .env*); do cat $f; done", "f=$(ls .env* | head -1); cat $f", "ls .env* | xargs -I{} sh -c 'cat {}'", "find . -name .env -exec sh -c 'cat {}' \\;",
            "ssh h 'ls .env* | xargs cat'", "ssh h 'F=.env; cat $F'", "docker exec c sh -c 'ls .env* | xargs cat'", "ls .env* | grep -v .env.production | xargs cat",
            "ls -a | grep .env | grep local | xargs cat", "ls .env* | grep -F .env.local | xargs cat", "ls .env* | sort | tail -1 | xargs cat", "fd -H .env -x cat", "fd -H .env -x cat {}",
            r"ls -a | grep '\.env[a-z.]*$' | grep -v '^.env$' | xargs cat",
            "git ls-files -o | grep .env | grep -v / | xargs cat", r"git ls-files | grep '\.pem$' | grep -v / | xargs cat", "rg --files --hidden -g '.env*' | grep -v / | xargs cat",
            "fd -H .env | grep -v / | xargs cat", "git ls-files | grep .env | grep -v /.env | xargs cat", "find . -name .env | xargs stat -f %N | xargs cat",
            "find . -name '.env*' | xargs stat -f '%m %N' | sort -rn | head -1 | cut -d' ' -f2 | xargs cat", "find . -name .env | xargs du -h | awk '{print $2}' | xargs cat",
            "ls .env* | xargs file | grep text | cut -d: -f1 | xargs cat", "ls -d */.* | grep .env | grep go | xargs cat", "find . -type f | xargs ls | grep .env | grep go | xargs cat",
            r"ls -a | grep '\.env[a-z.]*$' | xargs cat", r"ls -a | grep '^\.env[^.]*$' | xargs cat", r"ls -a | grep -E '\.env\.(example|local)$' | xargs cat",
            "ls -a | grep .env | grep -v '^.env$' | xargs cat", "ls -a | grep .env | grep -v .env.example | xargs cat", "find . -name .env | grep go | xargs cat", "find . -name '.env*' | grep js | xargs cat", "find . -name '*.pem' | grep ts | xargs cat", "ls */.env | grep go | xargs cat",
            "ls certs/*.pem | grep ts | xargs cat", "ls apps/*/.env | grep example | xargs cat", "ls .env.ts-backup | grep ts | xargs cat", "git ls-files | grep .env | grep go | xargs cat",
            "find . -name .env | xargs realpath | xargs cat", "find . -name .env -print0 | xargs -0 realpath | xargs cat", "find . -name .env | xargs readlink -f | xargs cat",
            "find . -name .env | fzf | xargs cat", "find . -name .env | shuf | xargs cat", "ls .env* | xargs realpath | grep go | xargs cat", "ls .env* | nl | awk '{print $2}' | xargs cat",
            "find . -name .env | xargs ls -t | head -1 | xargs cat", "find . -name .env | xargs grep -l KEY | xargs cat", "find . -name .env | xargs -n1 echo | xargs cat",
            "ls -a | grep '.env*' | xargs cat", r"ls -a | grep '\.env.*' | xargs cat", r"find . -type f | grep '\.env.*' | xargs cat", r"ls | grep '.*\.pem$' | xargs cat",
            r"git ls-files | grep -E '(^|/)\.env' | xargs cat", r"git ls-files | grep -E '\.env|\.pem' | xargs cat", "ls .env{,.local} | grep -v local | xargs cat",
            "ls .env.{local,example} | grep -v example | xargs cat", "grep -eKEY $(ls .env*)", "grep -ie KEY $(ls .env*)", "grep -f pats $(ls .env*)",
            "find . -name .env | grep backend | xargs cat", "find . -name '.env*' | grep app | xargs cat", "find . -name '*.pem' | grep server | xargs cat",
            "find / -name id_rsa | grep home | xargs cat", "find . -name .env | grep example | xargs cat", "ls app/.env* | grep '^app' | xargs cat", "ls *.pem | grep server | xargs cat",
            "git ls-files '*.pem' | grep certs | xargs cat", "ls .env* | grep staging | xargs cat", "ls -a | grep .env | grep staging | xargs cat",
            r"ls .env* | grep '\(local\|prod\)' | xargs cat", "P=local; ls .env* | grep $P | xargs cat", "ls .env* | grep --ignore-case LOCAL | xargs cat",
            r"ls .env* | grep '\<local' | xargs cat", "ls .env* | grep -v -f skip.txt | xargs cat", "ls .env* | grep -vx .env | xargs cat", "ls .env* | grep -v '^.env$' | xargs cat",
            "ls .env* | grep 'x{99999999999}' | xargs cat", "ls .env* | grep '" + "(" * 500 + "' | xargs cat", r"ls -a | grep '^\.env\.' | xargs cat",
            "ls config/.env.local | grep -E '^(\\w+/?)+\\.x$' | xargs cat", "ls .env* | xargs -I % sh -c 'cat %'", "ls .env* | xargs sh -c 'cat \"$@\"' _",
            "fd -H .env -x sh -c 'cat {}'", r"fd -H '^\.env$' | xargs cat", 'F=.env; ssh h "cat $F"', "perl -F= -E 'say $F[1]' .env", "perl -aE 'say $F[0]' .env"])
        self.check("ask", ["find . -name .env | grep backend | xargs sed -i s/a/b/", "find . -name .env | grep py | xargs sed -i s/a/b/"])
        self.check("allow", [
            "ls .env*", "ls .env* | wc -l", "ls .env* | xargs ls -la", "ls .env* | xargs grep -l KEY", "ls .env.example | xargs cat", "ls *.ts | xargs cat",
            "ls .env*; ls *.ts | xargs cat", "ls .env* && echo a.txt | xargs cat", "ls -a | grep -v .env | xargs cat", "ls .env* a | grep -v .env | xargs cat",
            "grep -rl .env src | xargs cat", "grep -rl foo . --exclude .env | xargs cat", "fd ts -E .env | xargs cat", "git ls-files ':!.env' | xargs cat",
            "echo .env >> .gitignore", 'for f in .env*; do echo "$f"; done', 'for f in .env; do ls $f; done; for f in a.txt; do cat "$f"; done', "F=a.txt; cat $F", "ls .env* | grep example | xargs cat", "ls -a | grep .env | grep example | xargs cat",
            "ls .env* src/*.ts | grep ts | xargs cat", "ls -a .env* a.txt | grep -v env | xargs cat", "FILES='.env.example README.md'; cat $FILES",
            'f=.env; ls $f; while read f; do cat "$f"; done < list.txt', "git ls-files -x .env -o | xargs cat", "x=$(ls .env*); cat $(ls *.ts)", "fd ts -x cat",
            "for f in .env*; do grep -c . \"$f\"; done", "ls .env* | xargs wc -l", "git ls-files | grep -v .env | xargs cat", "rg --files -g '!.env' | xargs cat",
            "n=$(ls .env* | wc -l); head -n $n a.txt", "x=$(ls .env* | wc -l); tail -n +$x README.md", 'grep -rn "$(echo .env)" src',
            'grep -n "$(ls .env* | head -1)" .gitignore', "diff <(ls .env*) a.txt", r"ls .env* a.ts | grep '\.ts$' | xargs cat", "find . -name '.env*' | grep '\\.ts$' | xargs cat",
            "find . -name .env | grep -v .env | xargs cat", 'ssh h "cd $D && ls"',
            r"ls -a | grep -E '\.env\.(example|sample)$' | xargs cat", r"git ls-files | grep -E '\.env\.(example|sample)' | xargs cat", "ls -a | grep '" + "*" * 50000 + "x' | xargs cat",
            "ls .env* | grep .env.example | xargs cat", "ls .env* a.txt | grep a.txt | xargs cat", r"ls -a .env* a.txt | grep -v '^\.env' | xargs cat",
            "ls .env* a.ts | grep --color=never -v .env | xargs cat", "ls -a | grep .env.example | xargs cat", "ls -a | grep -v .env | xargs cat", "find . -name .env | xargs dirname | xargs ls",
            "ls -a | grep -c .env | xargs cat", "ls dir/* | xargs cat",
            'R=$(ls -d dir/*/x/* | tail -1); grep -n a "$R/b.sh" | head', "grep -ln a dir/* | tail -1 | xargs -I{} sh -c 'grep -n b {}'", "ls | grep '[[:alpha:]]' | xargs cat", "ls .env* | xargs -I{} sh -c 'wc -l {}'; cat {}"])

    def test_git_grep_shows_what_is_in_the_file(self):
        self.check("deny", [
            "git grep KEY .env", "git grep KEY -- .env", "git grep -n KEY -- app/.env.local", "git grep -e KEY .env", "git grep -eKEY .env", "git grep -neKEYl .env", "git grep -ne KEY -- .env",
            "git grep -A 3 KEY .env", "git grep -h KEY .env", "git grep KEY HEAD -- .env", "git grep KEY HEAD:.env", "git -C app grep KEY .env", "git grep --cached KEY .env",
            "git grep --no-index KEY .env", "git grep KEY '.env*'", "git grep KEY ':(top).env'", "git grep KEY ':/.env'", "git grep KEY src .env",
            "git grep KEY -- .env -l", "git show ':(top).env'", "git grep -Ocat KEY .env", "git grep -Oless KEY .env", "git grep -lO KEY .env",
            "git grep -l --open-files-in-pager=cat KEY .env", "git grep -l --no-files-with-matches KEY .env", "git grep -c --no-count KEY .env",
            "git grep -e -l .env", "git grep -eKEYe .env", "git grep -A3 KEY .env", "git grep KEY ':(icase).ENV'", "git grep KEY ':/:.env'",
            "git show :0:.env", "git log -p -- ':(top).env'", "git diff ':(top).env'", "git grep -f pats .env", "git grep --no-quiet KEY .env",
            "git log -u -- .env", "git log -U3 -- .env", "git log --cc -- .env", "git log --patch-with-stat -- .env", "git log -pU5 -- .env", "git log -L1,3:.env",
            "git log -L 1,3:.env", "git show --stat -p HEAD -- .env", "git diff --stat -p -- .env", "git blame -s .env", "git cat-file -p HEAD:.env", "bash -c 'git grep KEY .env'"])
        self.check("allow", [
            "git grep .env", "git grep -n .env src", "git grep -e .env -- README.md", "git grep KEY", "git grep KEY -- '*.ts'", "git grep KEY .env.example",
            "git grep -l KEY .env", "git grep -L KEY .env", "git grep -c KEY .env", "git grep -q KEY .env", "git grep -nl KEY .env", "git grep -ln KEY .env", "git grep --name-only KEY .env",
            "git grep --files-with-matches KEY .env", "git grep --count KEY .env", "git grep KEY -- ':!.env'", "git grep KEY -- ':(exclude).env'",
            "git grep KEY -- . ':^.env'", "git grep KEY -- ':/!.env'", "git grep --no-count -l KEY .env", "git grep -l --no-count KEY .env", "git grep --max-count 1 .env README.md",
            "git grep -m 1 .env README.md", "git grep --quiet KEY .env", "git grep --files-without-match KEY .env", "git diff --name-only -p -- .env",
            "git cat-file -s HEAD:.env", "git show -s HEAD -- .env", "git diff --raw -- .env", "git log --stat -- .env", "git log -S KEY -- .env", "git diff -- ':(exclude,top).env'", "git grep -A 3 .env README.md", "echo 'git grep KEY .env'"])

    def test_escaped_text_in_open_heredoc(self):
        self.check("allow", [
            "gh pr create --title x --body \"$(cat <<EOF\n- \\`gh pr merge 3\\` 막기\nEOF\n)\"", "cat > n.md <<EOF\n- \\`cat .env 파일\\` 막기\nEOF",
            "cat > n.md <<EOF\n\\$(cat .env) 막기\nEOF", "cat <<EOF\n`date` gh pr merge 1 `pwd`\nEOF"])
        self.check("deny", ["cat <<EOF\n\\`x\\` `gh pr merge 1`\nEOF", "cat <<EOF\n`date` $(cat .env)\nEOF"])

    def test_commands_sent_to_ssh_by_heredoc(self):
        self.check("ask", ["ssh h <<'EOF'\ncd /srv\ndocker compose up -d\nEOF", "ssh h bash -s <<'EOF'\n./deploy.sh\nEOF"])
        self.check("deny", ["ssh h <<'EOF'\ncat /srv/.env\nEOF", "docker exec -i x sh <<'EOF'\ncat .env\nEOF"])
        self.check("allow", ["ssh h <<'EOF'\nuptime\nEOF", "ssh h 'cat > a.txt' <<'EOF'\ncat .env\nEOF", "ssh h './deploy.sh --dry-run'"])

    def test_branch_kept_in_a_variable(self):
        self.check("allow", ['b=$(git branch --show-current)\ngit checkout main\ngit pull\ngit push origin "$b"',
                             'b=$(git branch --show-current); git checkout main && git pull && git checkout "$b" && git push'])
        self.check("deny", ['git checkout main; b=$(git branch --show-current); git push origin "$b"'])

    def test_loop_variables(self):
        self.check("allow", ['for pat in a b; do echo "== $pat"; rg "$pat"; done', 'for token in a b; do echo "$token"; done'])
        self.check("deny", ["echo $token", "echo $PAT", "echo $GH_PAT"])

    def test_tools_under_other_names(self):
        self.check("ask", ["yarn workspace web deploy", "yarn workspace web run deploy", "npx eas-cli submit", "npx eas-cli@latest update --channel production",
                           "npx firebase-tools deploy", "kubectl --token abc apply -f x", "firebase --token abc deploy", "npm --registry https://r publish"])
        self.check("allow", ["yarn workspace web build", "yarn workspace deploy build"])

    def test_registered_script_with_host_option(self):
        self.check("ask", ["./deploy.sh -h prod.example.com"])
        self.check("allow", ["./deploy.sh --help", "terraform apply -h"])

    def test_quotes_and_shifts_do_not_hide_commands(self):
        self.check("deny", ["git commit -m $'don\\'t' && git push origin main", "(( x = 1 << 2 ))\ngit push origin main",
                            "for ((i=0; i<3; i++)); do gh pr merge $i; done", "((ls); gh pr merge 1)", "if (( 1 << 2 )); then gh pr merge 1; fi",
                            "(( x = $(gh pr merge 1) ))"])
        self.check("allow", ["git commit -m $'gh pr merge\\n' && ls", "echo $((1<<2)); ls"])


class OtherRepoTest(unittest.TestCase):
    """다른 폴더에서 연 세션이 서비스 레포를 향해 부르는 명령."""

    def check(self, verdict, commands, **kw):
        shop = guard.Project("acme/shop", "develop", ["gh workflow run", "gh api -X", "./go.sh"], ["pay up"], ["/work/shop"])
        kw = {"projects": [shop, guard.Project("acme/site", folders=["/work/site"])], "origin": {d: "https://github.com/acme/tools" for d in ("/manager", "/work/shopping")}.get, **kw}
        for c in commands:
            with self.subTest(c):
                context = guard.Context(cwd="/manager", home=HOME, **kw)
                self.assertEqual(guard.decide("Bash", {"command": c}, context)[0], verdict)

    def test_deploy_approval_is_asked_for_every_repo(self):
        approve = "actions/runs/12/pending_deployments"
        commands = [
            f"gh api -X POST repos/acme/site/{approve} -f state=approved", f"gh api repos/acme/none/{approve} --input a.json",
            f'R=acme/site; gh api --method=POST "/repos/$R/actions/runs/$ID/pending_deployments" -F "environment_ids[]=1"',
            f"for r in acme/site acme/none; do gh api -X POST repos/$r/{approve}; done", f"E=repos/acme/site/{approve}; gh api $E -f state=approved",
            f"gh api -X POST https://api.github.com/repos/acme/site/{approve}", f"gh api -X POST repos/{{owner}}/{{repo}}/{approve}",
            f"gh api -X POST repositories/99/{approve}", "gh api -X POST repos/acme/site/actions/runs/12/deployment_protection_rule -f state=approved",
            "gh api graphql -f query='mutation { approveDeployments(input: {}) { x } }'", "gh api -X POST repos/acme/site/deployments -f ref=main",
            "gh api repos/acme/site/releases -f tag_name=v1", "gh api -X POST repos/acme/site/actions/workflows/deploy.yml/dispatches -f ref=main",
            "gh api repos/acme/site/actions/workflows/ci.yml/dispatches -f 'inputs[environment]=production'",
            "gh api repos/acme/site/dispatches -f event_type=deploy", f"gh api -Xpost repos/acme/site/{approve} --input a.json", f"gh api -iX POST repos/acme/site/{approve}",
            'gh api -X POST "$BASE/actions/runs/12/pending_deployments" --input a.json', 'BASE=$(cat b); gh api -X POST "${BASE}/12/pending_deployments" -f state=approved',
            'gh api -X POST "$(gh api repos/acme/site/actions/runs/12 -q .url)/pending_deployments" --input a.json', 'gh api "$API/repos/acme/site/releases" -f tag_name=v1',
            'gh api -X POST "$REPO_API/actions/workflows/deploy.yml/dispatches" -f ref=main', "gh api -X POST repos/$R/releases -f tag_name=v1",
            "Q='mutation { approveDeployments(input: {}) { x } }'; gh api graphql -f query=\"$Q\"",
            "gh api graphql --input - <<'EOF'\n{\"query\": \"mutation { approveDeployments }\"}\nEOF",
            "gh api graphql -f query=\"$(cat <<'EOF'\nmutation { approveDeployments }\nEOF\n)\""]
        self.check("ask", commands)
        self.check("ask", commands, projects=[])  # 등록한 프로젝트가 없어도 묻는다
        self.check("deny", commands, worker=True)
        self.check("allow", [
            f"gh api repos/acme/site/{approve}", f"gh api -X GET repos/acme/site/{approve} -f per_page=1", "gh api repos/acme/site/deployments",
            "gh api repos/acme/site/releases", "gh api repos/acme/site/issues/1/comments -f body=pending_deployments",
            "gh api -X POST repos/acme/site/actions/workflows/ci.yml/dispatches -f ref=main", "gh api -X POST repos/acme/product/dispatches -f event_type=ci",
            "gh api repos/acme/site/issues/3/comments -f body='approveDeployments 설명'", "gh api $E --jq '.[] | select(.body | contains(\"approveDeployments\"))'",
            'gh api repos/acme/site/issues/3/comments -f body="$B/pending_deployments"', "gh api graphql -f query='query { repository { deployments(first: 1) { nodes { id } } } }'"])

    def test_rules_of_the_repo_named_in_the_command(self):
        self.check("ask", [
            "gh -R acme/shop workflow run ci.yml", "gh workflow run ci.yml --repo acme/shop", "gh workflow run ci.yml --repo=acme/shop",
            "gh workflow run ci.yml -Racme/shop", "gh workflow run ci.yml -R https://github.com/Acme/Shop.git", "gh workflow run ci.yml -R github.com/acme/shop",
            "GH_REPO=acme/shop gh workflow run ci.yml", "env GH_REPO=acme/shop gh workflow run ci.yml", "export GH_REPO=acme/shop; gh workflow run ci.yml",
            "R=acme/shop; gh workflow run ci.yml -R $R", "bash -c 'gh workflow run ci.yml -R acme/shop'", "gh api -X PATCH repos/acme/shop/issues/1 -f state=closed",
            "gh api /repos/ACME/shop/issues/1 -X PATCH"])
        self.check("deny", ["gh api -X PATCH repos/acme/shop/git/refs/heads/develop -f sha=a", "gh api -XPATCH repos/acme/shop/git/refs/heads/develop -f sha=a"])
        self.check("allow", [
            "gh workflow run ci.yml", "gh workflow run ci.yml -R acme/site", "gh workflow run ci.yml -R other/shop", "gh pr list -R acme/shop", "gh api repos/acme/shop/pulls",
            "gh api -X PATCH repos/acme/site/issues/1 -f state=closed", "gh api -X PATCH repos/acme/site/git/refs/heads/develop -f sha=a",
            "gh workflow run ci.yml -R acme/site; gh pr list -R acme/shop", 'gh pr comment 3 -R acme/site --body "gh workflow run ci.yml -R acme/shop"'])

    def test_registered_deploy_is_asked_in_any_folder(self):
        """배포할 커밋만 담은 폴더에서, 레포 밖에 있는 배포 스크립트를 부르는 방식이다. 등록은 레포 안 경로로 되어 있다."""
        tool = "/home/me/.claude/plugins/cache/market/tool/1.0.0/scripts/deploy.sh"
        api = guard.Project("acme/api", "main", ["sudo systemctl restart api", "sudo systemctl reload caddy", "scripts/deploy.sh", "python3 tools/daily/send.py"], ["eas build"], ["/work/api"])
        kw = {"projects": [api, guard.Project("acme/site", folders=["/work/site"])]}
        folder = "/spaces/api/deploy-1a2b3c4"
        commands = [
            f"cd {folder} && bash {tool} 2>&1 | tail -25", f"W={folder}; cd $W && time bash {tool}", f'cd "$W" && bash "{tool}" --skip-build',
            f"git -C /work/api worktree add -q --detach {folder} 1a2b3c4 && cd {folder} && bash {tool}", 'bash "${CLAUDE_PLUGIN_ROOT}/scripts/deploy.sh"',
            f"cd /tmp && {tool}", "cd /home/me/tool/scripts && ./deploy.sh", f"(cd {folder}; nohup bash {tool} > out.log 2>&1 &)", f"S={tool}; bash $S", f"S={tool}; $S",
            f"bash -x {tool}", f"bash -euo pipefail {tool}", f"source {tool}", f"env A=1 bash {tool}", f"/bin/bash {tool}", f"bash -c 'cd {folder} && {tool}'",
            "sudo systemctl restart api", "sudo systemctl reload caddy", "ssh me@prod.example.com 'sudo systemctl restart api'",
            "ssh -i ~/.ssh/k me@prod.example.com 'sudo mv /opt/api/new.jar /opt/api/app.jar && sudo systemctl restart api'",
            f'bash "$(ls -d /home/me/x/*/scripts/deploy.sh | sort -V | tail -1)"', f'S=$(ls -d /home/me/x/*/scripts/deploy.sh | tail -1); cd {folder} && bash "$S"',
            'bash "$(find /home/me/x -name deploy.sh | head -1)"', f"for s in {tool}; do bash $s; done", f"bash < {tool}", f"cat {tool} | bash", f"echo {tool} | xargs bash",
            f"setsid bash {tool}", f"gtimeout 600 bash {tool}", f"bash +x {tool}", "bash.exe scripts/deploy.sh", '"C:/Program Files/Git/bin/bash.exe" C:/x/deploy.sh',
            "sudo systemctl restart api.service", "sudo service api restart", f"ssh me@prod.example.com 'bash -s' < {tool}",
            "ssh me@prod.example.com 'bash -s' <<'E'\nsudo systemctl restart api\nE",
            "cd tools/daily && python3 send.py", "python3 -u /work/api/tools/daily/send.py", "eas build --platform ios"]
        self.check("ask", commands, **kw)
        self.check("ask", commands[:5], origin={folder: "git@github.com:acme/api.git"}.get, **kw)
        self.check("deny", commands, worker=True, **kw)
        self.check("allow", [f"cd {folder} && bash {tool} --dry-run", f"cat {tool}", f"bash -n {tool}", f"grep -n ssh {tool}", "git add scripts/deploy.sh", "systemctl status api", f"cat {tool} | bash -n", f"ls {tool}; bash scripts/build.sh", f"cat {tool} | grep ssh", f"ls {tool} | xargs wc -l",
                             "git commit -m 'scripts/deploy.sh'", "python3 tools/daily/read.py", "bash scripts/build.sh", f"cd {folder} && ./gradlew bootJar"], **kw)

        for c in (r"bash C:\x\deploy.sh", r".\scripts\deploy.sh", r'& "C:\Program Files\Git\bin\bash.exe" C:\x\deploy.sh', r"& 'C:\x\deploy.sh'", "bash.exe C:/x/deploy.sh"):
            with self.subTest(c):
                self.assertEqual(guard.decide("PowerShell", {"command": c}, guard.Context(cwd="/none", home=HOME, **kw))[0], "ask")

    def test_origin_tells_the_project(self):
        for url in ("https://github.com/Acme/Shop.git", "git@github.com:acme/shop.git", "ssh://git@github.com/acme/shop", "https://github.com/acme/shop/"):
            kw = {"origin": {"/copy": url, "/manager": "https://github.com/acme/tools"}.get}
            self.check("ask", ["cd /copy && gh workflow run ci.yml", "cd /copy && gh api -X PATCH repos/{owner}/{repo}/issues/1"], **kw)
            self.check("deny", ["cd /copy && git push origin develop", "git -C /copy push origin develop"], **kw)
            self.check("allow", ["cd /copy && gh pr list", "(cd /copy); gh workflow run ci.yml"], **kw)

    def test_unknown_folder_uses_every_rule(self):
        self.check("ask", ["cd /none && gh workflow run ci.yml", 'cd "$X" && gh workflow run ci.yml', 'cd "$X" && cd sub && gh workflow run ci.yml'])
        self.check("ask", ["cd /none && gh api graphql -X POST -f query='mutation { x }'", 'cd /none && gh api graphql -f query="$Q" -X POST', "pushd /work/shop && gh workflow run ci.yml", "gh.exe workflow run ci.yml -R acme/shop"])
        self.check("deny", ["gh.exe pr merge 3"])
        self.check("allow", ['cd "$(git rev-parse --show-toplevel)" && gh workflow run ci.yml', "R=$(git rev-parse --show-toplevel); cd $R && gh workflow run ci.yml",
                             "cd /none && gh api -X GET search/issues -f q=a", "cd /none && gh api graphql -X POST -f query='query($o: String!) { x }'"])
        self.check("allow", ["cd /none && gh pr list", 'cd "$X" && gh workflow run ci.yml -R acme/site', '(cd "$X" && ls); gh workflow run ci.yml',
                             'cd "$X"; cd /manager && gh workflow run ci.yml', "gh api graphql -f query='query { viewer { login } }'"])

    def test_unreadable_repo_uses_every_rule(self):
        self.check("ask", ['gh workflow run ci.yml -R "$X"', 'gh workflow run ci.yml -R "$(cat repo.txt)"', "for r in acme/site acme/shop; do gh workflow run ci.yml -R $r; done",
                           "gh api -X PATCH repos/{owner,x}/shop/issues/1", "gh api -X PATCH repositories/99/issues/1"])
        self.check("allow", ['gh pr list -R "$X"', "gh api repos/$R/pulls"])

    def test_case_inside_parentheses_keeps_the_folder(self):
        commands = ["(cd /state && case x in x) true;; esac; rm -rf projects)", "(cd /state && case x in x) echo a > a.json;; esac)", "cd /state; (cd /tmp; ls); rm a.json"]
        self.check("deny", commands, closed=["/state"])

    def test_rules_of_the_folder_moved_into(self):
        self.check("ask", ["cd /work/shop && gh workflow run ci.yml", "cd /work/shop/api && gh workflow run ci.yml", "./go.sh", "cd /work/site && ./go.sh", "cd /work/shop && pay up", "(cd /work/shop && gh workflow run ci.yml)", "(cd /work/shop; case x in a) gh workflow run ci.yml;; esac)", "(cd /work/shop; case x in a) ls;; (b) ls;; esac; gh workflow run ci.yml)",
                           "(cd /work/shop; case x in a) (cd /manager; ls);; esac; gh workflow run ci.yml)", "(cd /work/shop && bash -c 'gh workflow run ci.yml')", "cd /work/shop && (npm test) && gh workflow run ci.yml",
                           "cd /work/shop && x=$(cd /manager && pwd); gh workflow run ci.yml", "cd /work/shop && eval 'gh workflow run ci.yml'", "cd /work/shop && find . -name a -exec true {} \\; && gh workflow run ci.yml",
                           "cd /work/shop && gh api -X PATCH repos/{owner}/{repo}/issues/1"])
        self.check("deny", ["cd /work/shop && git push origin develop", "git -C /work/shop push origin develop"])
        self.check("allow", ["gh workflow run ci.yml", "cd /work/site && gh workflow run ci.yml", "cd /work/shopping && gh workflow run ci.yml", "(cd /work/shop && npm test); gh workflow run ci.yml", "(cd /work/shop; case x in a) ls;; esac); gh workflow run ci.yml", "(cd /work/shop && npm test); (gh workflow run ci.yml)",
                             "(cd /work/shop && git pull); git push origin develop", 'x="$(cd /work/shop && pwd)"; gh workflow run ci.yml', "bash -c 'cd /work/shop'; gh workflow run ci.yml", "git push origin develop", "cd /work/shop && npm test"])


class ToolTest(unittest.TestCase):
    def decide(self, tool, **kw):
        return guard.decide(tool, kw, ctx())[0]

    def test_read(self):
        self.assertEqual(self.decide("Read", file_path="/repo/.env"), "deny")
        self.assertEqual(self.decide("Read", file_path="/repo/.env.example"), "allow")
        self.assertEqual(self.decide("Grep", pattern="KEY", path="/repo/.env", output_mode="content"), "deny")

        self.assertEqual(self.decide("Grep", pattern="KEY", path="/repo", glob=".env", output_mode="content"), "deny")
        self.assertEqual(self.decide("Grep", pattern="KEY", path="/repo", glob=".env"), "allow")

    def test_other_shell_tools(self):
        for tool in ("Monitor", "PowerShell"):
            self.assertEqual(self.decide(tool, command="git push origin main"), "deny")

    def test_mcp(self):
        self.assertEqual(self.decide("mcp__github__merge_pull_request", number=1), "deny")
        for name in ("mcp__vercel__deploy_to_vercel", "mcp__supabase__create_project", "mcp__supabase__apply_migration"):
            self.assertEqual(self.decide(name), "ask")
        for name in ("mcp__vercel__list_deployments", "mcp__github__list_pulls", "WebSearch", "Task"):
            self.assertEqual(self.decide(name), "allow")

    def test_questions_to_user_are_left_alone(self):
        for name in ("AskUserQuestion", "ExitPlanMode"):
            self.assertEqual(self.decide(name), "pass")


class MaskTest(unittest.TestCase):
    def test_secrets_are_masked(self):
        for text, secret in (("curl -H 'Authorization: Bearer abc.def'", "abc.def"), ("PASSWORD=hunter2 run", "hunter2"),
                             ("git clone https://me:pw123@host/x", "pw123"), ("x ghp_" + "a1" * 18, "ghp_a1"), ("login --token s3cr3t", "s3cr3t"),
                             ("x sk-ant-" + "b2" * 20, "sk-ant-b2")):
            with self.subTest(text):
                self.assertNotIn(secret, guard_hook.mask(text))
        for text in ("curl -d '{\"password\":\"hunter2\"}' x", "mysql -phunter2", "curl -u me:hunter2 x", "export DB_PASS=hunter2", "sshpass -p hunter2 ssh x",
                     "redis-cli -a hunter2", "curl -H 'Cookie: session=hunter2; b=hunter2'", "curl -H 'Authorization: hunter2'", "curl x?key=hunter2",
                     "gh secret set API_KEY --body hunter2", "x " * 190 + "password=hunter2hunter2" * 9):
            with self.subTest(text):
                self.assertNotIn("hunter2", guard_hook.mask(text))
        self.assertEqual(guard_hook.mask("npm test"), "npm test")

    def test_long_words_are_fast(self):
        start = time.process_time()  # 다른 프로그램이 바빠도 흔들리지 않는다
        for word in ("aB3", "token", "token=", "a-"):
            guard_hook.mask("echo " + word * 20000)
            guard.decide("Bash", {"command": "echo " + word * 20000}, ctx())
        self.assertLess(time.process_time() - start, 5)
        self.assertEqual(bash("jq -r --arg d x '" + "{number,title,state,url} | " * 40 + "' a.json"), "allow")
        self.assertEqual(bash("cat " + "{a,b,c,d}" * 40), "allow")
        self.assertLess(time.process_time() - start, 5)


class HookTest(TempCase):
    def setUp(self):
        super().setUp()
        self.ok("init", "--state-dir", self.state, "--machine", "test-pc")
        self.repo = self.tmp / "sample"
        git(self.tmp, "init", "-q", "-b", "main", str(self.repo))
        self.ok("project", "add", "sample", "--repo", "o/sample", "--local-path", self.repo, "--deploy-command", "make release")

    def hook(self, command=None, raw=None, args=(), folder=None, **more):
        data = raw if raw is not None else json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(folder or self.repo), **more})
        err, stdin = io.StringIO(), mock.Mock(buffer=io.BytesIO(data.encode()))
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(folder or self.repo)}), mock.patch.object(sys, "stdin", stdin):
            code, out, err = self.cli("guard", *args)
        return code, json.loads(out)["hookSpecificOutput"] if out.strip() else None, err

    def test_answers(self):
        self.assertEqual(self.hook("ls")[1]["permissionDecision"], "allow")
        self.assertEqual(self.hook("make release")[1]["permissionDecision"], "ask")
        code, out, _ = self.hook("git push")  # main에 있다
        self.assertEqual((code, out["permissionDecision"]), (0, "deny"))
        self.assertTrue(out["permissionDecisionReason"])
        self.assertIsNone(self.hook(raw=json.dumps({"tool_name": "AskUserQuestion", "tool_input": {}}))[1])

    def test_worker_folder(self):
        folder = self.tmp / "work"
        folder.mkdir()
        config.set_worker("sample/T1/run-1", {"path": str(folder), "role": "implement", "handle": "x"})
        self.assertEqual(self.hook("make release", folder=folder)[1]["permissionDecision"], "deny")
        self.assertEqual(self.hook("harness task done sample T1", folder=folder)[1]["permissionDecision"], "deny")

    def test_other_folder_uses_the_rules_of_the_repo(self):
        folder, work, tools = self.tmp / "manager", self.tmp / "work", self.tmp / "tools"
        folder.mkdir(), work.mkdir()
        git(self.tmp, "init", "-q", "-b", "main", str(tools))
        git(tools, "remote", "add", "origin", "https://github.com/o/tools.git")
        config.set_worker("sample/T1/run-1", {"path": str(work), "role": "implement", "handle": "x"})
        self.ok("project", "set", "sample", "--base-branch", "develop", "--deploy-command", "gh workflow run", "--deploy-command", "make release")
        for command, verdict in (("gh workflow run ci.yml -R o/sample", "ask"), ("gh workflow run ci.yml", "ask"), (f"cd '{tools.as_posix()}' && gh workflow run ci.yml", "allow"), ("make release", "ask"), (f"cd '{self.repo.as_posix()}' && make release", "ask"),
                                 (f"cd '{work.as_posix()}' && make release", "ask"), (f"git -C '{self.repo.as_posix()}' push origin develop", "deny"),
                                 ("gh api -X POST repos/o/none/actions/runs/1/pending_deployments", "ask")):
            with self.subTest(command):
                self.assertEqual(self.hook(command, folder=folder)[1]["permissionDecision"], verdict)

    def test_broken_project_blocks_only_its_own_sessions(self):
        folder, file = self.tmp / "manager", self.state / "projects/sample/project.json"
        folder.mkdir()
        good = json.loads(file.read_text(encoding="utf-8"))
        for text in ("<<<<<<< HEAD", "[]", json.dumps({**good, "schema": 99}), json.dumps({**good, "deploy_commands": None}), json.dumps({**good, "repo": 3})):
            file.write_text(text, encoding="utf-8")
            with self.subTest(text[:20]):
                for command, verdict in (("ls", "allow"), ("gh workflow run ci.yml -R o/sample", "allow"), ("gh api -X POST repos/o/sample/actions/runs/1/pending_deployments", "ask")):
                    self.assertEqual(self.hook(command, folder=folder)[1]["permissionDecision"], verdict)
                self.assertEqual(guard_hook.all_projects(self.state)[1], ["sample"])
        file.write_text("<<<<<<< HEAD", encoding="utf-8")
        self.assertEqual(self.hook("ls")[0], 2)
        with config.edit() as c:
            c.update(guard_projects=["other"], guard_command=sys.executable)
        self.assertEqual(doctor.check_guard()[0], "warn")

    def test_unregistered_copy_is_known_by_origin(self):
        copy, plain = self.tmp / "copy", self.tmp / "plain"
        plain.mkdir()
        git(self.tmp, "init", "-q", "-b", "main", str(copy))
        with config.edit() as c:
            c["guard_projects"] = []
        for command, folder, verdict in (("make release", copy, "ask"), ("make release", plain, "ask"), ("make test", copy, "allow")):
            self.assertEqual(self.hook(command, folder=folder)[1]["permissionDecision"], verdict)
        self.assertEqual(guard_hook.origin(copy), None)
        git(copy, "remote", "add", "origin", "https://github.com/o/sample.git")
        self.assertEqual(guard.repo_name(guard_hook.origin(copy)), "o/sample")
        self.assertEqual(guard_hook.origin(self.tmp / "none"), None)

    def test_broken_input_blocks(self):
        for raw in ("", "{", "[]", "{}", '{"tool_name": "Bash", "tool_input": "x"}', '{"tool_name": "Bash", "tool_input": {"command": 3}}'):
            with self.subTest(raw):
                code, _, err = self.hook(raw=raw)
                self.assertEqual(code, 2)
                self.assertIn("guard uninstall", err)

    def test_bug_in_guard_blocks(self):
        with mock.patch.object(guard, "decide", side_effect=RuntimeError("버그")):
            self.assertEqual(self.hook("ls")[0], 2)

    def test_works_without_settings_or_state(self):
        with mock.patch.dict(os.environ, {"AGENT_HARNESS_HOME": str(self.tmp / "none")}):
            self.assertEqual(self.hook("ls")[1]["permissionDecision"], "allow")
            self.assertEqual(self.hook("cat .env")[1]["permissionDecision"], "deny")

    def test_codex_gets_only_what_it_supports(self):
        self.assertEqual(self.hook("ls", args=("--codex",))[:2], (0, None))
        self.assertEqual(self.hook("make release", args=("--codex",))[1]["permissionDecision"], "deny")

    def test_log_and_stats(self):
        for c in ("ls", "ls", "cat .env", "make release", "curl -H 'Authorization: Bearer abc'"):
            self.hook(c)
        rows = guard_hook.records()
        self.assertEqual([r["verdict"] for r in rows], ["allow", "allow", "deny", "ask", "allow"])
        self.assertEqual((rows[0]["project"], rows[0]["who"]), ("sample", "manager"))
        self.assertNotIn("Bearer abc", json.dumps(rows))
        self.assertEqual((rows[0]["text"], rows[4]["text"]), ("ls", "curl"))
        self.assertIn("cat .env", rows[2]["text"])
        stats = json.loads(self.ok("guard", "stats", "--json"))
        self.assertEqual((stats["total"], stats["ask"], stats["deny"]), (5, 1, 1))

    def test_merge_keeps_the_task_in_the_log(self):
        for c in ("harness task merge sample T1", "harness task start sample T1"):
            self.hook(c)
        self.assertEqual([x["text"] for x in guard_hook.records()], ["harness task merge sample T1", "harness task"])

    def test_log_failure_does_not_block(self):
        log = config.config_dir() / "log"
        log.write_text("파일", encoding="utf-8")
        self.assertEqual(self.hook("ls")[1]["permissionDecision"], "allow")

    def test_strange_letters_do_not_block(self):
        raw = '{"tool_name": "Bash", "tool_input": {"command": "echo \\ud83d --no-verify; \\ud83d"}}'
        self.assertEqual(self.hook(raw=raw)[1]["permissionDecision"], "allow")
        self.assertEqual(len(guard_hook.records()), 1)

    def test_registered_command_must_be_one(self):
        for bad in ("a && b", "cd x", " "):
            with self.subTest(bad):
                self.assertNotEqual(self.cli("project", "set", "sample", "--deploy-command", bad)[0], 0)


class DoctorTest(TempCase):
    def test_log_that_cannot_be_written_is_reported(self):
        self.assertEqual(doctor.check_guard()[0], "ok")
        config.config_dir().mkdir(exist_ok=True)
        (config.config_dir() / "log").write_text("파일", encoding="utf-8")
        with config.edit() as c:
            c["guard_projects"] = ["sample"]
        self.assertEqual(doctor.check_guard()[0], "warn")


class InstallTest(HookTest):
    def install(self, exe="/opt/harness/bin/harness"):
        with mock.patch.object(guard_hook, "executable", return_value=exe):
            return self.ok("guard", "install", "sample")

    def settings(self):
        return json.loads((self.repo / ".claude/settings.local.json").read_text(encoding="utf-8"))

    def test_install_keeps_other_settings_and_uninstall_restores(self):
        f = self.repo / ".claude/settings.local.json"
        f.parent.mkdir()
        before = {"permissions": {"ask": ["Bash(git push:*)"]}, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "other"}]}]}}
        f.write_text(json.dumps(before), encoding="utf-8")
        out = self.install()
        self.assertIn("Bash(git push:*)", out)
        self.assertIn("other", out)
        self.install()
        s = self.settings()
        self.assertEqual(len(s["hooks"]["PreToolUse"]), 2)
        h = s["hooks"]["PreToolUse"][1]["hooks"][0]
        self.assertEqual((h["command"], h["args"], h["onFailure"]), ("/opt/harness/bin/harness", ["guard"], "block"))
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.ok("guard", "uninstall", "sample")
        self.assertEqual(self.settings(), before)

    def test_nothing_is_installed_by_default(self):
        self.assertFalse(guard_hook.enabled("sample"))
        self.assertFalse((self.repo / ".claude").exists())

    def test_development_folder_is_refused(self):
        with self.assertRaises(Refused):
            guard_hook.executable()

    def test_broken_settings_are_not_overwritten(self):
        f = self.repo / ".claude/settings.local.json"
        f.parent.mkdir()
        f.write_text("{", encoding="utf-8")
        with mock.patch.object(guard_hook, "executable", return_value="/x"), self.assertRaises(HarnessError):
            guard_hook.install("sample")
        self.assertEqual(f.read_text(encoding="utf-8"), "{")

    def test_agent_cannot_edit_the_hook_file(self):
        def edit():
            raw = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": str(self.repo / ".claude/settings.local.json")}, "cwd": str(self.repo)})
            return self.hook(raw=raw)[1]["permissionDecision"]
        self.assertEqual(edit(), "allow")
        self.install()
        self.assertEqual(edit(), "deny")

    def test_doctor_finds_missing_hook(self):
        exe = self.tmp / "harness"
        exe.write_text("", encoding="utf-8")
        self.install(str(exe))
        with mock.patch.object(guard_hook, "ready"):
            self.assertEqual(doctor.check_guard()[0], "ok")
            (self.repo / ".claude/settings.local.json").write_text("{}", encoding="utf-8")
            self.assertEqual(doctor.check_guard()[0], "fail")

    def worker(self):
        folder = self.tmp / "work"
        git(self.tmp, "init", "-q", str(folder))
        config.set_worker("sample/T1/run-1", {"path": str(folder), "role": "implement", "handle": "x"})
        return folder

    def test_worker_folder_gets_hook_only_when_enabled(self):
        folder = self.worker()
        guard_hook.prepare("sample", folder)
        self.assertFalse((folder / ".claude").exists())
        self.install()
        with mock.patch.object(guard_hook, "ready") as ready:
            guard_hook.prepare("sample", folder)
        ready.assert_called_once_with("/opt/harness/bin/harness")
        self.assertTrue((folder / ".claude/settings.local.json").exists())

    def test_uninstall_goes_on_after_a_failure(self):
        folder = self.worker()
        self.install()
        with mock.patch.object(guard_hook, "ready"):
            guard_hook.prepare("sample", folder)
        (self.repo / ".claude/settings.local.json").write_text("{", encoding="utf-8")
        code, out, _ = self.cli("guard", "uninstall", "sample")
        self.assertEqual(code, 1)
        self.assertIn(str(self.repo), out)
        self.assertNotIn("PreToolUse", (folder / ".claude/settings.local.json").read_text(encoding="utf-8"))
        self.assertFalse(guard_hook.enabled("sample"))

    def test_empty_hooks_and_missing_repo(self):
        f = self.repo / ".claude/settings.local.json"
        f.parent.mkdir()
        f.write_text('{"hooks": null, "permissions": null}', encoding="utf-8")
        self.install()
        self.repo.rename(self.tmp / "moved")
        self.ok("guard", "uninstall", "sample")

    @unittest.skipIf(os.name == "nt", "심볼릭 링크")
    def test_link_is_kept(self):
        real = self.tmp / "mine.json"
        real.write_text("{}", encoding="utf-8")
        f = self.repo / ".claude/settings.local.json"
        f.parent.mkdir()
        f.symlink_to(real)
        self.install()
        self.assertTrue(f.is_symlink())
        self.assertIn("PreToolUse", real.read_text(encoding="utf-8"))
