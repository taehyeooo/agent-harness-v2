import json
import os
import subprocess
import sys
from pathlib import Path

from tests.helpers import ROOT, TempCase


class CliTest(TempCase):
    def init(self):
        self.ok("init", "--state-dir", self.state, "--machine", "test-pc")

    def config(self):
        return json.loads((Path(os.environ["AGENT_HARNESS_HOME"]) / "config.json").read_text(encoding="utf-8"))

    def test_init_writes_config_outside_repo(self):
        self.init()
        self.assertEqual(self.config()["state_dir"], str(self.state))
        self.assertEqual(self.config()["machine"], "test-pc")

    def test_init_twice_keeps_other_settings(self):
        self.init()
        self.ok("project", "add", "sample", "--repo", "owner/sample", "--local-path", self.tmp)
        self.ok("init", "--state-dir", self.state)
        self.assertEqual(self.config()["local_paths"], {"sample": str(self.tmp)})
        self.assertEqual(self.config()["machine"], "test-pc")

    def test_init_other_folder_needs_replace(self):
        self.init()
        other = self.tmp / "other"
        self.assertEqual(self.cli("init", "--state-dir", other)[0], 1)
        self.assertFalse(other.exists())
        self.ok("init", "--state-dir", other, "--replace")
        self.assertEqual(self.config()["state_dir"], str(other))

    def test_init_refuses_harness_repo(self):
        code, _, err = self.cli("init", "--state-dir", ROOT / "state-test")
        self.assertEqual(code, 2)
        self.assertFalse((ROOT / "state-test").exists())

    def test_command_before_init_explains(self):
        code, _, err = self.cli("status")
        self.assertEqual(code, 2)
        self.assertIn("harness init", err)

    def test_project_add_list_set(self):
        self.init()
        self.ok("project", "add", "sample", "--repo", "owner/sample", "--test-command", "npm test")
        self.ok("project", "set", "sample", "--base-branch", "develop", "--deploy-command", "a", "--deploy-command", "b")
        p = json.loads(self.ok("project", "list", "--json"))[0]
        self.assertEqual((p["slug"], p["base_branch"], p["test_command"]), ("sample", "develop", "npm test"))
        self.assertEqual(p["deploy_commands"], ["a", "b"])

    def test_local_path_stays_out_of_state(self):
        self.init()
        self.ok("project", "add", "sample", "--repo", "owner/sample", "--local-path", self.tmp)
        text = (self.state / "projects/sample/project.json").read_text(encoding="utf-8")
        self.assertNotIn(self.tmp.name, text)

    def test_project_add_rejects_bad_input(self):
        self.init()
        self.ok("project", "add", "sample", "--repo", "owner/sample")
        self.assertEqual(self.cli("project", "add", "sample", "--repo", "owner/sample")[0], 1)
        for slug, repo in (("../x", "o/r"), ("Big", "o/r"), ("ok-1", "not-a-repo"), ("ok-1", "https://x/o/r")):
            with self.subTest(slug=slug, repo=repo):
                self.assertEqual(self.cli("project", "add", slug, "--repo", repo)[0], 2)
        self.assertEqual(self.cli("project", "set", "none", "--base-branch", "x")[0], 1)
        self.assertEqual(self.cli("project", "set", "sample")[0], 2)

    def test_status(self):
        self.init()
        self.assertIn("project add", self.ok("status"))
        self.ok("project", "add", "sample", "--repo", "owner/sample")
        self.assertIn("sample", self.ok("status"))
        self.assertEqual(json.loads(self.ok("status", "sample", "--json"))["projects"][0]["slug"], "sample")
        self.assertEqual(self.cli("status", "none")[0], 1)

    def test_sync_resolve_needs_pair(self):
        self.init()
        self.assertEqual(self.cli("sync", "--resolve", "a")[0], 2)

    def test_module_entry_prints_korean_in_any_locale(self):
        env = {**os.environ, "PYTHONIOENCODING": "ascii"}
        r = subprocess.run([sys.executable, "-m", "harness", "--help"], cwd=ROOT, env=env, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("프로젝트", r.stdout.decode("utf-8"))
