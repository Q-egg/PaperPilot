"""LangGraph writing workflow. See docs/workflow.md for the public contract."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from dataclasses import asdict
import json
from pathlib import Path
from time import monotonic, time
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .checkpoint import Checkpoint, acquire, digest, encode, try_lock
from .execution import Executor, NodeContext, Stop, Superseded, gaps, log
from .planning import Agent, Planner, Settings, Supervisor
from .reliability import record_outcome
from .versions import dependencies, impact, material, merge, validate_inputs

__all__ = ["Agent", "NodeContext", "Planner", "Settings", "Supervisor", "Workflow"]


class _State(TypedDict, total=False):
    outline_data: dict
    shared_outline: dict
    evidence: dict
    figures: dict
    sections: dict
    assessment: dict
    route: str
    affected: list[str]
    reason: str
    round_no: int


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


class _Graph(Executor):
    def gate(self, point, payload):
        if point not in self.settings.approvals:
            return
        token = digest([point, payload])
        if token not in self.state["approved"].get(point, []):
            raise Stop("waiting", "等待人工审批", point, token)

    async def plan(self, state):
        self.check()
        planner = Planner(self.settings)
        missing = planner.missing(self.inputs)
        if missing:
            raise Stop("paused", "缺少必要材料 " + ", ".join(missing))
        for item in self.inputs.get("figures", []):
            path = item.get("path") if isinstance(item, dict) else item
            if (not path or not Path(path).is_absolute() or not Path(path).is_file()
                    or not Path(path).stat().st_size):
                raise Stop("paused", "请补充有效的配图文件")
        self.gate("plan", {k: v for k, v in self.inputs.items()
                           if k not in ("manual", "outline", "evidence", "evidence_approvals",
                                        "library_version", "expires_at")})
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
        sections = await _parallel({key: self.node("write", _results(state), section=key)
                                    for key in state["outline_data"]["sections"]})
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
        if gaps(_results(state)) or (route == "compile" and assessment.get("_gaps")):
            route, reason = "human", "缺口尚未补齐，已保存草稿"
        if route in ("supplement", "revise"):
            round_no += 1
            with self.change() as saved:
                saved["plan"] = Planner(self.settings).extend(saved["plan"], route, targets, round_no)
                saved["budget"]["rounds"] = max(saved["budget"]["rounds"], round_no)
                log(saved, "plan_extended", action=route, sections=targets, reason=reason, round=round_no)
        return {"assessment": assessment, "route": route, "affected": targets,
                "reason": reason, "round_no": round_no}

    async def supplement(self, state):
        data = await self.node("supplement", _results(state, request=True), round_no=state["round_no"])
        if not data.get("_gaps"):
            self.gate("evidence", material(data))
        return {"evidence": data}

    async def revise(self, state):
        replacements = await _parallel({
            key: self.node("revise", _results(state, request=True),
                           section=key, round_no=state["round_no"])
            for key in state["affected"]
        })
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
        self.gate("final", [material(data["search"]), material(data["plot"]),
                            [(k, material(v)) for k, v in data["write"].items()],
                            material(data["review"])])
        pdf = await self.node("compile", data)
        if pdf.get("_gaps"):
            raise Stop("draft", "编译尚未完成，已保存草稿")
        return {}

    def build(self):
        graph = StateGraph(_State)
        for name in ("plan", "outline", "search", "plot", "write", "review",
                     "supplement", "revise", "human", "compile"):
            graph.add_node(name, getattr(self, name))
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "outline")
        graph.add_edge("outline", "search")
        graph.add_edge("outline", "plot")
        graph.add_edge(["search", "plot"], "write")
        graph.add_edge("write", "review")
        graph.add_conditional_edges("review", lambda state: state["route"],
                                    ["supplement", "revise", "human", "compile"])
        graph.add_edge("supplement", "review")
        graph.add_edge("revise", "review")
        graph.add_edge("compile", END)
        graph.add_edge("human", END)
        return graph.compile()

    async def run(self):
        self.check()
        graph = self.build()
        worker = asyncio.create_task(graph.ainvoke(
            {"round_no": 0}, {"recursion_limit": 16 + 3 * self.settings.max_rounds}
        ))
        checkpoint_at = monotonic() + 1
        try:
            while not worker.done():
                await asyncio.wait([worker], timeout=min(.05, max(0, self.deadline - monotonic())))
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


def _initial(cp, inputs, settings):
    return {
        "task_id": cp.task_id, "user": cp.user, "project": cp.project, "plan_version": 1,
        "epoch": 0, "inputs": inputs, "settings": asdict(settings), "status": "paused",
        "approvals": [], "approved": {}, "events": [], "nodes": {}, "results": {},
        "waiting": None, "reason": "", "gaps": [], "history": [], "plan": [],
        "budget": {"tokens": 0, "cost": 0., "retries": 0, "attempts": 0, "elapsed": 0.,
                   "rounds": 0, "cache_hits": 0, "cache_misses": 0, "resumed": 0},
        "extra": {"tokens": 0, "cost": 0., "retries": 0, "attempts": 0},
    }


def _end(state, status, reason, *, waiting=None, token=None):
    state.update(status=status, reason=reason, waiting=waiting, pending_token=token)
    for item in state["nodes"].values():
        if item["status"] == "running":
            item["status"] = status if status in ("expired", "cancelled") else "interrupted"
    log(state, "workflow_status", status=status, reason=reason, waiting=waiting)


def _replace(state, inputs, note):
    change = impact(state, inputs)
    if change["diff"]:
        state["plan_version"] += 1
        state["inputs"] = inputs
        # Tokens hash actual reviewed content. Re-approval is necessary if a prior
        # draft is explicitly restored after another version was approved.
        if "outline" in change["nodes"]:
            state["approved"].clear()
        elif "search" in change["nodes"]:
            state["approved"].pop("evidence", None)
        if "compile" in change["nodes"]:
            state["approved"].pop("final", None)
            state["results"].pop("compile", None)
        log(state, "plan_updated", nodes=change["nodes"], diff=change["diff"], note=note)
    return change["diff"]


class Workflow:
    def __init__(self, root, handlers, settings: Settings | None = None, *,
                 agents=(), tool_available=None, publication_guard=None, checkpoint_factory=Checkpoint):
        self.root = Path(root).resolve()
        self.checkpoint = checkpoint_factory
        self.publication_guard = publication_guard
        self.settings = settings or Settings()
        self.supervisor = Supervisor(handlers, agents, tool_available)

    def status(self, task_id, *, user="local", project="default"):
        return self.checkpoint(self.root, user, project, task_id).read()

    def preview(self, task_id, changes, *, user="local", project="default"):
        state = self.status(task_id, user=user, project=project)
        return {**impact(state, merge(state["inputs"], changes)), "plan_version": state["plan_version"]}

    def decide(self, task_id, decision, changes=None, note="", *, user="local", project="default",
               expected_version=None):
        cp = self.checkpoint(self.root, user, project, task_id)
        with cp.transaction() as state:
            if not state:
                raise FileNotFoundError(task_id)
            if expected_version is not None and state["plan_version"] != expected_version:
                raise ValueError("计划已更新，请重新预览")
            if state["status"] in ("cancelled", "expired"):
                raise ValueError("任务已终止")
            if decision not in {"approve", "reject", "edit", "pause", "cancel"}:
                raise ValueError("未知审批操作")
            if changes and decision not in {"edit", "approve"}:
                raise ValueError("当前操作不接受输入变更")
            point = state["waiting"]
            before = state["plan_version"]
            if decision == "approve":
                if not point:
                    raise ValueError("没有待审批的节点")
                if set(changes or {}) - {"evidence_approvals"}:
                    raise ValueError("请先使用 edit 提交变更并重新核准")
                state["approved"].setdefault(point, []).append(state["pending_token"])
            if decision == "edit" and not changes:
                raise ValueError("请提供要修改的字段")
            diff = _replace(state, merge(state["inputs"], changes), note) if changes else {}
            state["approvals"].append({
                "decision": decision, "point": point, "note": note, "at": time(), "actor": user,
                "before": before, "version": state["plan_version"], "diff": diff,
            })
            state["epoch"] += 1
            status = {"reject": "rejected", "cancel": "cancelled"}.get(decision, "paused")
            _end(state, status, note or decision)
        # The active runner reports after its worker tasks finish cancellation.
        # If no runner owns the task (including after SIGKILL), record it here.
        lease = try_lock(cp.runner)
        if lease is not None:
            with lease:
                if cp.read()["epoch"] == state["epoch"]:
                    record_outcome(cp.root, task_id, user, project, status=status, elapsed=0)
        return state

    def cancel(self, task_id, *, user="local", project="default", expected_version=None):
        return self.decide(task_id, "cancel", user=user, project=project, expected_version=expected_version)

    def _start(self, cp, inputs):
        with cp.transaction() as state:
            if state and state["status"] in {"cancelled", "expired"}:
                return None
            if inputs is not None:
                inputs = json.loads(encode(inputs))
                validate_inputs(inputs)
            if not state:
                if inputs is None:
                    raise FileNotFoundError(cp.task_id)
                state.update(_initial(cp, inputs, self.settings))
            elif inputs is not None and inputs != state["inputs"]:
                _replace(state, inputs, "更新输入")
            elif state["status"] in {"waiting", "rejected"}:
                if state["inputs"].get("expires_at", float("inf")) <= time():
                    _end(state, "expired", "任务已过期")
                    record_outcome(cp.root, cp.task_id, cp.user, cp.project, status="expired", elapsed=0)
                return None
            state["epoch"] += 1
            settings = Settings(**state["settings"])
            state.update(status="running", waiting=None, pending_token=None, reason="", results={}, gaps=[],
                         plan=Planner(settings).build(state["inputs"]))
            log(state, "workflow_started", epoch=state["epoch"])
        return _Graph(cp, self.supervisor, state)

    @staticmethod
    def _interrupted(cp, execution):
        # Only the final accounting is shared across execution epochs. Never
        # republish the superseded graph's node data or its prior plan.
        with cp.transaction() as state:
            execution.account(state)
            state["budget"]["elapsed"] = execution.prior_time + (monotonic() - execution.started)
        record_outcome(cp.root, cp.task_id, cp.user, cp.project, status=state["status"],
                       elapsed=monotonic() - execution.started)
        return state

    async def run(self, task_id, inputs=None, *, user="local", project="default"):
        cp = self.checkpoint(self.root, user, project, task_id)
        lease = try_lock(cp.runner)
        joining = lease is None and (not cp.exists() or cp.read()["status"] == "running")
        with lease or await acquire(cp.runner):
            if joining and cp.exists():
                # Concurrent requests join the existing run, even when its outcome
                # was a draft or failure. Only an explicit later resume may retry.
                prior = cp.read()
                if inputs is not None and prior["inputs"] != json.loads(encode(inputs)):
                    raise ValueError("同名任务正在使用其他输入，请预览并编辑计划")
                if prior["status"] != "running":
                    return prior
            execution = self._start(cp, inputs)
            if execution is None:
                return cp.read()
            cancelled = False
            try:
                await execution.run()
                result = Stop("completed", "")
            except Superseded:
                return self._interrupted(cp, execution)
            except Stop as stop:
                result = stop
            except asyncio.CancelledError:
                result = Stop("paused", "执行器已中断，可续跑")
                cancelled = True
            except Exception as exc:
                result = Stop("failed", f"工作流中断 ({type(exc).__name__})")
            try:
                guard = (self.publication_guard(execution.inputs.get("memory_version"))
                         if self.publication_guard and result.status == "completed" else nullcontext(True))
                with guard as current, execution.change() as state:
                    if not current:
                        reason = "执行期间项目记忆已变化，请按最新版本续跑。"
                        state["results"].pop("compile", None)
                        state["gaps"].append(reason)
                        result = Stop("draft", reason)
                    execution.account(state)
                    _end(state, result.status, str(result), waiting=result.waiting, token=result.token)
            except Superseded:
                return self._interrupted(cp, execution)
            record_outcome(cp.root, task_id, user, project, status=result.status,
                           elapsed=monotonic() - execution.started)
            if cancelled:
                raise asyncio.CancelledError
            return cp.read()
