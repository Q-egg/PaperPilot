"""Real manuscript delivery for both languages, with only hosted predictions faked."""

import base64
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import pymupdf

from benchmarks.offline import MODEL, Offline, prepare
from research_core.config.settings import Settings
from research_core.manuscript import template
from research_core.prompts import diagram_prompt
from research_core.prompts.system_prompt import INSTRUCTIONS
from research_core.services import Project
from research_core.services.project_service import delivery
from tests.integration.test_providers import chat_response, png


class DiagramDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_chinese_cvpr(self):
        await self.compile_manuscript("zh", "cvpr2025")

    async def test_english_iclr(self):
        await self.compile_manuscript("en", "iclr2025")

    async def compile_manuscript(self, language, venue):
        root = Path(self.enterContext(TemporaryDirectory()))
        prepare(root / "data", "automatic")
        project = Project(root / "state", settings=Settings(model=MODEL))
        caption = "路由示意图" if language == "zh" else "Routing overview"
        original = (template(venue) / "template.tex").read_bytes()
        sample = png()
        calls = []
        diagram_prompts = []

        class Predict(Offline):
            def chat(self, messages, **kwargs):
                system = messages[0]["content"]
                if system.startswith(diagram_prompt.PLANNER):
                    calls.append("plan")
                    diagram_prompts.append(system)
                    return chat_response("A diagram with input, router and experts.")
                if system.startswith(diagram_prompt.STYLIST):
                    calls.append("style")
                    return chat_response("Place input, router and experts in a row.")
                if system.startswith(diagram_prompt.CRITIC):
                    calls.append("critique")
                    return chat_response(
                        {
                            "critic_suggestions": "Add arrows.",
                            "revised_description": "Draw the router with arrows.",
                        }
                    )
                if isinstance(messages[-1]["content"], list):
                    calls.append("caption")
                    return chat_response("Caption: " + caption)
                response = super().chat(messages, **kwargs)
                message = response.choices[0].message
                if system.startswith(INSTRUCTIONS["outline"]):
                    plan = json.loads(message.content)
                    plan["plotting_plan"].append(
                        {
                            "plot_type": "diagram",
                            "figure_id": "router",
                            "data_source": "both",
                            "title": "Routing",
                        }
                    )
                    message.content = json.dumps(plan)
                if language == "zh" and "[private.section] method" in messages[-1]["content"]:
                    message.content = json.dumps({"text": "路由器选择需要激活的专家。"})
                return response

        inputs = project.from_folder(
            root / "data", language=language, template_name=venue, critic_rounds=1
        )
        with (
            Predict("automatic", latency=0).providers(),
            patch.dict(os.environ, PAPER_DIAGRAM_RESOURCES=str(root / "empty")),
            patch(
                "research_core.figures.diagram_generator.generate_image_with_qwen", return_value=sample
            ) as draw,
        ):
            state = await project.run("figures", inputs)
        self.assertEqual(state["status"], "completed", state["reason"])
        self.assertEqual(calls, ["plan", "style", "critique", "caption"])
        self.assertIn("[Skill scientific_diagram ", diagram_prompts[0])
        self.assertNotIn("metric_alignment", diagram_prompts[0])
        self.assertEqual([s["operation"] for s in state["nodes"]["plot"]["skills"]], ["plot", "diagram"])
        self.assertEqual(draw.call_count, 2)
        self.assertEqual(draw.call_args.args[-1], sample)
        self.assertIn("arrows", draw.call_args.args[0])
        figures = state["results"]["plot"]["figures"]
        self.assertEqual([f["figure_id"] for f in figures], ["accuracy", "router"])
        self.assertEqual(figures[1]["caption"], caption)
        self.assertEqual(Path(figures[1]["path"]).read_bytes(), base64.b64decode(sample))
        self.assertEqual((template(venue) / "template.tex").read_bytes(), original)
        files = delivery(state)["files"]
        with ZipFile(files["archive"]) as archive:
            self.assertIn("figures/fig1.png", archive.namelist())
            self.assertEqual("paper_zh.tex" in archive.namelist(), language == "zh")
            self.assertIn("Lin2024SparseRouting", archive.read("references.bib").decode())
        with pymupdf.open(files["pdf"]) as doc:
            content = "".join("".join(page.get_text().split()) for page in doc)
            self.assertIn(caption.replace(" ", ""), content)
        log = Path(files["log"]).read_text(errors="replace")
        self.assertNotIn("Missing character:", log)
        self.assertIn("XeTeX" if language == "zh" else "pdfTeX", log)


class CritiqueTests(unittest.TestCase):
    def test_malformed_optional_critique_keeps_first_render(self):
        from research_core.figures.diagram_generator import generate_diagram

        sample = png()
        inputs = {
            "goal": "Study routing",
            "experimental_log": "Test",
            "language": "en",
            "image_model": "fixture",
            "model": MODEL,
            "critic_rounds": 1,
        }
        for invalid in (
            {"critic_suggestions": ["more edges"]},
            {"critic_suggestions": "Align", "revised_description": None},
        ):
            with (
                self.subTest(critique=invalid),
                TemporaryDirectory() as empty,
                patch.dict(os.environ, PAPER_DIAGRAM_RESOURCES=empty),
                patch(
                    "research_core.figures.diagram_generator.generate_image_with_qwen", return_value=sample
                ) as draw,
                patch(
                    "research_core.figures.diagram_generator.call_llm_with_contents",
                    side_effect=[{"parsed_response": "Draft"}, {"parsed_response": "Caption: Routing"}],
                ),
                patch(
                    "research_core.figures.diagram_generator.call_llm_with_text_prompt",
                    return_value={"parsed_response": "First layout"},
                ),
                patch(
                    "research_core.figures.figure_refiner.call_llm_with_contents",
                    return_value={"parsed_response": json.dumps(invalid)},
                ),
            ):
                result = generate_diagram({"figure_id": "test"}, inputs)
            self.assertEqual(result["base64_img"], sample)
            self.assertEqual(result["caption"], "Routing")
            self.assertEqual(result["description"], "First layout")
            draw.assert_called_once()

    def test_only_requested_diagram_material_is_used(self):
        from research_core.figures.diagram_generator import _materials

        inputs = {"goal": "idea-only", "experimental_log": "results-only"}
        for source, wanted, excluded in (
            ("IDEA.md", "idea-only", "results-only"),
            ("Experiment", "results-only", "idea-only"),
        ):
            data = _materials({"data_source": source}, inputs)
            self.assertIn(wanted, data)
            self.assertNotIn(excluded, data)

    def test_skill_budget_is_checked_before_diagram_generation(self):
        from research_core.figures.diagram_generator import generate_diagram
        from research_core.memory import ContextOverflow

        inputs = {"goal": "Routing", "experimental_log": "test", "prompt_limits": {"plot": 5}}
        with self.assertRaises(ContextOverflow):
            generate_diagram({}, inputs, instructions="extra guidance", count=len)
