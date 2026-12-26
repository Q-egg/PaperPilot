"""Skill files are trusted project resources. User documents never provide instructions."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks.offline import MODEL, Offline, prepare
from research_core.agents.agent_registry import AgentRegistry
from research_core.agents.base_agent import ask_model
from research_core.config.settings import Settings
from research_core.memory import ContextOverflow, MemoryStore
from research_core.services import Project
from research_core.skills import SkillManager, SkillRegistry, load_skill


class SkillTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder = self.root / "skills"
        self.folder.mkdir()

    def create(
        self,
        name="science",
        agents="writing_agent",
        tools="",
        text="Preserve exact units.",
        version="1.0",
    ):
        path = self.folder / name / "SKILL.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(
            f"""---
name: {name}
version: "{version}"
description: Paper writing
agents: [{agents}]
required_tools: [{tools}]
---
{text}
""",
            encoding="utf-8",
        )
        return path

    def manager(self):
        return SkillManager(SkillRegistry.discover(self.folder))

    def test_empty_registry_preserves_model_inputs(self):
        self.assertEqual(self.manager().instructions("write"), "")
        self.assertEqual(self.manager().workflow_versions(), {})

    def test_scoped_selection_order_and_no_escalation(self):
        self.create("zebra", agents="outline_agent, writing_agent")
        self.create("analysis", agents="outline_agent, writing_agent", tools="analyze_experiment")
        self.create("internet", agents="outline_agent", tools="search_papers")
        manager = self.manager()
        outline = manager.instructions("outline")
        self.assertLess(outline.index("analysis"), outline.index("zebra"))
        self.assertNotIn("internet", outline)
        self.assertNotIn("analysis", manager.instructions("outline", assigned=frozenset()))
        self.assertNotIn("analysis", manager.instructions("write"))
        self.assertIn("zebra", manager.instructions("write"))
        self.assertEqual(manager.instructions("revise"), "")
        self.assertEqual(set(manager.workflow_versions()), {"outline", "write"})

    def test_malformed_or_misplaced_skill_is_rejected(self):
        path = self.create()
        original = path.read_text()
        for content in (
            "no front matter",
            original.replace("science", "other"),
            original.replace("writing_agent", "123"),
            original.replace("Paper writing", "["),
            original.replace("required_tools", "run_script"),
            original + "x" * 65536,
        ):
            with self.subTest(invalid=content[:24]):
                path.write_text(content)
                with self.assertRaises(ValueError):
                    load_skill(path)

    def test_duplicate_and_symbolic_link_rejected(self):
        path = self.create()
        skill = load_skill(path)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            SkillRegistry([skill, skill])
        other = path.rename(self.root / "upload.md")
        path.symlink_to(other)
        with self.assertRaises(ValueError):
            self.manager()

    def test_content_and_version_digests_are_frozen_per_manager(self):
        self.create()
        original = self.manager()
        versions = original.workflow_versions()
        self.create(text="Change guidance.")
        edited = self.manager()
        self.assertNotEqual(versions, edited.workflow_versions())
        self.assertEqual(versions, original.workflow_versions())
        self.create(text="Change guidance.", version="2.0")
        self.assertNotEqual(edited.workflow_versions(), self.manager().workflow_versions())

    def test_injection_preserves_request_budget(self):
        self.create(agents="outline_agent", text="Map contributions to experiments.")
        memory = MemoryStore(self.root, "author", "paper")
        ctx = SimpleNamespace(
            stores=SimpleNamespace(memory=memory),
            inputs={
                "language": "en",
                "goal": "write",
                "experimental_log": "accuracy 97%",
                "model": MODEL,
                "prompt_limits": {"outline": 500},
            },
        )
        with patch(
            "research_core.agents.base_agent.call_llm_with_text_prompt",
            return_value={"parsed_response": {"title": "Example"}},
        ) as predict:
            result = ask_model(ctx, "outline", {}, skills=self.manager())
            self.assertEqual(result["title"], "Example")
            self.assertIn(
                "Map contributions", predict.call_args.kwargs["generation_configs"]["system_instruction"]
            )
            self.assertIn("accuracy 97%", predict.call_args.args[0])
            ctx.inputs["prompt_limits"]["outline"] = 8
            with self.assertRaises(ContextOverflow):
                ask_model(ctx, "outline", {}, skills=self.manager())
            self.assertEqual(predict.call_count, 1)

    async def test_changed_skills_refresh_only_affected_generation(self):
        prepare(self.root / "fixture", "supplied")

        def project():
            return Project(
                self.root / "state",
                settings=Settings(model=MODEL),
                agents=AgentRegistry(skills=self.manager()),
            )

        self.create(text="Include unit and scale.")
        first = project()
        inputs = first.from_folder(self.root / "fixture", language="en")
        with Offline("supplied", latency=0).providers() as provider:
            complete = await first.run("skills", inputs)
            self.assertEqual(complete["status"], "completed", complete["reason"])
            self.assertNotIn("Include unit", str(complete["inputs"]))
            old_count = len(provider.counts)
            self.create(text="Report the units as recorded.")
            second = await project().run("skills")
            self.assertEqual(second["status"], "completed", second["reason"])
            calls = [name for name, _, _ in provider.counts[old_count:]]
            self.assertEqual(calls.count("write"), 6)
            self.assertNotIn("outline", calls)
            self.assertEqual(second["nodes"]["search"]["attempts"], 1)
            self.assertGreater(second["plan_version"], complete["plan_version"])

    async def test_optional_tool_change_does_not_reuse_an_incompatible_prompt(self):
        self.create(agents="outline_agent", tools="analyze_experiment", text="Check units first.")
        project = Project(
            self.root / "policy",
            settings=Settings(model=MODEL, approvals=("outline",)),
            agents=AgentRegistry(skills=self.manager()),
        )
        seen = []

        class Capture(Offline):
            def chat(self, messages, **kwargs):
                seen.append("Check units first." in messages[0]["content"])
                return super().chat(messages, **kwargs)

        inputs = project.inputs("routing", "experiment", language="en")
        with Capture("supplied", latency=0).providers():
            allowed = await project.run("allowed", inputs)
            project.workflow.supervisor.available = lambda tool: tool != "analyze_experiment"
            denied = await project.run("denied", inputs)
            again = await project.run("again", inputs)
        self.assertEqual(seen, [True, False])
        self.assertNotEqual(
            allowed["nodes"]["outline"]["input_version"], denied["nodes"]["outline"]["input_version"]
        )
        self.assertEqual(again["nodes"]["outline"]["status"], "cached")
