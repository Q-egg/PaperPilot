"""Bundled example data must preserve all experiment measurements across translations."""

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ExampleTests(unittest.TestCase):
    def test_example_preserves_experimental_results(self):
        examples = ROOT / "frontend/examples"

        def numeric_columns(filename):
            log = json.loads((examples / filename).read_text(encoding="utf-8"))["log"]
            results = []
            for row in log.splitlines():
                if row.startswith("|"):
                    results.append(
                        [s for s in row.split("|") if s.strip().strip("*").replace(".", "").isdigit()]
                    )
            return results

        self.assertEqual(numeric_columns("cvpr_example_zh.json"), numeric_columns("cvpr_example.json"))
