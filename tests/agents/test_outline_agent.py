"""The visible outline entry point must be the one wired into the live graph."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from research_core.agents.agent_registry import AgentRegistry
from research_core.agents.outline_agent import OutlineAgent
from research_core.manuscript import FIELDS
from research_core.prompts import outline_prompt
from research_core.prompts.system_prompt import INSTRUCTIONS


class OutlineTests(unittest.TestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(inputs={"template": "cvpr2025"})
        self.raw = dict(
            title="Example",
            sections={name: name for name in FIELDS},
            queries=[" ", " topic ", "x" * 301, "a", "b", "c", "d"],
            plotting_plan=[{}] * 10,
            _files=["ignored"],
        )
        self.predict = Mock(return_value=self.raw)
        self.handler = AgentRegistry(ask=self.predict).handlers()["outline"]

    def test_registration_and_public_fields(self):
        self.assertIsInstance(self.handler.__self__, OutlineAgent)
        self.assertEqual(INSTRUCTIONS["outline"], outline_prompt.INSTRUCTION)
        result = self.handler(self.ctx)
        self.predict.assert_called_once_with(self.ctx, "outline", {"template": "cvpr2025"})
        self.assertEqual(result["queries"], ["topic", "a", "b", "c"])
        self.assertEqual(len(result["plotting_plan"]), 8)
        self.assertNotIn("_files", result)
        self.assertEqual(result["dependencies"]["related"], ["search"])

    def test_empty_sections_are_rejected(self):
        self.raw["sections"]["experiments"] = ""
        with self.assertRaisesRegex(ValueError, "六个章节"):
            self.handler(self.ctx)

    def test_invalid_drawing_plan_rejected(self):
        self.raw["plotting_plan"] = [None]
        with self.assertRaisesRegex(ValueError, "绘图计划"):
            self.handler(self.ctx)
