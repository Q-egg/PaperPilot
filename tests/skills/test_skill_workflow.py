"""Run actual project workflows with local sources, MCP sessions and captured model inputs."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.offline import MODEL, Offline, prepare
from research_core.__main__ import execute, parser
from research_core.agents.agent_registry import AgentRegistry
from research_core.config.settings import Settings
from research_core.prompts.system_prompt import INSTRUCTIONS
from research_core.services import Project
from research_core.skills import SkillManager, SkillRegistry, load_skill
from tests.agents.test_intake import INTENT, REWRITE, reply


class Capture(Offline):
    def __init__(self):
        super().__init__("automatic", latency=0)
        self.messages = []

    def chat(self, messages, **kwargs):
        self.messages.append((messages[0]["content"], messages[-1]["content"]))
        return super().chat(messages, **kwargs)


class SkillWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.folder / "state"
        self.materials = self.folder / "materials"
        self.registry = self.folder / "skills"
        self.registry.mkdir()
        self.settings = Settings(model=MODEL)

    def project(self):
        manager = SkillManager(SkillRegistry.discover(self.registry))
        return Project(self.root, settings=self.settings, agents=AgentRegistry(skills=manager))

    def custom_skill(self, extra=""):
        folder = self.registry / "method_guide"
        folder.mkdir(exist_ok=True)
        path = folder / "SKILL.md"
        path.write_text(
            '---\nname: method_guide\nversion: "1"\ndescription: Guide\nagents: [writing_agent]\n'
            "conditions:\n  sections: [method]\n" + extra + "---\nPrivate authoring checklist.\n"
        )
        return path

    def test_invalid_conditions_and_resource_escape_are_rejected(self):
        valid = self.custom_skill().read_text()
        path = self.custom_skill()
        for substitution in (
            "sections: []",
            "languages: zh",
            "requires_evidence: 1",
            "plot_types: [other]",
            "execute: true",
            "sections: [true]",
        ):
            with self.subTest(substitution=substitution):
                path.write_text(valid.replace("sections: [method]", substitution))
                with self.assertRaises(ValueError):
                    load_skill(path)
        for config in (
            "priority: 101",
            "optional: 1",
            "resources: [examples/../../other.md]",
            "resources: [https://example.invalid]",
            "resources: [references/run.py]",
        ):
            with self.subTest(config=config):
                with self.assertRaises(ValueError):
                    load_skill(self.custom_skill(config + "\n"))
        path = self.custom_skill("resources: [examples/private.md]\n")
        (path.parent / "examples").mkdir()
        (path.parent / "examples/private.md").symlink_to(path)
        with self.assertRaises(ValueError):
            load_skill(path)

    def test_unselected_references_are_not_injected_and_changes_fail_closed(self):
        path = self.custom_skill("resources: [references/check.md]\n")
        reference = path.parent / "references/check.md"
        reference.parent.mkdir()
        reference.write_text("Method reference.")
        manager = self.project().agents.skills
        reference.write_text("Unreviewed replacement.")
        self.assertFalse(manager.instructions("write"))
        from research_core.skills import SkillScene

        with self.assertRaisesRegex(ValueError, "resource changed"):
            manager.instructions("write", scene=SkillScene(section="method"))

    async def test_reference_change_reruns_only_the_correct_chapter(self):
        path = self.custom_skill("resources: [references/check.md]\n")
        asset = path.parent / "references/check.md"
        asset.parent.mkdir()
        asset.write_text("Private example alpha.")
        prepare(self.materials, "supplied")
        first = self.project()
        inputs = first.from_folder(self.materials, language="en")

        class DifferentMethod(Capture):
            def chat(self, messages, **kwargs):
                result = super().chat(messages, **kwargs)
                if "Private example beta" in messages[0]["content"]:
                    result.choices[0].message.content = json.dumps(
                        {"text": "The router selects active experts."}
                    )
                return result

        with DifferentMethod().providers() as provider:
            start = await first.run("custom", inputs)
            self.assertEqual(start["status"], "completed", start["reason"])
            self.assertEqual(sum("Private example alpha" in s for s, _ in provider.messages), 1)
            self.assertNotIn("Private example alpha", str(start))
            asset.write_text("Private example beta.")
            provider.messages.clear()
            edited = await self.project().run("custom")
        self.assertEqual(edited["status"], "completed", edited["reason"])
        self.assertEqual(edited["nodes"]["write:method"]["attempts"], 2)
        self.assertEqual(edited["nodes"]["write:related"]["attempts"], 1)
        self.assertEqual(sum("Private example beta" in s for s, _ in provider.messages), 1)
        self.assertEqual(len(provider.messages), 2)
        self.assertTrue(provider.messages[0][0].startswith(INSTRUCTIONS["write"]))
        self.assertTrue(provider.messages[1][0].startswith(INSTRUCTIONS["review"]))
        self.assertEqual(edited["nodes"]["write:method"]["skills"][0]["resources"], 1)

    async def test_mcp_results_guide_real_prompts_without_extra_model_rounds(self):
        prepare(self.materials, "automatic")
        project = Project(self.root, settings=self.settings)
        inputs = project.from_folder(self.materials, language="en", online_search=True)
        with Capture().providers() as provider:
            state = await project.run("cold", inputs)
            self.assertEqual(state["status"], "completed", state["reason"])
            self.assertEqual(len(provider.messages), 9)
            messages = provider.messages.copy()
            warm = await project.run("warm", inputs)
            self.assertEqual(len(provider.messages), 10)
        chapters = {
            section: next((s, body) for s, body in messages if f"[private.section] {section}\n" in body)
            for section in ["related", "method", "experiments", "conclusion"]
        }
        self.assertIn("[Skill literature_synthesis ", chapters["related"][0])
        self.assertIn("evidence_id", chapters["related"][1])
        self.assertNotIn("literature_synthesis", chapters["method"][0])
        self.assertNotIn("evidence_id", chapters["method"][1])
        self.assertIn("[Skill figure_interpretation ", chapters["experiments"][0])
        self.assertIn("summaries", chapters["experiments"][1])
        self.assertNotIn("summaries", chapters["conclusion"][1])
        system, request = next((s, b) for s, b in messages if s.startswith(INSTRUCTIONS["review"]))
        self.assertIn("catalog_version_checked", request)
        self.assertIn("[Skill citation_traceability ", system)
        self.assertIn("evidence_id", request)
        tools = [
            e["operation"]
            for e in project.trace("cold")["events"]
            if e["kind"] == "tool" and e["event"] == "attempt"
        ]
        self.assertCountEqual(
            tools, ["search_knowledge_base", "search_papers", "analyze_experiment", "query_database"]
        )
        self.assertEqual(warm["nodes"]["write:related"]["status"], "cached")
        result = execute(
            parser().parse_args(["--root", str(self.root), "status", "warm", "--view", "skills"])
        )
        self.assertEqual(
            result["skills"]["write:related"]["calls"], state["nodes"]["write:related"]["skills"]
        )
        self.assertNotIn("Group available passages", json.dumps(result))
        self.assertNotIn("[Skill", json.dumps(state))

    def test_intake_uses_history_and_intent_but_rules_need_no_model(self):
        project = Project(self.root, settings=self.settings)
        assistant = project.assistant("thread")
        with patch("research_core.llm.providers.deepseek.get_deepseek_client") as factory:
            predict = factory.return_value.chat.completions.create
            predict.side_effect = [reply(INTENT), reply(REWRITE)]
            local = assistant.preview("检索矮星系论文", use_model=False)
            self.assertNotIn("skills", local)
            predict.assert_not_called()
            with patch.dict("os.environ", {"ALIYUN_API_KEY": "fixture"}):
                turn = assistant.preview("检索矮星系论文", use_model=True)
        self.assertEqual(predict.call_count, 2)
        self.assertIn(
            "research_intent_disambiguation", predict.call_args_list[0].kwargs["messages"][0]["content"]
        )
        self.assertIn(
            "search_scope_preservation", predict.call_args_list[1].kwargs["messages"][0]["content"]
        )
        self.assertEqual(set(turn["skills"]), {"intent", "rewrite"})

    async def test_revision_guidance_is_limited_to_model_rewrites(self):
        class ReviewOnce(Capture):
            def __init__(self):
                super().__init__()
                self.reported = False

            def chat(self, messages, **kwargs):
                response = super().chat(messages, **kwargs)
                if messages[0]["content"].startswith(INSTRUCTIONS["review"]) and not self.reported:
                    self.reported = True
                    response.choices[0].message.content = json.dumps(
                        {
                            "issues": [
                                {
                                    "section": "method",
                                    "paragraph": 1,
                                    "type": "fact",
                                    "evidence": "supplied method",
                                    "suggestion": "Clarify the scope.",
                                }
                            ]
                        }
                    )
                return response

        prepare(self.materials, "supplied")
        project = Project(self.root, settings=self.settings)
        with ReviewOnce().providers() as provider:
            state = await project.run("revise", project.from_folder(self.materials, language="en"))
        self.assertEqual(state["status"], "completed", state["reason"])
        edits = [(s, body) for s, body in provider.messages if "[Skill minimal_revision " in s]
        self.assertEqual(len(edits), 1)
        self.assertTrue(edits[0][0].startswith(INSTRUCTIONS["revise"]))
        self.assertIn("[private.section] method", edits[0][1])
        self.assertNotIn("[Skill methodology_writing ", edits[0][0])
        self.assertEqual(state["nodes"]["revise:1:method"]["skills"][0]["operation"], "revise")
