"""Regression for method/metric binding when the same scores occur in prose."""
import json
import unittest

from benchmarks.chart_swaps import FIXTURE, evaluate
from research_core.agents.fact_check_agent import FactCheckAgent


def conflicts(log, labels, metric, values):
    chart = {"labels": labels, "series": [{"name": metric, "values": values}]}
    issues = FactCheckAgent().review({}, log, figures=[{"chart": chart}])
    return [issue["evidence"] for issue in issues]


class ChartAlignmentTests(unittest.TestCase):
    def test_eemc_and_tsam_comparison_cannot_explain_a_swap(self):
        log = json.loads(FIXTURE.read_bytes())["log"]
        labels = ["EEMC", "TSAM (Ours)"]
        for series in ["Null S(↓)", "Null S"]:
            with self.subTest(series=series):
                errors = conflicts(log, labels, series, [0.017, 0.007])
                self.assertEqual([e["label"] for e in errors], labels)
                self.assertEqual([(e["found"], e["expected"]) for e in errors],
                                 [("0.017", "0.007"), ("0.007", "0.017")])
                for e in errors:
                    self.assertEqual(len(e["lines"]), 1)
                    self.assertTrue(e["lines"][0].startswith("| " + e["label"] + " |"))
                self.assertEqual(conflicts(log, labels, series, [0.007, 0.017]), [])

    def test_table_pair_wins_regardless_of_names_case_or_log_order(self):
        table = "| Method | Accuracy (%) |\n|---|---|\n| **Alpha** | 80 |\n| Beta | 90 |"
        comparison = "Beta outperformed Alpha on accuracy (90% vs 80%)."
        for log in (table + "\n\n" + comparison, comparison + "\n\n" + table):
            with self.subTest(log=log):
                errors = conflicts(log, ["ALPHA", "beta"], "Accuracy (%)", [90, 90])
                self.assertEqual([(e["label"], e["expected"], e["unit"]) for e in errors],
                                 [("ALPHA", "80", "%")])

    def test_distinct_coordinates_even_when_tokens_coincide(self):
        # Flattening row and column into a set loses the differing run numbers.
        log = "| 方案 | 时延 (ms) |\n|---|---|\n| Run 1 | 20 |\n| Run 2 | 31 |"
        errors = conflicts(log, ["Run 2", "Run 1"], "时延（ms）", [20, 31])
        self.assertEqual([(e["label"], e["expected"]) for e in errors],
                         [("Run 2", "31"), ("Run 1", "20")])

    def test_disagreeing_cells_require_review_but_identical_repeats_are_safe(self):
        table = "| Model | Loss |\n|---|---|\n| Alpha | 0.10 |"
        self.assertFalse(conflicts(table + "\n\n" + table, ["Alpha"], "Loss", [.1]))
        log = table + "\n\n" + table.replace("0.10", "0.12")
        for value in [.10, .12, .14]:
            with self.subTest(value=value):
                issue, = conflicts(log, ["Alpha"], "Loss", [value])
                self.assertIsNone(issue["expected"])
                self.assertEqual(issue["reason"], "ambiguous_cell")
                self.assertEqual(len(issue["lines"]), 2)

    def test_unstructured_logs_still_support_label_and_unit_checks(self):
        log = "Atlas accuracy: 90%\nLuna accuracy: 81%"
        self.assertEqual(conflicts(log, ["Atlas", "Luna"], "Accuracy (%)", [90, 81]), [])
        swapped = conflicts(log, ["Atlas", "Luna"], "Accuracy (%)", [81, 90])
        self.assertEqual([e["expected"] for e in swapped], ["90", "81"])
        unit, = conflicts("Atlas accuracy: 90 ms", ["Atlas"], "Accuracy (%)", [90])
        self.assertIsNone(unit["expected"])

    def test_metric_units_and_source_lines_stay_separate(self):
        log = "| Model | Latency (ms) | Latency (s) |\n|---|---|---|\n| Alpha | 35 | 0.035 |"
        self.assertFalse(conflicts(log, ["Alpha"], "Latency (ms)", [35]))
        self.assertFalse(conflicts(log, ["Alpha"], "Latency (s)", [.035]))
        issue, = conflicts(log, ["Alpha"], "Latency (ms)", [.035])
        self.assertEqual((issue["expected"], issue["unit"]), ("35", "ms"))
        ambiguous, = conflicts(log, ["Alpha"], "Latency", [35])
        self.assertEqual(ambiguous["reason"], "ambiguous_cell")
        self.assertIsNone(ambiguous["expected"])
        unknown, = conflicts(log, ["Other"], "Recall", [97])
        self.assertEqual(unknown["lines"], [])

    def test_chinese_table_and_multi_series_preserve_method_and_metric(self):
        log = json.loads(FIXTURE.with_name("cvpr_example_zh.json").read_bytes())["log"]
        chart = {"labels": ["EEMC", "TSAM （本文方法）"], "series": [
            {"name": "已见类 F", "values": [.513, .568]},
            {"name": "无目标 S(↓)", "values": [.017, .007]},
        ]}
        issues = FactCheckAgent().review({}, log, figures=[{"chart": chart}])
        self.assertEqual([(i["evidence"]["label"], i["evidence"]["series"], i["evidence"]["expected"])
                          for i in issues], [("EEMC", "无目标 S(↓)", "0.007"),
                                             ("TSAM （本文方法）", "无目标 S(↓)", "0.017")])

    def test_all_pairs_in_original_example(self):
        result = evaluate()
        self.assertEqual(result["mismatches"], [])
        self.assertTrue(result["passed"])
        self.assertEqual(result["totals"], {
            "controls": 5, "flagged_controls": 0, "swaps": 140, "swaps_passing_value_check": 140,
            "flagged_swaps": 140, "exact_pairs": 140, "misplaced": 280, "located": 280,
            "missed": 0, "false_positives": 0, "duplicates": 0, "wrong_evidence": 0,
        })
        for name, row in result["metrics"].items():
            with self.subTest(metric=name):
                self.assertEqual((row["controls"], row["exact_pairs"], row["located"]), (1, 28, 56))
