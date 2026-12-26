"""Describe one acyclic writing pass and extend it with targeted repair work."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
import math

GATES = ("plan", "outline", "evidence", "final")
# Each skill declares the tools normally required and a checkable output contract.
SKILLS = {
    "outline": (("model",), "non-empty section map"),
    "search": (("paper_search",), "candidate evidence or explicit gap"),
    "plot": (("analyze_experiment",), "verified figures or explicit gap"),
    "write": (("model",), "non-empty section text"),
    "review": (("fact_check",), "accept, supplement, revise or pause"),
    "supplement": (("paper_search",), "merged evidence for affected claims"),
    "revise": (("fact_check",), "revised section text"),
    "compile": (("latex",), "validated delivery files"),
}


@dataclass(frozen=True)
class Settings:
    max_rounds: int = 3
    timeout: float = 3600
    node_timeout: float = 600
    max_cost: float | None = None
    approvals: tuple[str, ...] = ()
    concurrency: int = 4
    per_user: int = 2
    cache_ttl: float = 86400
    model: str = "default"
    prompt_version: str = "1"
    data_version: str = "1"
    estimates: dict[str, float] = field(default_factory=dict)

    def __post_init__(self):
        for name in ("max_rounds", "concurrency", "per_user"):
            n = getattr(self, name)
            if type(n) is not int or n < (0 if name == "max_rounds" else 1):
                raise ValueError(f"invalid {name}")
        for name in ("timeout", "node_timeout", "cache_ttl", "max_cost"):
            n = getattr(self, name)
            if name == "max_cost" and n is None:
                continue
            if not math.isfinite(n) or n < 0 or (name.endswith("timeout") and not n):
                raise ValueError(f"invalid {name}")
        if set(self.approvals) - set(GATES):
            raise ValueError("unsupported approval point")
        if set(self.estimates) - SKILLS.keys() or any(
            not math.isfinite(n) or n < 0 for n in self.estimates.values()
        ):
            raise ValueError("invalid per-node cost estimates")


def node_id(op: str, section: str | None = None, round_no: int = 0) -> str:
    return op + (f":{round_no}" if round_no else "") + (f":{section}" if section else "")


def validate_sections(sections: dict) -> None:
    if not isinstance(sections, dict) or not sections:
        raise ValueError("至少需要一个章节")
    for name, text in sections.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(text, str):
            raise ValueError("章节标识与研究范围必须为字符串")


class Planner:
    def __init__(self, settings: Settings):
        self.settings = settings

    def task(self, op, deps=(), *, section=None, round_no=0, skip=False):
        tools, check = SKILLS[op]
        return {
            "id": node_id(op, section, round_no), "node": op,
            "requires": list(deps), "section": section, "round": round_no,
            "tools": [] if skip else list(tools),
            "budget": {"seconds": self.settings.node_timeout,
                       "cost": 0 if skip else self.settings.estimates.get(op)},
            "done_when": check, "assigned": None,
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
        return [k for k in ("goal", "experimental_log")
                if not isinstance(inputs.get(k), str) or not inputs[k].strip()]

    def build(self, inputs: dict, sections: dict | None = None) -> list[dict]:
        """Before the outline is known one placeholder represents the writing stage."""
        if sections is not None:
            validate_sections(sections)
        writers = [self.task("write", ("search", "plot"), section=name,
                             skip=name in inputs.get("manual", {}))
                   for name in (sections or [None])]
        tasks = [
            self.task("outline", skip="outline" in inputs),
            self.task("search", ["outline"], skip="evidence" in inputs),
            self.task("plot", ["outline"], skip=bool(inputs.get("figures"))
                      or not inputs.get("use_plotting", True)),
            *writers,
            self.task("review", [writer["id"] for writer in writers]),
            self.task("compile", ["review"]),
        ]
        tasks[0]["objective"] = inputs.get("goal", "")
        if sections is not None:
            for writer in writers:
                writer["scope"] = sections[writer["section"]]
        self.validate(tasks)
        return tasks

    def extend(self, tasks: list[dict], action: str, sections: list[str],
               round_no: int) -> list[dict]:
        """Add a new generation of nodes instead of a cycle in an existing pass."""
        previous = node_id("review", round_no=round_no - 1)
        updates = [self.task(action, [previous], section=section, round_no=round_no)
                   for section in (sections if action == "revise" else [None])]
        review = self.task("review", [u["id"] for u in updates], round_no=round_no)
        plan = [t for t in tasks if t["node"] != "compile"]
        plan += [*updates, review, self.task("compile", [review["id"]])]
        self.validate(plan)
        return plan


@dataclass(frozen=True)
class Agent:
    """Optional fallback. Each capability may declare its own tools."""
    name: str
    handlers: Mapping[str, Callable]
    tools: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


class Supervisor:
    def __init__(self, handlers: Mapping[str, Callable], agents: Iterable[Agent] = (),
                 tool_available: Callable[[str], bool] | None = None):
        self.agents = [Agent(op, {op: fn}) for op, fn in handlers.items()] + list(agents)
        self.available = tool_available or (lambda tool: True)

    def assign(self, task: dict, states: dict) -> tuple[str, Callable, list[str]]:
        ready = {"completed", "skipped", "manual", "cached", "degraded"}
        if any(states.get(key, {}).get("status") not in ready for key in task["requires"]):
            raise ValueError("任务前置条件尚未满足")
        op = task["node"]
        for agent in self.agents:
            fn = agent.handlers.get(op)
            tools = agent.tools.get(op, task["tools"])
            if callable(fn) and all(self.available(tool) for tool in tools):
                return agent.name, fn, list(tools)
        raise LookupError(f"{op} 缺少可用的 Agent 或工具")

    @staticmethod
    def route(review: dict, sections: dict, inputs: dict, round_no: int,
              max_rounds: int) -> tuple[str, list[str], str]:
        action = review.get("action")
        reason = str(review.get("reason") or "")
        if action == "accept":
            return "compile", [], ""
        if action == "pause":
            return "human", [], reason or "审稿请求人工核对"
        if action not in {"supplement", "revise"}:
            raise ValueError("审稿节点返回了未知操作")
        if round_no >= max_rounds:
            return "human", [], "达到自动修订上限，请人工核对"
        targets = review.get("sections", [])
        if not isinstance(targets, list) or any(
            not isinstance(name, str) or name not in sections for name in targets
        ):
            raise ValueError("审稿目标章节无效")
        targets = list(dict.fromkeys(targets))
        if action == "revise":
            if not targets:
                raise ValueError("局部修订需要指定章节")
            if set(targets).intersection(inputs.get("manual", {})):
                return "human", targets, "待修改章节包含受保护的人工正文"
        return action, targets, reason or ("证据不足" if action == "supplement" else "需要局部修订")
