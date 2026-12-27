"""Topology and execution of one resumable pass through a writing task."""

from __future__ import annotations

import asyncio
from pathlib import Path
from time import monotonic

from langgraph.graph import END, START, StateGraph

from research_core.common.hash_utils import digest
from .approval import require_approval
from .executor import Executor, Stop, gaps, log
from .planner import Planner
from .state import GraphState
from .versioning import dependencies, material


def _results(state, *, request=False):
    data = {"outline": state["outline_data"], "search": state["evidence"], "plot": state["figures"]}
    if "sections" in state:
        data["write"] = state["sections"]
    if request:
        data["review"] = state["assessment"]
    return data


async def _parallel(jobs):
    """Cancel outstanding siblings on errors, retaining already committed outputs."""
    pending = {name: asyncio.create_task(job) for name, job in jobs.items()}
    try:
        values = await asyncio.gather(*pending.values())
        return dict(zip(pending, values))
    finally:
        for item in pending.values():
            if not item.done():
                item.cancel()
        await asyncio.gather(*pending.values(), return_exceptions=True)


class WritingGraph(Executor):
    def gate(self, point, payload):
        require_approval(self.settings, self.state, point, payload)

    async def plan(self, state):
        self.check()
        planner = Planner(self.settings)
        missing = planner.missing(self.inputs)
        if missing:
            raise Stop("paused", "缺少必要材料 " + ", ".join(missing))
        for item in self.inputs.get("figures", []):
            path = item.get("path") if isinstance(item, dict) else item
            if (
                not path
                or not Path(path).is_absolute()
                or not Path(path).is_file()
                or not Path(path).stat().st_size
            ):
                raise Stop("paused", "请补充有效的配图文件")
        self.gate(
            "plan",
            {
                k: v
                for k, v in self.inputs.items()
                if k
                not in (
                    "manual",
                    "outline",
                    "evidence",
                    "evidence_approvals",
                    "library_version",
                    "expires_at",
                )
            },
        )
        return {"round_no": 0}

    async def outline(self, state):
        raw = await self.node("outline", {})
        scopes = {**raw["sections"], **self.inputs.get("sections", {})}
        if set(self.inputs.get("manual", {})) - scopes.keys():
            raise Stop("paused", "人工正文对应章节已变更，请确认映射")
        outline = {**raw, "sections": scopes}
        with self.change() as saved:
            tasks = Planner(self.settings).build(self.inputs, scopes)
            tasks[0] = saved["plan"][0]
            mapping = dependencies(self.inputs, outline)
            for task in tasks:
                if task["node"] == "write":
                    task["requires"] = ["outline", *mapping.get(task["section"], ["search", "plot"])]
            Planner.validate(tasks)
            saved["plan"] = tasks
            saved["results"]["outline"] = outline
        self.gate("outline", material(outline))
        # The first search and plot are shared work based on the original outline.
        # A chapter-only edit is checked by review and may request targeted evidence.
        return {"outline_data": outline, "shared_outline": raw}

    async def search(self, state):
        data = {"outline": state["shared_outline"]}
        return {"evidence": await self.node("search", data)}

    async def plot(self, state):
        data = {"outline": state["shared_outline"]}
        return {"figures": await self.node("plot", data)}

    async def write(self, state):
        if not state["evidence"].get("_gaps"):
            self.gate("evidence", material(state["evidence"]))
        sections = await _parallel(
            {
                key: self.node("write", _results(state), section=key)
                for key in state["outline_data"]["sections"]
            }
        )
        # Concurrent completions may arrive in a different order than the outline.
        with self.change() as saved:
            saved["results"]["write"] = sections
        return {"sections": sections}

    async def review(self, state):
        round_no = state["round_no"]
        assessment = await self.node("review", _results(state), round_no=round_no)
        route, targets, reason = self.supervisor.route(
            assessment, state["sections"], self.inputs, round_no, self.settings.max_rounds
        )
        attempts = dict(state.get("revision_attempts", {}))
        if assessment["action"] == "revise":
            for key in assessment.get("sections", []):
                if key not in state["sections"]:
                    continue
                content = " ".join(state["sections"][key]["text"].split())
                issues = sorted((str(i.get("type")), str(i.get("paragraph")), str(i.get("reason", "")))
                                for i in assessment.get("issues", []) if i.get("section") == key)
                signature = digest([key, content, issues])
                if signature in attempts:
                    route, reason = "human", f"{key} 章节正文和待修问题未变化，已停止重复修订，请人工核对。"
                    break
                attempts[signature] = round_no
        if gaps(_results(state)) or (route == "compile" and assessment.get("_gaps")):
            route, reason = "human", "缺口尚未补齐，已保存草稿"
        if route in ("supplement", "revise"):
            round_no += 1
            with self.change() as saved:
                saved["plan"] = Planner(self.settings).extend(saved["plan"], route, targets, round_no)
                saved["budget"]["rounds"] = max(saved["budget"]["rounds"], round_no)
                log(saved, "plan_extended", action=route, sections=targets, reason=reason, round=round_no)
        return {
            "assessment": assessment,
            "revision_attempts": attempts,
            "route": route,
            "affected": targets,
            "reason": reason,
            "round_no": round_no,
        }

    async def supplement(self, state):
        data = await self.node("supplement", _results(state, request=True), round_no=state["round_no"])
        if not data.get("_gaps"):
            self.gate("evidence", material(data))
        return {"evidence": data}

    async def revise(self, state):
        replacements = await _parallel(
            {
                key: self.node(
                    "revise", _results(state, request=True), section=key, round_no=state["round_no"]
                )
                for key in state["affected"]
            }
        )
        unresolved = any(item.get("source") != "review" and item.get("section") in replacements
                         for item in state["assessment"].get("issues", []))
        if unresolved and all(value["text"] == state["sections"][key]["text"]
                              for key, value in replacements.items()):
            # A deterministic failure on identical material does not need another paid review.
            raise Stop("paused", "修订未改变正文，原核验问题仍在，已停止重复修订，请人工核对。")
        return {"sections": {**state["sections"], **replacements}}

    async def human(self, state):
        raise Stop("draft" if self.state["gaps"] else "paused", state["reason"])

    async def compile(self, state):
        data = _results(state, request=True)
        if gaps(data) or state["assessment"]["action"] != "accept":
            raise Stop("draft", "缺少定稿依据，已保存草稿")
        audit = data["review"].get("audit")
        if audit is not None and (not audit or any(item.get("supported") is not True for item in audit)):
            with self.change() as saved:
                saved["gaps"].append("缺少核验通过的正文引用，需人工复核")
            raise Stop("draft", "引用尚未全部核验，已保存草稿")
        if data["review"].get("issues"):
            raise Stop("paused", "仍有待处理的审稿问题，请核对后继续")
        self.gate(
            "final",
            [
                material(data["search"]),
                material(data["plot"]),
                [(k, material(v)) for k, v in data["write"].items()],
                material(data["review"]),
            ],
        )
        pdf = await self.node("compile", data)
        if pdf.get("_gaps"):
            raise Stop("draft", "编译尚未完成，已保存草稿")
        return {}

    def build(self):
        graph = StateGraph(GraphState)
        for name in (
            "plan",
            "outline",
            "search",
            "plot",
            "write",
            "review",
            "supplement",
            "revise",
            "human",
            "compile",
        ):
            graph.add_node(name, getattr(self, name))
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "outline")
        graph.add_edge("outline", "search")
        graph.add_edge("outline", "plot")
        graph.add_edge(["search", "plot"], "write")
        graph.add_edge("write", "review")
        graph.add_conditional_edges(
            "review", lambda state: state["route"], ["supplement", "revise", "human", "compile"]
        )
        graph.add_edge("supplement", "review")
        graph.add_edge("revise", "review")
        graph.add_edge("compile", END)
        graph.add_edge("human", END)
        return graph.compile()

    async def run(self):
        self.check()
        graph = self.build()
        worker = asyncio.create_task(
            graph.ainvoke({"round_no": 0}, {"recursion_limit": 16 + 3 * self.settings.max_rounds})
        )
        checkpoint_at = monotonic() + 1
        try:
            while not worker.done():
                await asyncio.wait([worker], timeout=min(0.05, max(0, self.deadline - monotonic())))
                self.check()
                if monotonic() >= checkpoint_at:
                    with self.change() as saved:
                        self.account(saved)
                    checkpoint_at = monotonic() + 1
            await worker
        finally:
            self.stopped.set()
            if not worker.done():
                worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
