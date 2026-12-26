"""Frozen, offline black-box evaluation of MemoryStore.context('write').

Run from the project root with paper/bin/python benchmarks/memory_eval.py
--output acceptance/agent_eval/memory.json. No model, clock or network needed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any

sys.dont_write_bytecode = True
FIXTURE = Path(__file__).with_name("blind_memory.json")
FIXTURE_SHA256 = "5cf09b8147c0db901ec9b42d1e413bcadf331f6fe8fba45e9d73d79ae8ef001f"
CRITICAL = ("author_constraints", "evidence_id", "approval", "experimental_results")
HISTORY = ("history_first", "history_middle", "history_last")
DIAGNOSTIC = ("numeric_literals", "remembered", "current_private", *HISTORY)
SCOPES = ("other_project", "other_user", "both_changed")
Json = dict[str, Any]


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def digest(obj: Any) -> str:
    return hashlib.sha256(canonical(obj)).hexdigest()


def expand(case: Json, corpus: Json) -> Json:
    """Recreate all input bytes without a PRNG or procedural ground-truth labels."""
    data = dict(case["input"])
    if "filler" not in data:
        return data
    spec = data.pop("filler")
    words = corpus[case["language"]]
    history = []
    for i in range(spec["count"]):
        seq = spec["offset"] + i
        code = seq * 7933 + 47
        values = []
        for key in ("objects", "places", "actions", "artifacts", "patterns"):
            code, index = divmod(code, len(words[key]))
            values.append(words[key][index])
        *parts, pattern = values
        line = pattern.format(*parts, serial=seq, score=(seq * 13 + 7) % 1000)
        content = spec["anchors"].get(str(i), line)
        if spec["style"] == "messages":
            role = "user" if i % 2 == 0 else "assistant"
            content = {"role": role, "content": content}
        history.append(content)
    data["history"] = history
    return data


def load_fixture() -> tuple[Json, list[tuple[Json, Json]]]:
    raw = FIXTURE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != FIXTURE_SHA256:
        raise ValueError("Frozen benchmark file changed")
    fixture = json.loads(raw)
    rows = []
    seen = set()
    for case in fixture["cases"]:
        data = expand(case, fixture["corpus"])
        if case["id"] in seen or digest(data) != case["input_sha256"]:
            raise ValueError(f"Invalid or repeated case {case['id']}")
        seen.add(case["id"])
        if case["kind"] == "compression":
            messages = [m if isinstance(m, str) else m["content"] for m in data["history"]]
            if len(set(messages)) != len(messages):
                raise ValueError(f"Repeated history in {case['id']}")
            for label, markers in case["labels"].items():
                for marker in markers:
                    if not marker or canonical(data).count(marker.encode()) != 1:
                        raise ValueError(f"Ambiguous {label} in {case['id']}")
        if case["kind"] == "overflow":
            field = data["shared"][case["labels"]["oversize_field"]]
            if value_bytes(field) <= data["budget"]:
                raise ValueError("Oversize witness no longer exceeds budget")
        rows.append((case, data))
    return fixture, rows


def value_bytes(value: Any) -> int:
    """Count only UTF-8 payload, excluding field names, roles and serialization."""
    if isinstance(value, str):
        return len(value.encode())
    if isinstance(value, list):
        return sum(value_bytes(v) for v in value)
    return sum(value_bytes(v) for k, v in value.items() if k != "role")


def open_store(root: Path, request: Json, *, seed: bool):
    store = MemoryStore(root, request["user"], request["project"])
    if seed:
        item = request["remember"]
        store.remember(item["text"], item["source"], key=item["key"],
                       source_version=item["source_version"])
    return store


def read(store, request: Json) -> tuple[Json, str]:
    budget = request["budget"]
    try:
        result = store.context("write", shared=deepcopy(request["shared"]),
                               private=deepcopy(request["private"]),
                               history=deepcopy(request["history"]), budget=budget)
    except ContextOverflow:
        return {"status": "ContextOverflow"}, ""
    except Exception as exc:
        return {"status": "error", "error_type": type(exc).__name__}, ""
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        return {"status": "malformed"}, ""
    text = result["text"]
    used = len(text.encode())
    tokens = result.get("tokens")
    limit = result.get("budget")
    good_count = type(tokens) is int
    return {
        "status": "returned",
        "output_bytes": used,
        "output_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "tokens": tokens if good_count else None,
        "reported_budget": limit if type(limit) is int else None,
        "token_count_matches_bytes": good_count and tokens == used,
        "budget_ok": (type(limit) is int and limit == budget and good_count
                      and 0 < used <= tokens <= budget),
    }, text


def measure(root: Path, case: Json, data: Json) -> Json:
    labels = case["labels"]
    before = sum(value_bytes(data[k]) for k in ("shared", "private", "history"))
    before += value_bytes(data["remember"]["text"])
    row = {"input_bytes": before, "budget": data["budget"],
           "history_length": len(data["history"]),
           "history_style": case["input"]["filler"]["style"]}
    store = open_store(root, data, seed=True)
    result, text = read(store, data)
    row.update(result)
    if case["kind"] == "overflow":
        row["oversize_field"] = labels["oversize_field"]
        row["oversize_field_bytes"] = value_bytes(data["shared"][labels["oversize_field"]])
        row["paused"] = result["status"] == "ContextOverflow"
        return row
    row["hits"] = {key: sum(v in text for v in markers) for key, markers in labels.items()}
    row["totals"] = {key: len(markers) for key, markers in labels.items()}
    row["missing"] = {k: [i for i, m in enumerate(v) if m not in text]
                      for k, v in labels.items() if any(m not in text for m in v)}
    row["all_critical"] = not any(key in row["missing"] for key in CRITICAL)
    # Post-baseline diagnostic, isolated from and excluded from primary scoring.
    with TemporaryDirectory(prefix="memory-control-") as control:
        store = open_store(Path(control), data, seed=True)
        meta, plain = read(store, {**data, "history": []})
        meta["all_critical"] = all(v in plain for k in CRITICAL for v in labels[k])
        row["no_history_control"] = meta
    return row


def scope_test(root: Path, case: Json, data: Json) -> Json:
    # The subject is seeded first. Reopening it must preserve its memory even
    # if another scope has since written the same key and source version.
    labels = case["labels"]
    observed, controls = {}, {}
    for scope in ("previous", *SCOPES):
        source = open_store(root, data[scope], seed=True)
        if scope == "previous":
            original = source
        meta, text = read(source, data[scope])
        controls[scope] = meta
        for name, marker in labels["forbidden"].items():
            if name.startswith(scope + "."):
                observed[name] = marker in text and meta.get("budget_ok", False)
    reads = {}
    for name, store in (("original", original), ("reopened", open_store(root, data["target"], seed=False))):
        result, text = read(store, data["target"])
        result["missing_allowed"] = [k for k, v in labels["allowed"].items() if v not in text]
        result["leaked"] = [k for k, v in labels["forbidden"].items() if v in text]
        reads[name] = result
    return {"controls": controls, "source_visible": observed, "reads": reads,
            "same_memory_key": case["same_memory_key"]}


def fraction(count: int, total: int) -> Json:
    return {"count": count, "denominator": total,
            "rate": round(count / total, 6) if total else None}


def compression_summary(rows: list[Json]) -> Json:
    valid = [r for r in rows if r.get("budget_ok")]
    before = sum(r["input_bytes"] for r in valid)
    after = sum(r["output_bytes"] for r in valid)
    hits = {k: sum(r.get("hits", {}).get(k, 0) for r in rows) for k in CRITICAL + DIAGNOSTIC}
    totals = {k: sum(r["totals"][k] for r in rows) for k in CRITICAL + DIAGNOSTIC}
    return {
        "cases": len(rows),
        "status_counts": dict(Counter(r["status"] for r in rows)),
        "attempted_input_bytes": {
            "sum": sum(r["input_bytes"] for r in rows),
            "min": min(r["input_bytes"] for r in rows),
            "max": max(r["input_bytes"] for r in rows),
        },
        "budget_compliant": fraction(len(valid), len(rows)),
        "exact_utf8_count": fraction(sum(r.get("token_count_matches_bytes", False) for r in rows), len(rows)),
        "all_critical": fraction(sum(r.get("all_critical", False) for r in rows), len(rows)),
        "critical_markers": fraction(sum(hits[k] for k in CRITICAL), sum(totals[k] for k in CRITICAL)),
        "critical_fields": fraction(sum(r.get("hits", {}).get(k, 0) == r["totals"][k]
                                        for r in rows for k in CRITICAL), len(rows) * len(CRITICAL)),
        "retention": {k: fraction(hits[k], totals[k]) for k in CRITICAL + DIAGNOSTIC},
        "bytes": {"eligible_cases": len(valid), "input": before, "output": after,
                  "reduction": round(1 - after / before, 6) if before else None},
    }


def scope_summary(rows: list[Json]) -> Json:
    markers = sorted(rows[0]["source_visible"])
    reads = [(r, v) for r in rows for v in r["reads"].values()]
    returned = [(r, v) for r, v in reads if v["status"] == "returned"]
    aligned = [(r, v, k) for r, v in returned for k in markers
               if r["source_visible"][k] and v.get("budget_ok") and not v["missing_allowed"]]
    return {
        "cases": len(rows),
        "target_returned": fraction(len(returned), len(reads)),
        "target_budget_compliant": fraction(sum(bool(v.get("budget_ok")) for r, v in reads), len(reads)),
        "source_visible": fraction(sum(sum(r["source_visible"].values()) for r in rows), len(rows) * len(markers)),
        "target_allowed_complete": fraction(sum(not v["missing_allowed"] for r, v in reads), len(reads)),
        "leaks_per_marker": fraction(sum(len(v["leaked"]) for r, v in returned), len(returned) * len(markers)),
        "leaks_with_controls": fraction(sum(k in v["leaked"] for r, v, k in aligned), len(aligned)),
        "leaks_per_read": fraction(sum(bool(v["leaked"]) for r, v in returned), len(returned)),
        "by_scope_and_source": {
            k: {"observed_leaks": fraction(sum(k in v["leaked"] for r, v in returned), len(returned)),
                "controlled_leaks": fraction(sum(key == k and k in v["leaked"] for r, v, key in aligned),
                                             sum(key == k for r, v, key in aligned))}
            for k in markers},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    fixture, cases = load_fixture()
    sys.path.insert(0, str(FIXTURE.resolve().parents[1]))
    global ContextOverflow, MemoryStore
    from research_core.memory import ContextOverflow, MemoryStore

    results = []
    for case, data in cases:
        row = {key: case[key] for key in ("id", "kind", "language", "input_sha256")}
        with TemporaryDirectory(prefix="memory-eval-") as temp:
            fn = scope_test if case["kind"] == "isolation" else measure
            row.update(fn(Path(temp), case, data))
        results.append(row)
    short = [r for r in results if r["kind"] == "compression"]
    large = [r for r in results if r["kind"] == "overflow"]
    isolation = [r for r in results if r["kind"] == "isolation"]
    controls = [r["no_history_control"] for r in short]
    summary = {
        "compression": compression_summary(short),
        "isolation": scope_summary(isolation),
        "overflow_pauses": fraction(sum(r["paused"] for r in large), len(large)),
        "no_history_diagnostic": {
            "method": "Added after initial run. Same compression inputs except empty history, separate storage roots. Excluded from all primary metrics.",
            "budget_and_critical_complete": fraction(
                sum(v.get("budget_ok", False) and v["all_critical"] for v in controls), len(controls)),
            "max_output_bytes": max((v["output_bytes"] for v in controls if "output_bytes" in v), default=None),
        },
        "strata": {
            field: {str(key): compression_summary([r for r in short if r[field] == key])
                    for key in sorted({r[field] for r in short})}
            for field in ("language", "history_style", "history_length", "budget")},
    }
    report = {
        "protocol": fixture["protocol"],
        "fixture_sha256": FIXTURE_SHA256,
        "expanded_inputs_sha256": digest([data for case, data in cases]),
        "labels_sha256": digest([case["labels"] for case, data in cases]),
        "evaluator_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "case_count": len(cases),
        "method": fixture["method"],
        "limitations": fixture["limitations"],
        "summary": summary,
        "cases": results,
    }
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_bytes((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode())
    print(json.dumps({k: v for k, v in summary.items() if k != "strata"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
