"""Select a capable handler and route a review outcome to the next stage."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Agent:
    """Optional fallback. Each capability may declare its own tools."""

    name: str
    handlers: Mapping[str, Callable]
    tools: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


class Supervisor:
    def __init__(
        self,
        handlers: Mapping[str, Callable],
        agents: Iterable[Agent] = (),
        tool_available: Callable[[str], bool] | None = None,
    ):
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
            resources = task.get("resources", ()) if op not in agent.tools else ()
            if callable(fn) and all(self.available(name) for name in (*resources, *tools)):
                optional = task.get("optional_tools", ()) if op not in agent.tools else ()
                return agent.name, fn, [*tools, *(t for t in optional if self.available(t))]
        raise LookupError(f"{op} 缺少可用的 Agent 或工具")

    @staticmethod
    def route(
        review: dict, sections: dict, inputs: dict, round_no: int, max_rounds: int
    ) -> tuple[str, list[str], str]:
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
