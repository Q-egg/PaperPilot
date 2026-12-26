"""Cache isolation and input-budget boundaries for skill-enabled generation."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks.offline import MODEL, PLAN, Offline, prepare
from research_core.agents.agent_registry import AgentRegistry
from research_core.agents.base_agent import ask_model
from research_core.config.settings import Settings
from research_core.manuscript import FIELDS
from research_core.memory import MemoryStore
from research_core.runtime.reliability import current_scope
from research_core.services import Project
from research_core.skills import Conditions, Skill, SkillManager, SkillRegistry
from research_core.workflow import Workflow
from tests.integration.test_providers import png


def policy(name, body, agent="outline_agent", **kwargs):
    return Skill(name, "1.0", name, (agent,), (), body, **kwargs)


def manager(*items):
    return SkillManager(SkillRegistry(items))


class SkillResumption(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    def test_exact_prompt_budget_can_still_keep_mandatory_skill(self):
        base = policy("essential", "Use actual sources.")
        optional = policy("long", "A" * 600, optional=True)
        skills = manager(base, optional)
        size = len(skills.instructions("outline").encode())
        store = MemoryStore(self.root, "u", "p")
        for limit in (size - 1, size, size + 1):
            ctx = SimpleNamespace(
                inputs=dict(
                    language="en",
                    template="cvpr2025",
                    model=MODEL,
                    goal="goal",
                    experimental_log="log",
                    prompt_limits={"outline": limit},
                ),
                stores=SimpleNamespace(memory=store),
                tools=set(),
                skill_usage=[],
            )
            with (
                self.subTest(limit=limit),
                patch(
                    "research_core.agents.base_agent.call_llm_with_text_prompt",
                    return_value={"parsed_response": {"title": "title"}},
                ) as send,
            ):
                ask_model(ctx, "outline", {}, skills=skills)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(ctx.skill_usage[0]["skipped_budget"], ["long"])
                self.assertEqual(ctx.skill_usage[0]["applied"][0]["name"], "essential")

    async def test_direct_workflow_uses_installed_skills_with_no_input_hint(self):
        outputs = []
        for version in ("red", "blue", "blue"):
            skills = manager(policy("guide", version))

            def outline(ctx):
                text, _ = ctx.skill_plan["outline"].render()
                outputs.append(text)
                return {"sections": {"method": text.splitlines()[-1]}}

            wf = Workflow(
                self.root, {"outline": outline}, Settings(approvals=("outline",)), skills=skills
            )
            data = {"goal": "study", "experimental_log": "log"}
            if version == "blue":
                data["skill_versions"] = {"outline": "forged"}
            state = await wf.run(str(len(outputs)) + version, data)
            self.assertEqual(state["waiting"], "outline")
            self.assertEqual(state["results"]["outline"]["sections"]["method"], version)
            self.assertNotIn("forged", str(state["inputs"]))
        self.assertEqual(len(outputs), 2)
        self.assertEqual(state["nodes"]["outline"]["status"], "cached")

    async def test_registry_handlers_carry_their_own_version_snapshot(self):
        with Offline("supplied", latency=0).providers() as calls:
            for i, text in enumerate(("alpha", "beta")):
                agents = AgentRegistry(skills=manager(policy("plan", text)))
                wf = Workflow(self.root, agents.handlers(), Settings(approvals=("outline",)))
                state = await wf.run(
                    f"run{i}",
                    {
                        "goal": "study",
                        "experimental_log": "log",
                        "model": MODEL,
                        "template": "cvpr2025",
                        "language": "en",
                    },
                )
                self.assertEqual(state["waiting"], "outline")
            self.assertEqual([name for name, _, _ in calls.counts], ["outline", "outline"])

    def inputs(self, p, plans):
        prepare(self.root / "fixture", "automatic")
        inputs = p.from_folder(self.root / "fixture", language="en")
        inputs["outline"] = {
            "title": "Routing",
            "sections": {s: s for s in FIELDS},
            "queries": ["routing"],
            "plotting_plan": plans,
        }
        return inputs

    async def test_diagram_budget_pause_reaches_workflow(self):
        project = Project(self.root, settings=Settings(model=MODEL))
        inputs = self.inputs(project, [{"plot_type": "diagram", "figure_id": "router"}])
        inputs["prompt_limits"] = {"plot": 3}
        with (
            Offline("automatic", latency=0).providers(),
            patch("research_core.figures.diagram_generator.generate_image_with_qwen") as draw,
        ):
            state = await project.run("limited", inputs)
        draw.assert_not_called()
        self.assertEqual(state["status"], "paused")
        self.assertIn("预算", state["reason"])
        self.assertIn("plot", state["reason"])

    async def test_mixed_figure_reuse_does_not_redraw_unrelated_paid_image(self):
        chart = policy(
            "numeric", "Bind rows.", "plotting_agent", conditions=Conditions(plot_types=("plot",))
        )
        diagram = policy(
            "schematic", "Name arrows.", "plotting_agent", conditions=Conditions(plot_types=("diagram",))
        )

        def project(chart_policy, diagram_policy):
            return Project(
                self.root,
                settings=Settings(model=MODEL, approvals=("evidence",)),
                agents=AgentRegistry(skills=manager(chart_policy, diagram_policy)),
            )

        versions = []

        def render(plan, inputs, **kwargs):
            versions.append(current_scope().version)
            return {"caption": "Routing", "description": "Routing", "base64_img": png()}

        p = project(chart, diagram)
        inputs = self.inputs(p, [PLAN, {"plot_type": "diagram", "figure_id": "router"}])
        with (
            patch("research_core.figures.diagram_generator.generate_diagram", side_effect=render),
            Offline("automatic", latency=0).providers() as calls,
        ):
            first = await p.run("mixed", inputs)
            self.assertEqual(first["waiting"], "evidence")
            p.decide("mixed", "approve")
            changed = replace(chart, instructions="Check numeric chart labels.")
            next_p = project(changed, diagram)
            # Use a second task lock epoch with the same subject and modified guidance.
            second = await next_p.run("mixed")
            self.assertIn(second["status"], {"waiting", "completed"}, second["reason"])
            self.assertEqual(len(versions), 1)
            self.assertEqual([op for op, _, _ in calls.counts].count("plot"), 2)
            self.assertEqual(
                first["results"]["plot"]["figures"][1]["sha256"],
                second["results"]["plot"]["figures"][1]["sha256"],
            )
            # Corrupt a previously verified image; it must not be reused. A paid
            # write would still land on the same receipt for this diagram.
            Path(second["results"]["plot"]["figures"][1]["path"]).write_bytes(b"bad")
            if second["status"] == "waiting":
                next_p.decide("mixed", "approve")
            third = await next_p.run("mixed")
            self.assertEqual(len(versions), 2)
            self.assertEqual(versions[0], versions[1])
            if third["status"] == "waiting":
                next_p.decide("mixed", "approve")
            final = await project(changed, replace(diagram, instructions="Use labelled arrows.")).run(
                "mixed"
            )
            self.assertEqual(len(versions), 3, final["reason"])
            self.assertNotEqual(versions[1], versions[2])
            self.assertEqual([op for op, _, _ in calls.counts].count("plot"), 2)
            self.assertNotIn("Bind rows.", json.dumps(final["inputs"]))
