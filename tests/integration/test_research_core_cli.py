"""Run CLI commands with offline model/search doubles and real project stores."""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from benchmarks.offline import MODEL, Offline, prepare
from research_core.__main__ import main
from research_core.runtime.reliability import GatewayError, call, execution_scope


class ClientTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.raw = self.base / "materials"
        self.root = self.base / "state"
        self.enterContext(patch.dict(os.environ, {
            "ORCHESTRA_ROOT": str(self.root), "ORCHESTRA_USER": "cli-user",
            "LANGFUSE_SECRET_KEY": "", "LANGSMITH_TRACING": "false",
        }))

    def cli(self, *args, code=0, machine=True):
        argv = [str(a) for a in args] + (["--json"] if machine else [])
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            actual = main(argv)
        message = stdout.getvalue()
        self.assertEqual(actual, code, message[:1800] + stderr.getvalue()[-1000:])
        return json.loads(message) if machine else message

    def test_real_module_invocation_and_restart(self):
        self.raw.mkdir()
        (self.raw / "idea_sparse.md").write_text("goal")
        (self.raw / "experimental_log.md").write_text("log")
        env = {**os.environ, "ALIYUN_API_KEY": "", "DASHSCOPE_API_KEY": "", "DEEPSEEK_API_KEY": ""}
        result = subprocess.run(
            [sys.executable, "-m", "research_core", "--project", "demo", "--json", "run", "id",
             str(self.raw), "--approvals", "plan,outline", "--max-rounds", "1",
             "--max-cost", "0.25", "--per-user", "1", "--cache-ttl", "0"],
            cwd=Path(__file__).resolve().parents[2], env=env, capture_output=True,
            text=True, check=True, timeout=25,
        )
        report = json.loads(result.stdout)
        self.assertEqual(report["waiting"], "plan")
        self.assertEqual(report["user"], "cli-user")
        self.assertEqual(report["settings"]["max_cost"], .25)
        self.assertTrue(Path(report["delivery"]["report"]).is_file())
        self.assertEqual(self.cli("tasks")["tasks"], [])
        other = self.cli("--project", "demo", "resume", "id")
        self.assertEqual(other["waiting"], "plan")
        self.assertEqual(other["settings"]["cache_ttl"], 0)
        self.assertEqual(self.cli("tasks", "--project", "demo")["tasks"][0]["task_id"], "id")
        self.assertIn("已使用", self.cli("run", "id", self.raw, "--project", "demo", code=2)["error"])
        rejected = self.cli("reject", "id", "--project", "demo", "--note", "需修改")
        self.assertEqual(rejected["status"], "rejected")
        self.assertEqual(self.cli("--project", "demo", "resume", "id", code=3)["status"], "rejected")
        self.assertEqual(self.cli("cancel", "id", "--project", "demo")["status"], "cancelled")

    @unittest.skipUnless(shutil.which("pdflatex") and shutil.which("bibtex"), "requires TeX")
    def test_human_gates_edit_and_delivery(self):
        prepare(self.raw, "supplied")
        with Offline("supplied", latency=0).providers() as provider:
            state = self.cli("run", "paper", self.raw, "--language", "en", "--model", MODEL,
                             "--approvals", "outline,evidence,final", "--estimate", "write=0.1",
                             "--estimate", "review=0.02", "--estimate", "compile=0")
            self.assertEqual(state["waiting"], "outline")
            self.assertTrue(self.cli("status", "paper", "--view", "outline")["outline"]["sections"])
            for gate in ("evidence", "final"):
                count = len(provider.counts)
                self.assertEqual(self.cli("approve", "paper", "--version", "1")["status"], "paused")
                self.assertEqual(len(provider.counts), count)
                state = self.cli("resume", "paper")
                self.assertEqual(state["waiting"], gate, state["reason"])
            patch = self.cli("preview", "paper", "--section", "method", "Changed method")
            self.assertAlmostEqual(patch["estimated_cost"], .12)
            self.assertEqual(patch["nodes"], ["write:method", "review", "compile"])
            text = self.base / "body.txt"
            text.write_text("Our approach routes inputs to a subset of available experts.")
            count = len(provider.counts)
            state = self.cli("edit", "paper", "--manual", "method", text, "--version", "1")
            self.assertEqual(state["plan_version"], 2)
            self.assertEqual(len(provider.counts), count)
            self.assertIn("error", self.cli("edit", "paper", "--unprotect", "method",
                                            "--version", "1", code=2))
            state = self.cli("resume", "paper")
            self.assertEqual(state["results"]["write"]["method"]["text"], text.read_text())
            self.assertEqual(state["waiting"], "final")
            self.cli("approve", "paper")
            state = self.cli("resume", "paper")
            self.assertEqual(state["status"], "completed")
            self.assertTrue(Path(state["delivery"]["files"]["pdf"]).read_bytes().startswith(b"%PDF-"))
            self.assertTrue(self.cli("trace", "paper")["events"])
            self.assertEqual(self.cli("dashboard")["completed"], 1)
            self.assertIn("交付报告", self.cli("status", "paper", machine=False))
            self.cli("edit", "paper", "--unprotect", "method")
            self.assertEqual(self.cli("dashboard")["completed"], 0)

    def test_missing_material_recovery_prompt_budget_and_image_preview(self):
        prepare(self.raw, "missing")
        with Offline("missing", latency=0).providers() as provider:
            state = self.cli("run", "update", self.raw, "--model", MODEL, "--approvals", "outline",
                             "--prompt-limit", "outline=1", code=3)
            self.assertEqual(state["status"], "paused")
            log = self.base / "new.md"
            log.write_text("Router accuracy was 91%.")
            self.cli("edit", "update", "--log", log, "--clear-figures")
            stopped = self.cli("resume", "update", code=3)
            self.assertIn("Token", stopped["reason"])
            self.assertEqual(provider.counts, [])
            self.cli("edit", "update", "--prompt-limit", "outline=64000")
            self.assertEqual(self.cli("resume", "update")["waiting"], "outline")
            # Take a real import from another folder and preview it in a different project.
            other = self.base / "empty"
            other.mkdir()
            self.cli("run", "extra", other, "--project", "other", code=3)
            before = set(self.root.rglob("*.png"))
            image = self.raw / "figures" / "accuracy.png"
            self.cli("preview", "extra", "--project", "other", "--figure", image, "图表")
            self.assertEqual(set(self.root.rglob("*.png")), before)
            state = self.cli("edit", "extra", "--project", "other", "--figure", image, "图表")
            self.assertTrue(Path(state["inputs"]["figures"][0]["path"]).is_file())
            self.assertEqual(len(set(self.root.rglob("*.png")) - before), 1)
            self.assertIn("error", self.cli("edit", "update", "--approve-evidence", "forged", code=2))

    def test_draft_trace_and_receipt_reconciliation(self):
        prepare(self.raw, "outage")
        with Offline("outage", latency=0).providers():
            text = self.cli("run", "d", self.raw, "--model", MODEL, "--language", "en",
                            "--online-search", code=3, machine=False)
            self.assertIn("降级草稿", text)
            self.assertIn("待补图表", text)
            self.assertIn("交付报告", text)
            self.assertEqual(self.cli("dashboard")["degradation_rate"], 1)
            self.assertIn("降级率", self.cli("dashboard", machine=False))
            for i in range(2):
                def unknown():
                    raise TimeoutError()
                with execution_scope(self.root, "d", "cli-user", "default", "plot"):
                    with self.assertRaises(GatewayError):
                        call("image", "fixture", "test", unknown, write_key=f"write{i}")
                pending = self.cli("trace", "d")["pending_writes"]
                self.assertEqual(len(pending), 1)
                self.assertIn("未确认", self.cli("resume", "d", code=2)["error"])
                if i == 0:
                    self.cli("resolve", "d", pending[0]["receipt"], "--not-executed")
                else:
                    prepare(self.base / "fixture", "supplied")
                    self.cli("resolve", "d", pending[0]["receipt"], "--image",
                             self.base / "fixture" / "figures" / "accuracy.png")
                    with execution_scope(self.root, "d", "cli-user", "default", "plot"):
                        restored = call("image", "fixture", "test", lambda: self.fail("duplicate write"),
                                        write_key="write1")
                    self.assertTrue(restored.startswith("iVBOR"))
                self.assertEqual(self.cli("trace", "d")["pending_writes"], [])

    def test_unreadable_inputs_return_machine_errors(self):
        pdf = self.base / "bad.pdf"
        pdf.write_bytes(b"broken")
        self.assertIn("PDF", self.cli("index", pdf, code=2)["error"])
        self.assertIn("找不到", self.cli("status", "unknown", code=2)["error"])
        self.assertIn("error", self.cli("dashboard", "--window", "-1", code=2))
        self.assertIn("error", self.cli("run", "x", self.raw, "--max-cost", "nan", code=2))

    def test_index_and_memory_controls(self):
        prepare(self.raw, "supplied")
        with Offline("supplied", latency=0).providers():
            doc = self.cli("index", self.raw / "papers" / "Lin2024SparseRouting.pdf", "--doc-id", "Lin",
                           "--year", "2024", "--author", "A. Lin", "--title", "Routing")
            self.assertEqual(doc["pages"], 2)
            self.assertEqual(self.cli("library")["papers"][0]["doc_id"], "Lin")
            hits = self.cli("library", "--query", "sparse routing")["hits"]
            self.assertTrue(any(hit["page"] == 2 for hit in hits))
            self.assertEqual(self.cli("library", "--user", "other")["papers"], [])
            entry = self.cli("memory", "add", "Alpha 1", "--key", "rule", "--source", "notes.md",
                             "--source-version", "v1")
            self.assertEqual(entry["version"], 1)
            self.assertEqual(self.cli("memory", "search", "Alpha")["memories"][0]["key"], "rule")
            self.assertEqual(self.cli("memory", "list", "--project", "other")["memories"], [])
            self.cli("memory", "correct", "rule", "Alpha 2", "--source", "notes.md", "--version", "1")
            self.cli("memory", "delete", "rule", "--version", "1", code=2)
            self.assertEqual(self.cli("memory", "invalidate", "notes.md", "v2")["invalidated"], 1)
            self.assertFalse(self.cli("memory", "list")["memories"])
            self.assertFalse(self.cli("memory", "list", "--all")["memories"][0]["active"])
            self.assertEqual(self.cli("memory", "delete", "rule", "--version", "3")["deleted"], "rule")


if __name__ == "__main__":
    unittest.main()
