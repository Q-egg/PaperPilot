"""Describe one acyclic writing pass and extend it with targeted repair work."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from research_core.config.settings import Settings

from .node_specs import NODE_SPECS, node_id, validate_sections


class Planner:
    def __init__(self, settings: Settings):
        self.settings = settings

    def task(self, op, deps=(), *, section=None, round_no=0, skip=False):
        spec = NODE_SPECS[op]
        return {
            "id": node_id(op, section, round_no),
            "node": op,
            "requires": list(deps),
            "section": section,
            "round": round_no,
            "tools": [] if skip else list(spec.tools),
            "resources": [] if skip else list(spec.resources),
            "optional_tools": [] if skip else list(spec.optional_tools),
            "budget": {
                "seconds": self.settings.node_timeout,
                "cost": 0 if skip else self.settings.estimates.get(op),
            },
            "done_when": spec.done_when,
            "assigned": None,
        }

    @staticmethod
    def validate(tasks: list[dict]) -> None:
        graph = {t["id"]: t["requires"] for t in tasks}
        if len(graph) != len(tasks):
            raise ValueError("计划包含重复任务")
        missing = {dep for deps in graph.values() for dep in deps} - graph.keys()
        if missing:
            raise ValueError(f"计划缺少依赖 {sorted(missing)}")
        try:
            tuple(TopologicalSorter(graph).static_order())
        except CycleError as exc:
            raise ValueError("计划存在循环依赖") from exc

    @staticmethod
    def missing(inputs: dict) -> list[str]:
        return [
            k
            for k in ("goal", "experimental_log")
            if not isinstance(inputs.get(k), str) or not inputs[k].strip()
        ]

    def build(self, inputs: dict, sections: dict | None = None) -> list[dict]:
        """Before the outline is known one placeholder represents the writing stage."""
        if sections is not None:
            validate_sections(sections)
        writers = [
            self.task("write", ("search", "plot"), section=name, skip=name in inputs.get("manual", {}))
            for name in (sections or [None])
        ]
        tasks = [
            self.task("outline", skip="outline" in inputs),
            self.task("search", ["outline"], skip="evidence" in inputs),
            self.task(
                "plot",
                ["outline"],
                skip=bool(inputs.get("figures")) or not inputs.get("use_plotting", True),
            ),
            *writers,
            self.task("review", [writer["id"] for writer in writers]),
            self.task("compile", ["review"]),
        ]
        if not inputs.get("online_search"):
            tasks[1]["optional_tools"] = []
        tasks[0]["objective"] = inputs.get("goal", "")
        if sections is not None:
            for writer in writers:
                writer["scope"] = sections[writer["section"]]
        self.validate(tasks)
        return tasks

    def extend(self, tasks: list[dict], action: str, sections: list[str], round_no: int) -> list[dict]:
        """Add a new generation of nodes instead of a cycle in an existing pass."""
        previous = node_id("review", round_no=round_no - 1)
        updates = [
            self.task(action, [previous], section=section, round_no=round_no)
            for section in (sections if action == "revise" else [None])
        ]
        review = self.task("review", [u["id"] for u in updates], round_no=round_no)
        plan = [t for t in tasks if t["node"] != "compile"]
        plan += [*updates, review, self.task("compile", [review["id"]])]
        self.validate(plan)
        return plan
