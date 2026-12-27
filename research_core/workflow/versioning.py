"""Explicit input dependencies for checkpoint keys, cache sharing and edit previews."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from research_core.common.hash_utils import checksum, digest, encode
from research_core.mcp.permissions import PUBLIC_SEARCH
from research_core.prompts.system_prompt import INSTRUCTIONS, PROMPT_VERSION

from .node_specs import node_id, validate_sections

# Recheck structured charts on resume without invalidating search, plotting or writing.
CHART_CHECK_VERSION = 2

# Global research material and constraints feed all generative work. Scoped fields
# below must not invalidate unrelated sections or repeat a paid drawing operation.
_SCOPED = {
    "sections", "manual", "dependencies", "outline", "evidence",
    "figures", "use_plotting", "library_version", "evidence_approvals", "expires_at",
    "image_model", "critic_rounds", "online_search", "cutoff", "prompt_limits", "skill_versions",
}


def validate_inputs(inputs: dict):
    if not isinstance(inputs, dict):
        raise ValueError("任务输入必须为 JSON 对象")
    for name in ("online_search", "use_plotting"):
        if name in inputs and type(inputs[name]) is not bool:
            raise ValueError(f"{name} 必须是 JSON 布尔值 true 或 false")
    if "sections" in inputs and inputs["sections"] != {}:
        validate_sections(inputs["sections"])
    if "outline" in inputs:
        if not isinstance(inputs["outline"], dict):
            raise ValueError("大纲必须为对象")
        validate_sections(inputs["outline"].get("sections"))
    if "expires_at" in inputs and type(inputs["expires_at"]) not in (int, float):
        raise ValueError("过期时间必须为 Unix 秒数")
    limits = inputs.get("prompt_limits", {})
    if not isinstance(limits, dict) or any(type(n) is not int or n <= 0 for n in limits.values()):
        raise ValueError("提示词预算必须为正整数")
    if "evidence" in inputs and not isinstance(inputs["evidence"], dict):
        raise ValueError("证据必须为对象")
    manual = inputs.get("manual", {})
    if not isinstance(manual, dict) or any(
        not name or not isinstance(body, str) or not body.strip() for name, body in manual.items()
    ):
        raise ValueError("人工正文不能为空")
    dependencies(inputs, {})
    if not isinstance(inputs.get("figures", []), list) or any(
        not isinstance(item.get("path") if isinstance(item, dict) else item, str)
        for item in inputs.get("figures", [])
    ):
        raise ValueError("figures 必须是含路径的图片列表")


def dependencies(inputs, outline):
    result = {}
    for mapping in (outline.get("dependencies", {}), inputs.get("dependencies", {})):
        if not isinstance(mapping, dict) or any(
            not isinstance(deps, list) or set(deps) - {"search", "plot"}
            for deps in mapping.values()
        ):
            raise ValueError("章节依赖只能引用 search 和 plot")
        result.update(mapping)
    return result


def merge(inputs, changes):
    updated = deepcopy(inputs)
    for key, value in changes.items():
        if key in {"manual", "sections", "dependencies"}:
            if not isinstance(value, dict):
                raise ValueError(f"{key} 修改必须按章节标识传入")
            for name, field in value.items():
                if field is None:
                    updated.setdefault(key, {}).pop(name, None)
                else:
                    updated.setdefault(key, {})[name] = field
        elif value is None:
            updated.pop(key, None)
        else:
            updated[key] = value
    validate_inputs(updated)
    return updated


def impact(state, proposed):
    old = state["inputs"]
    diff = {k: {"before": old.get(k), "after": proposed.get(k)}
            for k in sorted(set(old) | set(proposed)) if old.get(k) != proposed.get(k)}
    outline = state["results"].get("outline", {})
    mapping = dependencies(proposed, outline)
    affected = set()
    for key in diff:
        if key in {"sections", "dependencies", "manual"}:
            before, after = old.get(key, {}), proposed.get(key, {})
            affected.update(node_id("write", name) for name in set(before) | set(after)
                            if before.get(name) != after.get(name))
        elif key in {"evidence", "library_version", "online_search", "cutoff"}:
            affected.add("search")
        elif key in {"figures", "use_plotting", "image_model", "critic_rounds"}:
            affected.add("plot")
        elif key in {"prompt_limits", "skill_versions"}:
            before, after = old.get(key, {}), proposed.get(key, {})
            for op in set(before) | set(after):
                if before.get(op) != after.get(op):
                    if op == "write":
                        affected.update(node_id("write", name) for name in outline.get("sections", {})
                                        if name not in proposed.get("manual", {}))
                    elif op.startswith("write:"):
                        if op[6:] in outline.get("sections", {}) and op[6:] not in proposed.get("manual", {}):
                            affected.add(op)
                    else:
                        affected.add(op)
        elif key == "evidence_approvals":
            affected.add("review")
        elif key != "expires_at":
            affected.add("outline")
    if "outline" in affected:
        affected.update({"search", "plot"})
    for name in outline.get("sections", {}):
        if name not in proposed.get("manual", {}) and (
            "outline" in affected or affected.intersection(mapping.get(name, ["search", "plot"]))
        ):
            affected.add(node_id("write", name))
    if affected:
        affected.update({"review", "compile"})
    ids = [task["id"] for task in state["plan"] if task["id"] in affected]
    ids += sorted(affected - set(ids))
    artifacts, estimates, unpriced = [], state["settings"]["estimates"], []
    cost = 0.0
    for label in ids:
        record = state["nodes"].get(label, {})
        if "artifact" in record:
            artifacts += [record["artifact"], *record["files"]]
        op, _, name = label.partition(":")
        if ((op == "write" and name in proposed.get("manual", {}))
                or (op == "plot" and (proposed.get("figures") or not proposed.get("use_plotting", True)))
                or (op == "search" and "evidence" in proposed)
                or (op == "outline" and "outline" in proposed)):
            continue
        if op in estimates:
            cost += estimates[op]
        else:
            unpriced.append(label)
    return {"nodes": ids, "artifacts": artifacts, "estimated_cost": round(cost, 12),
            "unpriced": unpriced, "diff": diff}


def material(output: dict) -> dict:
    """A replaced file at an unchanged input path must invalidate its consumers."""
    hashes = {p: checksum(Path(p)) for p in output.get("_files", [])}
    data = {k: v for k, v in output.items() if k not in ("_usage", "_files")}
    if not hashes:
        return data
    raw = encode(data)
    for path in sorted(hashes, key=len, reverse=True):
        raw = raw.replace(encode(path)[1:-1], ("sha256:" + hashes[path]).encode())
    return {**json.loads(raw), "_checksums": list(hashes.values())}


def fingerprint(settings, inputs, task, results, scope, *, assigned_tools=None, skill_plan=None):
    op, section = task["node"], task["section"]
    source = {key: val for key, val in inputs.items() if key not in _SCOPED}
    upstream = {}
    source["prompt_limit"] = inputs.get("prompt_limits", {}).get(op)
    if skill_plan is not None:
        # Do not invalidate other sections or chart types for a nonmatching skill.
        active = {key: group.version for key, group in skill_plan.items() if group.skills}
        if active:
            source["skill_selection"] = active
    elif op in inputs.get("skill_versions", {}):
        source["skill_version"] = inputs["skill_versions"][op]
        source["skill_tools"] = sorted(assigned_tools or ())
    if (op == "search" and inputs.get("online_search") and assigned_tools is not None
            and PUBLIC_SEARCH not in assigned_tools):
        # Keep the established key for fully enabled searches and for offline tasks.
        source["external_disabled"] = True
    if op == "outline":
        source["outline"] = inputs.get("outline")
    elif op in {"search", "plot"}:
        upstream["outline"] = material(results["outline"])
        if op == "search":
            source.update(evidence=inputs.get("evidence"), library_version=inputs.get("library_version"),
                          online_search=inputs.get("online_search"), cutoff=inputs.get("cutoff"))
        else:
            figures = inputs.get("figures", [])
            paths = [p["path"] if isinstance(p, dict) else p for p in figures]
            source.update(figures=figures, hashes=[checksum(Path(p)) for p in paths],
                          use_plotting=inputs.get("use_plotting", True),
                          image_model=inputs.get("image_model"), critic_rounds=inputs.get("critic_rounds"))
    elif op == "write":
        if section in inputs.get("manual", {}):
            source = {"manual": inputs["manual"][section]}
        else:
            outline = results["outline"]
            upstream["outline"] = {k: v for k, v in material(outline).items()
                                   if k not in ("sections", "dependencies")}
            for key in dependencies(inputs, outline).get(section, ("search", "plot")):
                upstream[key] = material(results[key])
            source["scope"] = scope
    else:
        source.update(evidence_approvals=inputs.get("evidence_approvals", []),
                      library_version=inputs.get("library_version"))
        if op == "review" and any(
            isinstance(fig, dict) and ("chart" in fig or "series" in fig)
            for fig in results["plot"].get("figures", [])
        ):
            source["chart_check_version"] = CHART_CHECK_VERSION
        upstream = {k: material(v) for k, v in results.items() if k != "write"}
        upstream["write"] = [(k, material(v)) for k, v in results["write"].items()]
    versions = [inputs.get(name, getattr(settings, name))
                for name in ("model", "prompt_version", "data_version")]
    # Resumed checkpoints retain the original settings, even after a prompt upgrade.
    if op in INSTRUCTIONS and versions[1] != PROMPT_VERSION:
        versions.append(PROMPT_VERSION)
    return digest([task["id"], versions, source, upstream])
