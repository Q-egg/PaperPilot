"""Verify the complete-service entry point without starting Docker in the test suite."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import os
import runpy
import shutil
from subprocess import CompletedProcess, run
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import app


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(redirect_stderr(StringIO()))
        self.enterContext(patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}, clear=True))
        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.which = self.enterContext(patch("app.shutil.which", return_value="/usr/bin/tool"))
        self.run = self.enterContext(patch("app.subprocess.run"))

    def launch(self, *codes):
        self.run.side_effect = [CompletedProcess([], code) for code in codes]
        result = app.main()
        return result, [item.args[0] for item in self.run.call_args_list]

    def test_pycharm_runs_the_full_service_from_the_project_root(self):
        root = Path(__file__).resolve().parents[2]
        result, commands = self.launch(0)
        self.assertEqual(result, 0)
        self.assertEqual(commands, [["bash", "scripts/demo.sh"]])
        self.assertEqual(self.run.call_args.kwargs["cwd"], root)
        self.assertTrue((root / commands[-1][1]).is_file())
        env = self.run.call_args.kwargs["env"]
        self.assertEqual(env["PYTHON"], sys.executable)
        self.assertIn("/Applications/Docker.app/Contents/Resources/bin", env["PATH"].split(os.pathsep))
        self.assertEqual(os.environ["PATH"], "/usr/bin:/bin")

    def test_missing_prerequisite_stops_before_startup(self):
        for missing in ("docker", "bash"):
            with self.subTest(tool=missing):
                self.which.side_effect = lambda tool, **kw: None if tool == missing else tool
                self.assertNotEqual(app.main(), 0)
                self.run.assert_not_called()

    def test_linux_preserves_python_override_and_propagates_service_failure(self):
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, {"PYTHON": "/opt/python3.11"}):
            result, commands = self.launch(3)
        self.assertEqual(result, 3)
        self.assertEqual(commands, [["bash", "scripts/demo.sh"]])
        self.assertEqual(self.run.call_args.kwargs["env"]["PYTHON"], "/opt/python3.11")

    def test_opens_one_time_browser_link_without_logging_credentials(self):
        scripts = Path(__file__).resolve().parents[2] / "scripts"
        config = {"PAPER_HTTP_PORT": "18085", "PAPER_API_TOKEN": "local-test-key"}
        address = "http://127.0.0.1:18085/"
        ticket = "b" * 64
        with patch.object(sys, "path", [str(scripts), *sys.path]), \
             patch("dotenv.dotenv_values", return_value=config), \
             patch("requests.Session") as session, \
             patch("webbrowser.open_new_tab", return_value=True) as launch:
            client = session.return_value.__enter__.return_value
            client.post.return_value.json.return_value = {"ticket": ticket}
            runpy.run_path(str(scripts / "launch.py"), run_name="__main__")
        self.assertFalse(client.trust_env)
        client.post.assert_called_once_with(address + "api/access", headers={
            "Authorization": "Bearer " + config["PAPER_API_TOKEN"]}, allow_redirects=False, timeout=8)
        launch.assert_called_once_with(address + "#ticket=" + ticket)
        self.assertNotIn(ticket, sys.stdout.getvalue())
        self.assertNotIn(config["PAPER_API_TOKEN"], sys.stdout.getvalue())


class ServiceScriptTests(unittest.TestCase):
    def launch(self, *args, platform="Darwin", probe=0, start=0):
        # Run the real shell entry point with disposable stand-ins for Docker and Python.
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "scripts").mkdir()
        shutil.copyfile(app.ROOT / "scripts/demo.sh", root / "scripts/demo.sh")
        (root / "paper/bin").mkdir(parents=True)
        for name, body in {
            "uname": 'echo "$PLATFORM"',
            "docker": 'echo "docker $*" >>calls\ncase "$1" in info) exit "$PROBE";; desktop) exit "$START";; esac',
            "paper/bin/python": 'echo "python $*" >>calls',
        }.items():
            tool = root / name
            tool.write_text("#!/bin/sh\n" + body + "\n")
            tool.chmod(0o700)
        env = {"PATH": f"{root}:/usr/bin:/bin", "PLATFORM": platform, "PROBE": str(probe), "START": str(start)}
        result = run(["bash", "scripts/demo.sh", *args], cwd=root, env=env, capture_output=True, text=True)
        return result.returncode, (root / "calls").read_text().splitlines()

    def test_starts_docker_desktop_before_compose_when_needed(self):
        code, calls = self.launch(probe=1)
        self.assertEqual(code, 0)
        self.assertEqual(calls[:3], ["docker info", "docker desktop start --timeout 120", "docker compose version"])
        self.assertEqual(calls.count("docker info"), 1)
        self.assertEqual(calls[-1], "python -B scripts/launch.py")

    def test_desktop_failure_prevents_service_launch(self):
        self.assertEqual(self.launch(probe=1, start=7), (7, ["docker info", "docker desktop start --timeout 120"]))
        self.assertEqual(self.launch(platform="Linux", probe=1), (1, ["docker info"]))

    def test_independent_check_probes_once_and_does_not_open_browser(self):
        code, calls = self.launch("--check")
        self.assertEqual(code, 0)
        self.assertEqual(calls[:2], ["docker info", "docker compose version"])
        self.assertEqual(calls.count("docker info"), 1)
        self.assertIn("scripts/bench_local.py contracts", calls[-1])
        self.assertNotIn("python -B scripts/launch.py", calls)
