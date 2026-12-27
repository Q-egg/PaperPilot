"""Acceptance against the public project API, with real local components and no hosted services."""
import asyncio
import json
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pymupdf

from benchmarks.offline import DATA, MODEL, Offline, prepare
from benchmarks.run import compare, execute
from research_core.common.hash_utils import checksum
from research_core.config.settings import Settings
from research_core.manuscript import validate_fragment
from research_core.services.project_service import Project, delivery

BASE = Path(__file__).resolve().parents[2]


class Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "state"
        self.app = Project(self.state, settings=Settings(model=MODEL, per_user=4))

    def inputs(self, case="supplied", **options):
        folder = self.root / case
        prepare(folder, case)
        return self.app.from_folder(folder, language="en", online_search=True, **options)

    async def test_one_citation_audit_per_review(self):
        from research_core.rag.evidence_library import EvidenceLibrary

        audits = []
        audit = EvidenceLibrary.audit

        def count(library, sections, *args, **kwargs):
            audits.append(tuple(sections))
            return audit(library, sections, *args, **kwargs)

        with Offline("supplied").providers() as calls, patch.object(EvidenceLibrary, "audit", count):
            state = await self.app.run("one-audit", self.inputs())
        self.assertEqual(state["status"], "completed", state["reason"])
        reviews = sum(op == "review" for op, _, _ in calls.counts)
        self.assertGreater(reviews, 0)
        self.assertEqual(len(audits), reviews)

    async def test_resume_rechecks_previous_chart_without_repeating_generation(self):
        class SwappedChart(Offline):
            def chat(self, messages, **kwargs):
                response = super().chat(messages, **kwargs)
                if messages[0]["content"].startswith("Extract one chart"):
                    response.choices[0].message.content = json.dumps({
                        "caption": "Null set performance",
                        "chart": {"kind": "bar", "labels": ["EEMC", "TSAM (Ours)"],
                                  "series": [{"name": "Null S(↓)", "values": [.017, .007]}]},
                    })
                return response

        inputs = self.inputs("automatic")
        example = BASE / "frontend/examples/cvpr_example.json"
        inputs["experimental_log"] += "\n\n" + json.loads(example.read_bytes())["log"]
        with SwappedChart("automatic", latency=0).providers() as sim:
            with patch("research_core.workflow.versioning.CHART_CHECK_VERSION", 1):
                first = await self.app.run("recheck", inputs)
            self.assertEqual(first["status"], "paused", first["reason"])
            prior = len(sim.counts)
            state = await Project(self.state).run("recheck")
            self.assertEqual([op for op, _, _ in sim.counts[prior:]], ["review"])
            self.assertEqual(state["nodes"]["plot"]["attempts"], 1)
            self.assertEqual(state["nodes"]["review"]["attempts"], 2)
            self.assertEqual(state["status"], "paused", state["reason"])
            self.assertIn("图表", state["reason"])
            report = self.app.export(state)
            self.assertNotIn("pdf", report["files"])
            self.assertTrue(Path(report["files"]["draft"]).is_file())
            self.assertEqual([i["evidence"]["label"] for i in report["issues"]], ["EEMC", "TSAM (Ours)"])
            text = Path(report["report"]).read_text()
            self.assertIn("EEMC · Null S(↓) 图中为 0.017，日志为 0.007", text)
            self.assertIn("TSAM (Ours) · Null S(↓) 图中为 0.007，日志为 0.017", text)
            await self.app.run("recheck")
            self.assertEqual(len(sim.counts), prior + 1)

    async def test_actual_kill_restarts_only_missing_plot(self):
        inputs = self.inputs("automatic")
        launch = """
import json, sys, asyncio, time
from pathlib import Path
from benchmarks.offline import MODEL, Offline
from research_core.config.settings import Settings
from research_core.services.project_service import Project
class SlowChart(Offline):
    def chat(self, messages, **kw):
        if messages[0]['content'].startswith('Extract one chart'):
            (Path(sys.argv[1]) / 'plot-started').touch()
            time.sleep(60)
        return super().chat(messages, **kw)
with SlowChart('automatic').providers():
    p = Project(Path(sys.argv[1])/'state', settings=Settings(model=MODEL))
    asyncio.run(p.run('kill', json.loads(sys.argv[2])))
"""
        child = subprocess.Popen([sys.executable, "-c", launch, str(self.root), json.dumps(inputs)], cwd=BASE)
        try:
            end = time.monotonic() + 25
            while time.monotonic() < end:
                if (self.root / "plot-started").exists():
                    state = self.app.status("kill")
                    if state["nodes"]["search"]["status"] == "completed":
                        break
                self.assertIsNone(child.poll())
                await asyncio.sleep(.025)
            else:
                self.fail("parallel search did not reach the expected checkpoint")
            prior = state["results"]["search"]["catalog"]
            self.assertEqual(state["nodes"]["plot"]["status"], "running")
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(5)
        with Offline("automatic").providers() as sim, patch("research_core.literature.paper_search_service.FreePaperSearch.search", side_effect=AssertionError):
            again = await Project(self.state).run("kill")
        self.assertEqual(again["status"], "completed", again["reason"])
        self.assertNotIn("outline", [r[0] for r in sim.counts])
        self.assertEqual(prior, again["results"]["search"]["catalog"])
        self.assertEqual(again["nodes"]["search"]["attempts"], 1)
        self.assertEqual(again["nodes"]["plot"]["attempts"], 2)
        self.assertEqual(len(list(self.state.rglob("papers.sqlite"))), 1)
        self.assertEqual(len(list(self.state.rglob("main.pdf"))), 1)
        self.assertEqual(len(list(self.state.rglob("figures/fig0.png"))), 1)
        self.assertEqual(Path(again["results"]["compile"]["bib"]).read_text().count("Lin2024SparseRouting,"), 1)
        self.assertFalse(any(e["status"] == "pending" for e in self.app.trace("kill")["events"]))

    async def test_both_errors_recheck_six_sections_and_preserve_other_four(self):
        class TwoErrors(Offline):
            def chat(self, messages, **kwargs):
                response = super().chat(messages, **kwargs)
                if "[private.section] experiments" in str(messages[-1]["content"]):
                    result = response.choices[0].message
                    result.content = result.content.replace("91", "97")
                return response

        with TwoErrors("wrong_reference").providers():
            state = await self.app.run("both", self.inputs("wrong_reference"))
        self.assertEqual(state["status"], "completed", state["reason"])
        self.assertEqual(state["budget"]["rounds"], 2)
        self.assertEqual({key for key in state["nodes"] if key.startswith("revise:")},
                         {"revise:2:experiments", "revise:2:related"})
        for name, gold in DATA["sections"].items():
            result = state["results"]["write"][name]
            self.assertEqual(result["text"], gold)
            if name not in ("related", "experiments"):
                before = json.loads(Path(state["nodes"]["write:" + name]["artifact"]).read_bytes())
                self.assertEqual(before, result)
            else:
                self.assertNotEqual(result["previous"], gold)
        report = self.app.export(state)
        self.assertEqual(report["audit"][0]["evidence"]["page"], 2)
        self.assertIn("第 2 页", Path(report["report"]).read_text())
        self.assertFalse(report["issues"])
        self.assertFalse(report["unverified"])
        self.assertEqual(len(state["results"]["search"]["citations"]), 2)
        with pymupdf.open(report["files"]["pdf"]) as pdf:
            self.assertIn("91%", "".join(p.get_text() for p in pdf))
        with zipfile.ZipFile(report["files"]["archive"]) as archive:
            self.assertTrue({"main.tex", "references.bib", "figures/fig0.png"}.issubset(archive.namelist()))
            self.assertNotIn("template.tex", archive.namelist())
            self.assertNotIn("paper_zh.tex", archive.namelist())

    async def test_draft_when_services_fail_then_scoped_recovery(self):
        with Offline("outage").providers() as sim:
            state = await self.app.run("down", self.inputs("outage"))
            self.assertEqual(state["status"], "draft", state["reason"])
            report = self.app.export(state)
            self.assertNotIn("pdf", report["files"])
            self.assertEqual(len(report["gaps"]), 2)
            self.assertIn("待补图表", Path(report["files"]["draft"]).read_text())
            self.assertTrue(report["degradations"])
            self.assertIn("placeholder", Path(report["report"]).read_text())
            sim.offline = False
            prepare(self.root / "supplied", "supplied")
            for document in (self.root / "supplied/papers").glob("*.pdf"):
                self.app.library.index_pdf(document, **json.loads(document.with_suffix(".json").read_text()))
            state = await Project(self.state).run("down")
            self.assertEqual(state["status"], "completed", state["reason"])
            self.assertEqual(state["nodes"]["outline"]["attempts"], 1)
            for name in ("method", "abstract", "conclusion"):
                self.assertEqual(state["nodes"]["write:" + name]["attempts"], 1)
            self.assertEqual(state["nodes"]["plot"]["attempts"], 2)
            self.assertFalse(state["gaps"])

    async def test_compile_only_retry_and_log(self):
        with Offline("supplied").providers() as sim:
            with patch("research_core.manuscript.latex_compiler._run", side_effect=OSError("compiler unavailable")):
                draft = await self.app.run("compiler", self.inputs())
            self.assertEqual(draft["status"], "draft")
            files = delivery(draft)["files"]
            self.assertIn("compiler unavailable", Path(files["log"]).read_text())
            self.assertNotIn("pdf", files)
            self.assertTrue(all(Path(files[k]).stat().st_size for k in ("tex", "bib", "archive")))
            calls = list(sim.counts)
            again = await self.app.run("compiler")
            self.assertEqual(again["status"], "completed")
            self.assertEqual(calls, sim.counts)
            self.assertEqual(again["nodes"]["compile"]["attempts"], 2)
            self.assertEqual(again["nodes"]["review"]["attempts"], 1)
            self.assertEqual(Path(files["tex"]).read_bytes(), Path(delivery(again)["files"]["tex"]).read_bytes())

    async def test_all_gates_restart_then_manual_and_single_section_change(self):
        settings = Settings(model=MODEL, approvals=("plan", "outline", "evidence", "final"),
                            estimates={"write": .02, "compile": 0, "review": .03})
        self.app = Project(self.state, settings=settings)
        with Offline("supplied").providers() as sim:
            state = await self.app.run("gates", self.inputs())
            for gate in settings.approvals:
                self.assertEqual(state["waiting"], gate)
                app = Project(self.state)
                self.assertEqual((await app.run("gates"))["waiting"], gate)
                app.decide("gates", "approve", note="checked")
                state = await app.run("gates")
            self.assertEqual(state["status"], "completed", state["reason"])
            changes = {"manual": {"conclusion": "My own assessment."}, "sections": {"method": "new scope"}}
            impact = app.preview("gates", changes)
            self.assertEqual(set(impact["nodes"]), {"write:conclusion", "write:method", "review", "compile"})
            self.assertAlmostEqual(impact["estimated_cost"], .05)
            app.decide("gates", "edit", changes, expected_version=impact["plan_version"])
            calls = len(sim.counts)
            state = await Project(self.state).run("gates")
            for _ in range(4):
                if state["status"] != "waiting":
                    break
                app.decide("gates", "approve")
                state = await app.run("gates")
            self.assertEqual(state["status"], "completed", state["reason"])
            self.assertEqual([row[0] for row in sim.counts[calls:]], ["write", "review"])
            self.assertIn("My own assessment.", Path(delivery(state)["files"]["tex"]).read_text())
            self.assertTrue(any(a.get("diff") for a in state["approvals"]))

    async def test_conflicting_citation_cannot_be_released_without_review(self):
        with Offline("unsupported").providers():
            state = await self.app.run("halt", self.inputs("unsupported"))
            report = delivery(state)
            self.assertEqual(report["status"], "paused")
            self.assertNotIn("pdf", report["files"])
            self.assertTrue(Path(report["files"]["draft"]).exists())
            issue = report["unverified"][0]
            self.assertTrue(issue["exists"])
            self.assertFalse(issue["supported"])
            with self.assertRaises(ValueError):
                self.app.decide("halt", "edit", {"evidence_approvals": ["forged"]})
            self.app.decide("halt", "edit", {"manual": {"related": DATA["sections"]["related"]}})
            final = await self.app.run("halt")
            self.assertEqual(final["status"], "completed")
            self.assertFalse(delivery(final)["unverified"])

    async def test_real_chinese_iclr_render_and_scoped_caching(self):
        class Chinese(Offline):
            def chat(self, messages, **kwargs):
                response = super().chat(messages, **kwargs)
                if "[private.section] method" in str(messages[-1]["content"]):
                    response.choices[0].message.content = json.dumps({"text": "路由器选择需要激活的专家。"})
                return response
        with Chinese("supplied").providers():
            inputs = self.inputs(template_name="iclr2025")
            inputs["language"] = "zh"
            first = await self.app.run("zh", inputs)
            self.assertEqual(first["status"], "completed", first["reason"])
            with pymupdf.open(delivery(first)["files"]["pdf"]) as pdf:
                self.assertIn("路由器", "".join("".join(p.get_text().split()) for p in pdf))
            with zipfile.ZipFile(delivery(first)["files"]["archive"]) as archive:
                self.assertNotIn("template.tex", archive.namelist())
                self.assertIn("paper_zh.tex", archive.namelist())
                self.assertIn("匿名作者", archive.read("guidelines.md").decode())
                self.assertEqual(archive.read("main.tex").decode().count(r"\input{paper_zh.tex}"), 1)
            warm = await self.app.run("warm", inputs)
            self.assertEqual(warm["budget"]["cache_hits"], 8)
            self.app.memory.remember("保留结果", "user")
            changed = await self.app.run("warm")
            self.assertEqual(changed["nodes"]["outline"]["attempts"], 2)
            self.assertFalse(Project(self.state, "other").tasks())
            self.assertFalse(Project(self.state, "local", "other").tasks())

    async def test_protected_context_and_unsafe_input(self):
        with Offline("supplied").providers() as sim:
            state = await self.app.run("limited", {**self.inputs(), "prompt_limits": {"write": 1}})
            self.assertEqual(state["status"], "paused", state["reason"])
            self.assertIn("1", state["reason"])
            self.app.decide("limited", "edit", {"prompt_limits": {"write": 30000}})
            final = await self.app.run("limited")
            self.assertEqual(final["status"], "completed")
            self.assertEqual(sum(op == "outline" for op, _, _ in sim.counts), 1)
        for command in (r"\input{bad}", r"\begin{filecontents}", r"\write18", r"\catcode", "^^test"):
            with self.assertRaises(ValueError):
                validate_fragment(command)
        with self.assertRaises(ValueError):
            self.app.preview("limited", {"figures": [{"path": str(BASE / ".env")}]})
        with self.assertRaises(ValueError):
            self.app.preview("limited", {"prompt_limits": {"write": -4}})

    async def test_scoped_materials_and_options_are_checked_before_sending(self):
        folder = self.root / "inputs"
        prepare(folder, "supplied")
        (folder / "figures/info.json").unlink()
        inputs = self.app.from_folder(folder)
        self.assertEqual(len(inputs["figures"]), 1)
        with Offline("supplied").providers() as sim:
            state = await self.app.run("init", {**inputs, "experimental_log": ""})
            self.assertEqual(state["status"], "paused")
            for change in ({"online_search": "false"}, {"image_model": "  "}, {"critic_rounds": -2},
                           {"cutoff": "2025-14"}, {"constraints": "invalid"}, {"figures": None},
                           {"manual": {"method": r"\input{outside}"}}, {"goal": []}):
                with self.assertRaises(ValueError):
                    self.app.preview("init", change)
            self.assertEqual(sim.counts, [])

    async def test_partial_plot_retry_leaves_healthy_image_untouched(self):
        class TwoCharts(Offline):
            def chat(self, messages, **kwargs):
                response = super().chat(messages, **kwargs)
                if messages[0]["content"].startswith("Design a scientific paper"):
                    item = response.choices[0].message
                    raw = json.loads(item.content)
                    raw["plotting_plan"].append({**raw["plotting_plan"][0], "figure_id": "comparison"})
                    item.content = json.dumps(raw)
                return response
        with TwoCharts("automatic").providers() as sim:
            state = await self.app.run("pair", self.inputs("automatic"))
            self.assertEqual(state["status"], "completed", state["reason"])
            figures = state["results"]["plot"]["figures"]
            first = checksum(Path(figures[0]["path"]))
            Path(figures[1]["path"]).write_bytes(b"broken")
            final = await self.app.run("pair")
            self.assertEqual(final["status"], "completed", final["reason"])
            self.assertEqual(len(final["results"]["plot"]["figures"]), 2)
            self.assertEqual(first, checksum(Path(final["results"]["plot"]["figures"][0]["path"])))
            self.assertEqual(sum(op == "plot" for op, _, _ in sim.counts), 3)
            self.assertEqual(final["nodes"]["search"]["attempts"], 1)

    async def test_evidence_changed_while_compiling_blocks_old_publication(self):
        from research_core.manuscript import compile_paper

        def replace_source(ctx):
            output = compile_paper(ctx)
            self.assertIn("pdf", output)
            self.app.library.remove("Lin2024SparseRouting")
            return output

        with Offline("supplied").providers():
            with patch("research_core.workflow.compile_node.compile_paper", side_effect=replace_source):
                draft = await self.app.run("drift", self.inputs())
            self.assertEqual(draft["status"], "draft")
            self.assertNotIn("pdf", delivery(draft)["files"])
            self.assertIn("论文库", draft["gaps"][0])
            unverified = await self.app.run("drift")
            self.assertEqual(unverified["status"], "paused", unverified["reason"])
            self.assertFalse(delivery(unverified)["audit"][0]["supported"])
            self.assertEqual(unverified["nodes"]["outline"]["attempts"], 1)
            self.assertEqual(unverified["nodes"]["search"]["attempts"], 2)

    async def test_local_evidence_survives_unavailable_online_search(self):
        with Offline("supplied").providers() as provider:
            provider.offline = True
            state = await self.app.run("fallback", self.inputs())
        self.assertEqual(state["status"], "completed", state["reason"])
        report = self.app.export(state)
        self.assertIn("本地原文", report["notices"][0])
        self.assertTrue(report["audit"][0]["supported"])
        self.assertTrue(any(row["operation"] == "local_library" for row in report["degradations"]))

    async def test_fixed_scenario_comparison_and_cost_warning(self):
        rows = []
        for mode in ("serial", "parallel"):
            for case in ("missing", "outage"):
                row = await execute(self.root / mode / case, case, mode, .001)
                row["repeat"] = 1
                rows.append(row)
        results, warnings = compare(rows, 0)
        for mode in ("serial", "parallel"):
            self.assertEqual(results[mode]["passed"], 2)
            self.assertEqual(results[mode]["valid"], 0)
            self.assertEqual(results[mode]["drafts"], 1)
            self.assertTrue(any(r[0] == mode and r[-1] == "over_budget" for r in warnings))
        self.assertEqual(set(results), {"serial", "parallel"})
