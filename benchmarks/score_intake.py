"""Score completed predictions offline. Only IDs join the two local files."""

import argparse
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median


GOLD = Path(__file__).with_name("blind_intake.json")
GOLD_SHA256 = "ac2fd2bfdfbe5b6cfb5770a56b0396679866565d73d6a9cd0fb0c276845e3d3f"
INTENTS = ("paper", "section", "search", "verify", "plot", "clarify")
SECTIONS = {"abstract", "introduction", "related", "method", "experiments", "conclusion"}
FIELDS = {
    "id", "intent", "section", "confidence", "source", "reason", "prompt", "keywords",
    "rewrite_source", "rewrite_reason", "usage", "elapsed_ms",
}
USAGE = {"attempts", "retries", "tokens", "cost", "estimated", "unpriced", "trace_id"}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(pairs):
    data = dict(pairs)
    check(len(data) == len(pairs), "Duplicate JSON object key")
    return data


def load_rows(path, *, gold=False):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if gold:
        check(digest == GOLD_SHA256, "Frozen benchmark SHA-256 mismatch")
    rows = json.loads(raw, object_pairs_hook=unique_object)
    check(isinstance(rows, list) and rows, "Expected a nonempty JSON array")
    index = {}
    for number, row in enumerate(rows, 1):
        error = f"Invalid {'gold' if gold else 'prediction'} row {number}"
        check(isinstance(row, dict), error)
        key = row.get("id")
        check(isinstance(key, str) and key and key not in index, error + " (missing or duplicate id)")
        check(row.get("intent") in INTENTS, error + " (intent)")
        section = row.get("section")
        check(isinstance(section, str) and (not section or section in SECTIONS), error + " (section)")
        if gold:
            check(bool(section) == (row["intent"] == "section"), error + " (section target)")
            keep = row["keep"]
            check(keep and len(keep) == len(set(keep)) and all(s and s in row["text"] for s in keep),
                  error + " (keep)")
        else:
            validate_prediction(row, error)
        index[key] = row
    return index, digest


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def validate_prediction(row, error):
    # Whitelist prediction fields so appended labels, original text and keep lists fail validation.
    check(FIELDS <= row.keys() <= FIELDS | {"model", "question"}, error + " (missing or unexpected fields)")
    check(isinstance(row.get("question", ""), str), error + " (question)")
    for field in ("source", "reason", "prompt", "rewrite_source", "rewrite_reason"):
        check(isinstance(row[field], str), error + f" ({field})")
    check(number(row["confidence"]) and row["confidence"] <= 1, error + " (confidence)")
    check(number(row["elapsed_ms"]), error + " (elapsed_ms)")
    check(isinstance(row["keywords"], list) and all(isinstance(s, str) for s in row["keywords"]),
          error + " (keywords)")
    check(row["source"] in ("model", "rule"), error + " (source)")
    check(row["rewrite_source"] in ("model", "template", "skipped"), error + " (rewrite_source)")
    check((row["intent"] == "clarify") == (row["rewrite_source"] == "skipped"),
          error + " (inconsistent rewrite status)")
    usage = row["usage"]
    check(isinstance(usage, dict) and usage.keys() == USAGE, error + " (usage fields)")
    for field in USAGE - {"trace_id", "cost"}:
        check(type(usage[field]) is int and usage[field] >= 0, error + f" (usage.{field})")
    check(isinstance(usage["trace_id"], str) and number(usage["cost"]), error + " (usage)")
    check(usage["retries"] <= usage["attempts"], error + " (retries)")
    model = row.get("model", "")
    check(isinstance(model, str), error + " (model)")
    if not model:
        check(row["source"] == "rule" and row["rewrite_source"] != "model" and not usage["attempts"],
              error + " (model name required for model runs)")


def rate(hits, total):
    return {"hits": hits, "total": total, "rate": hits / total if total else None}


def classification(pairs):
    matrix = {label: dict.fromkeys(INTENTS, 0) for label in INTENTS}
    for gold, pred in pairs:
        matrix[gold["intent"]][pred["intent"]] += 1
    metrics = {}
    for label in INTENTS:
        tp = matrix[label][label]
        support = sum(matrix[label].values())
        predicted = sum(row[label] for row in matrix.values())
        metrics[label] = {
            "support": support, "predicted": predicted, "correct": tp,
            "precision": tp / predicted if predicted else 0.0,
            "recall": tp / support if support else 0.0,
            "f1": 2 * tp / (support + predicted) if support + predicted else 0.0,
        }
    correct = sum(item["correct"] for item in metrics.values())
    return {
        "accuracy": rate(correct, len(pairs)),
        "macro_f1": sum(item["f1"] for item in metrics.values()) / len(INTENTS),
        "per_class": metrics,
        "confusion_true_by_predicted": matrix,
        "definition": "混淆矩阵按真实类别分行、预测类别分列。各类分母为零时按 0 计，Macro-F1 为六类 F1 的算术平均。",
    }


def sections(pairs):
    targets = [(g, p) for g, p in pairs if g["intent"] == "section"]
    routed = [(g, p) for g, p in targets if p["intent"] == "section"]
    joint = sum(g["section"] == p["section"] for g, p in routed)
    return {
        "joint": rate(joint, len(targets)),
        "section_given_correct_intent": rate(joint, len(routed)),
        "definition": "联合命中要求意图和章节都正确，分母为所有真实 section 样本。条件命中的分母仅计其中意图预测正确的样本。",
    }


def evaluate_rewrites(pairs):
    eligible = [(g, p) for g, p in pairs if g["intent"] != "clarify"]
    attempted = [(g, p) for g, p in eligible if p["rewrite_source"] != "skipped"]
    false_clarify = len(eligible) - len(attempted)
    failures = []
    pieces = full = 0
    for gold, pred in pairs:
        errors = []
        if pred["intent"] != gold["intent"]:
            errors.append("intent_mismatch")
        elif gold["intent"] == "section" and pred["section"] != gold["section"]:
            errors.append("section_mismatch")
        if gold["intent"] == "clarify":
            if pred["intent"] != "clarify":
                errors.append("missed_clarification")
        elif pred["intent"] == "clarify":
            errors.append("false_clarification")
        else:
            matched = sum(item in pred["prompt"] for item in gold["keep"])
            pieces += matched
            if matched == len(gold["keep"]):
                full += 1
            else:
                errors.append("missing_keep" if pred["prompt"].strip() else "empty_rewrite")
        if errors:
            failures.append({"id": gold["id"], "types": errors})

    def retention(rows):
        return {"all_kept": rate(full, len(rows)),
                "items_kept": rate(pieces, sum(len(g["keep"]) for g, _ in rows))}

    return {
        "all_non_clarify": retention(eligible),
        "non_skipped_only": retention(attempted),
        "false_clarification": rate(false_clarify, len(eligible)),
        "definition": (
            "只看真实非澄清样本。每个 keep 项须在最终 prompt 中原样连续出现，区分大小写，不做归一化，"
            "不计 keywords。all_kept 以样本为分母且要求全部项命中，items_kept 以标注项总数为分母。"
            "all_non_clarify 将误触发澄清计为样本及其所有项未命中。non_skipped_only 排除这些样本及其所有项，"
            "包括模板改写，空改写按未命中处理。其他意图错误仍按原样保留情况计分。分母为零时比率为 null。"
        ),
    }, failures


def runtime(rows):
    sources = Counter(p["source"] for p in rows)
    rewrites = Counter(p["rewrite_source"] for p in rows)
    model_runs = [p for p in rows if p.get("model")]
    totals = {key: sum(p["usage"][key] for p in rows) for key in sorted(USAGE - {"trace_id", "cost"})}
    cost = math.fsum(p["usage"]["cost"] for p in rows)
    elapsed = sorted(p["elapsed_ms"] for p in rows)
    degraded = [p for p in model_runs if p["source"] == "rule" or p["rewrite_source"] == "template"]
    return {
        "model_rows": len(model_runs),
        "rule_only_rows": len(rows) - len(model_runs),
        "intent_source": {key: sources[key] for key in ("model", "rule")},
        "rewrite_source": {key: rewrites[key] for key in ("model", "template", "skipped")},
        "fallback": {
            "intent": sum(p["source"] == "rule" for p in model_runs),
            "rewrite": sum(p["rewrite_source"] == "template" for p in model_runs),
            "affected_rows": len(degraded),
        },
        "usage": {
            **totals,
            "attempted_rows": sum(p["usage"]["attempts"] > 0 for p in rows),
            "attempts_excluding_retries": totals["attempts"] - totals["retries"],
            "recorded_cost": cost,
            "total_cost": None if totals["unpriced"] else cost,
        },
        "elapsed_ms": {"sum": sum(elapsed), "median": median(elapsed), "p95": elapsed[math.ceil(.95 * len(rows)) - 1]},
        "definition": (
            "attempts 是黑盒记录的实际尝试次数，含重试。来源计数表示最终采用的结果。仅在模型模式下统计意图转规则和"
            "改写转模板的降级，澄清跳过不算降级。费用沿用预测文件单位，有未定价记录时总费用为 null。"
            "耗时为逐条记录的统计，P95 取升序第 ceil(0.95 × 样本数) 项。"
        ),
    }


def score(path):
    gold, gold_hash = load_rows(GOLD, gold=True)
    predictions, prediction_hash = load_rows(path)
    missing = len(gold.keys() - predictions.keys())
    extra = len(predictions.keys() - gold.keys())
    check(not missing and not extra, f"Prediction IDs mismatch (missing={missing}, extra={extra})")
    pairs = [(item, predictions[key]) for key, item in gold.items()]
    rewrites, failures = evaluate_rewrites(pairs)
    return {
        "samples": len(pairs), "gold_sha256": gold_hash, "predictions_sha256": prediction_hash,
        "intent": classification(pairs), "section": sections(pairs), "rewrite": rewrites,
        "runtime": runtime(list(predictions.values())), "failures": failures,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predictions", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        for source in (GOLD, args.predictions, Path(__file__)):
            check(args.output.resolve() != source.resolve() and
                  not (args.output.exists() and args.output.samefile(source)),
                  "Output would overwrite a protected input")
        report = score(args.predictions)
        body = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(body + "\n", encoding="utf-8")
    except (ValueError, OSError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
