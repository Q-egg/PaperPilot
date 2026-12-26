"""Offline chart regression. Keep the original table as the independent answer key."""
import argparse
import base64
import json
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from itertools import combinations
from pathlib import Path

from research_core.agents.fact_check_agent import FactCheckAgent
from research_core.figures.chart_renderer import render_chart

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "frontend/examples/cvpr_example.json"


def first_table(log):
    """The fixed example's first three columns are method, task and backbone."""
    table = []
    for line in log[log.index("| Method |"):].splitlines():
        if not line.strip().startswith("|"):
            break
        table.append([s.strip().replace("**", "") for s in line.strip().strip("|").split("|")])
    columns, rows = table[0][3:], table[2:]
    labels = [row[0] for row in rows]
    if len(labels) != 8 or len(set(labels)) != 8 or len(columns) != 5 or len(set(columns)) != 5:
        raise ValueError("Unexpected example table dimensions or duplicate labels")
    return labels, {name: [float(row[i]) for row in rows] for i, name in enumerate(columns, 3)}


def evaluate():
    data = FIXTURE.read_bytes()
    log = json.loads(data)["log"]
    labels, metrics = first_table(log)
    agent = FactCheckAgent()
    mismatches, by_metric = [], {}
    for metric, original in metrics.items():
        if len(set(original)) != len(labels):
            raise ValueError("Swapping tied values would not create a negative example")
        counts = Counter(dict.fromkeys((
            "controls", "flagged_controls", "swaps", "swaps_passing_value_check",
            "flagged_swaps", "exact_pairs", "misplaced", "located", "missed",
            "false_positives", "duplicates", "wrong_evidence"), 0))
        for pair in [(), *combinations(range(len(labels)), 2)]:
            values = original.copy()
            if pair:
                i, j = pair
                values[i], values[j] = values[j], values[i]
            chart = {"kind": "bar", "labels": labels, "series": [{"name": metric, "values": values}]}
            image = render_chart(chart, log, "16:9")
            if not base64.b64decode(image, validate=True).startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("Chart did not render")
            findings = agent.review({}, log, figures=[{"chart": chart}])
            expected = {(labels[k], metric): (original[k], values[k]) for k in pair}
            found, wrong = set(), []
            for issue in findings:
                evidence = issue["evidence"]
                key = evidence["label"], evidence["series"]
                found.add(key)
                if key in expected:
                    correct, observed = expected[key]
                    if (evidence.get("expected") is None or
                            Decimal(evidence["expected"]) != Decimal(str(correct)) or
                            Decimal(evidence["found"]) != Decimal(str(observed))):
                        wrong.append(key)
            if pair:
                counts["swaps"] += 1
                counts["swaps_passing_value_check"] += 1
                counts["flagged_swaps"] += bool(findings)
                counts["exact_pairs"] += found == expected.keys() and len(findings) == 2
            else:
                counts["controls"] += 1
                counts["flagged_controls"] += bool(findings)
            counts["misplaced"] += len(expected)
            counts["located"] += len(found & expected.keys())
            counts["missed"] += len(expected.keys() - found)
            counts["false_positives"] += len(found - expected.keys())
            counts["duplicates"] += len(findings) - len(found)
            counts["wrong_evidence"] += len(wrong)
            if found != expected.keys() or len(findings) != len(found) or wrong:
                mismatches.append({"metric": metric, "swapped": [labels[k] for k in pair],
                                   "missed": sorted(expected.keys() - found),
                                   "unexpected": sorted(found - expected.keys()), "wrong_evidence": wrong})
        by_metric[metric] = dict(counts)
    totals = Counter()
    for row in by_metric.values():
        totals.update(row)
    return {"tested_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "fixture": str(FIXTURE.relative_to(ROOT)), "fixture_sha256": sha256(data).hexdigest(),
            "methods": labels, "metrics": by_metric, "totals": dict(totals),
            "mismatches": mismatches, "passed": not mismatches}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "acceptance")
    args = parser.parse_args()
    result = evaluate()
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "chart_swaps.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(result["totals"])
    if not result["passed"]:
        raise SystemExit(f"Chart check failed. Inspect {args.output / 'chart_swaps.json'}")


if __name__ == "__main__":
    main()
