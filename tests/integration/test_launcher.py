"""Verify the complete-service entry point without starting Docker in the test suite."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import os
import runpy
from subprocess import CompletedProcess
import sys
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
        result, commands = self.launch(0, 0)
        self.assertEqual(result, 0)
        self.assertEqual(commands, [["docker", "info"], ["bash", "scripts/demo.sh"]])
        self.assertEqual(self.run.call_args.kwargs["cwd"], root)
        self.assertTrue((root / commands[-1][1]).is_file())
        env = self.run.call_args.kwargs["env"]
        self.assertEqual(env["PYTHON"], sys.executable)
        self.assertIn("/Applications/Docker.app/Contents/Resources/bin", env["PATH"].split(os.pathsep))
        self.assertEqual(os.environ["PATH"], "/usr/bin:/bin")

    def test_starts_docker_desktop_before_compose_when_needed(self):
        result, commands = self.launch(1, 0, 0)
        self.assertEqual(result, 0)
        self.assertEqual(commands[1][:3], ["docker", "desktop", "start"])
        self.assertEqual(commands[-1], ["bash", "scripts/demo.sh"])

    def test_desktop_failure_prevents_service_launch(self):
        result, commands = self.launch(1, 7)
        self.assertEqual(result, 7)
        self.assertEqual(len(commands), 2)
        self.assertNotIn("bash", [args[0] for args in commands])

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
