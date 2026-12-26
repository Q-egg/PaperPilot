"""Coverage for the installed guidance, without invoking a model or an external provider."""

import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from research_core.agents.base_agent import ask_model
from research_core.mcp.permissions import ANALYZE, LOOKUP, PUBLIC_SEARCH
from research_core.memory import MemoryStore
from research_core.skills import Conditions, Skill, SkillManager, SkillRegistry, SkillScene
from research_core.skills.skill_selector import MODEL_AGENTS, node_scene


def names(selection):
    return {s.name for s in selection.skills}


def example(name, **kwargs):
    return Skill(name, "1.0", "A note", ("writing_agent",), (), "Use supplied values.", **kwargs)


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.manager = SkillManager()

    def test_every_builtin_is_reachable_on_an_authorized_scene(self):
        possible = set()
        for op in MODEL_AGENTS:
            for section in ("introduction", "abstract", "related", "method", "experiments", "conclusion"):
                for present in (False, True):
                    scene = SkillScene(
                        section=section if op in ("write", "revise") else None,
                        plot_type=("diagram" if present else "plot") if op == "plot" else None,
                        has_history=present,
                        intent="search" if op == "rewrite" else None,
                        has_evidence=present,
                        has_figures=present,
                        template="cvpr2025" if present else "iclr2025",
                        language="zh" if present else "en",
                    )
                    possible.update(names(self.manager.select(op, scene=scene)))
        self.assertEqual(possible, {s.name for s in self.manager.registry.skills})
        self.assertGreaterEqual(len(possible), 6)

    def test_conference_and_language_filters(self):
        cvpr = self.manager.select("outline", scene=SkillScene(template="cvpr2025"))
        iclr = self.manager.select("outline", scene=SkillScene(template="iclr2025"))
        self.assertEqual(names(cvpr) - names(iclr), {"cvpr_visual_evidence"})
        self.assertEqual(names(iclr) - names(cvpr), {"iclr_evaluation_plan"})
        self.assertTrue({"paper_outlining", "literature_search_strategy"} <= names(cvpr))
        scene = SkillScene(section="method", language="en")
        self.assertNotIn("chinese_terminology", names(self.manager.select("write", scene=scene)))
        self.assertIn(
            "chinese_terminology",
            names(self.manager.select("write", scene=replace(scene, language="zh"))),
        )

    def test_evidence_requires_an_actual_visible_passage(self):
        hit = {"text": "Evidence text.", "page": 1, "evidence_id": "source-page"}
        for item, supported in (
            ({}, False),
            ({"evidence": []}, False),
            ({"verification": "metadata_only", "evidence": [hit]}, False),
            ({"verification": "local_pdf", "evidence": [hit]}, True),
        ):
            with self.subTest(item=item):
                results = {"search": {"citations": {"A": item}}}
                group = self.manager.for_node("write", {}, results, "related", set())["write"]
                self.assertEqual("literature_synthesis" in names(group), supported)
                self.assertEqual("evidence_gap" in names(group), not supported)

    def test_private_scope_and_citation_permission(self):
        results = {
            "search": {"citations": {"X": {"evidence": [{"text": "A"}]}}},
            "plot": {"figures": [{"caption": "x"}]},
            "outline": {"dependencies": {"method": [], "related": ["search"]}},
        }
        scene = node_scene("write", {}, results, "method")
        self.assertIsNone(scene.has_evidence)
        self.assertIsNone(scene.has_figures)
        review = self.manager.for_node("review", {}, results, None, {LOOKUP})["review"]
        denied = self.manager.for_node("review", {}, results, None, set())["review"]
        self.assertIn("citation_traceability", names(review))
        self.assertNotIn("citation_traceability", names(denied))
        self.assertIn("claim_evidence_review", names(denied))
        self.assertFalse(self.manager.instructions("search"))
        self.assertFalse(self.manager.instructions("compile"))

    def test_chart_and_diagram_never_share_their_guidance(self):
        data = {"outline": {"plotting_plan": [{"plot_type": "diagram"}, {"plot_type": "plot"}]}}
        plan = self.manager.for_node("plot", {}, data, None, {ANALYZE})
        self.assertEqual(names(plan["plot"]), {"chart_selection", "metric_alignment"})
        self.assertEqual(names(plan["diagram"]), {"scientific_diagram"})
        limited = self.manager.for_node("plot", {}, data, None, set())
        self.assertNotIn("metric_alignment", names(limited["plot"]))
        self.assertEqual(plan["diagram"].version, limited["diagram"].version)

    def test_multiple_conditions_are_conjunctive(self):
        rule = Conditions(sections=("related", "introduction"), languages=("zh",), requires_evidence=True)
        manager = SkillManager(SkillRegistry([example("only", conditions=rule)]))
        target = SkillScene(section="introduction", language="zh", has_evidence=True)
        self.assertTrue(manager.instructions("write", scene=target))
        for other in [
            replace(target, section="method"),
            replace(target, language="en"),
            replace(target, has_evidence=False),
            SkillScene(),
        ]:
            self.assertFalse(manager.instructions("write", scene=other))

    def test_priority_ties_are_stable_and_whole_skills_are_dropped(self):
        skills = [
            example(name, priority=priority, optional=True)
            for name, priority in (("c", 30), ("b", 75), ("a", 75))
        ]
        group = SkillManager(SkillRegistry(skills)).select("write")
        self.assertEqual([s.name for s in group.skills], ["a", "b", "c"])
        first, _ = SkillManager(SkillRegistry([skills[-1]])).select("write").render()
        text, report = group.render(budget=len(first.encode()))
        self.assertEqual(text, first)
        self.assertEqual(report["skipped_budget"], ["b", "c"])
        self.assertEqual(report["units"], len(first.encode()))

    def test_author_context_wins_over_optional_instructions(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = MemoryStore(root, "user", "project")
        ctx = SimpleNamespace(
            inputs=dict(
                language="en",
                template="iclr2025",
                model="mock",
                goal="g" * 300,
                experimental_log="Evidence AA 45",
                prompt_limits={"outline": 550},
            ),
            stores=SimpleNamespace(memory=store),
            tools=set(),
            skill_usage=[],
        )
        with patch(
            "research_core.agents.base_agent.call_llm_with_text_prompt",
            return_value={"parsed_response": {"title": "Example"}},
        ) as request:
            ask_model(ctx, "outline", {}, skills=self.manager)
        message = request.call_args.args[0]
        self.assertIn("Evidence AA 45", message)
        self.assertIn(ctx.inputs["goal"], message)
        self.assertTrue(ctx.skill_usage[0]["skipped_budget"])
        self.assertLessEqual(len(message.encode()) + ctx.skill_usage[0]["units"], 550)
        request.assert_called_once()

    def test_permission_is_a_filter_not_a_grant(self):
        forbidden = replace(example("external"), required_tools=(PUBLIC_SEARCH,))
        manager = SkillManager(SkillRegistry([forbidden]))
        self.assertFalse(manager.instructions("write", assigned={PUBLIC_SEARCH}))
