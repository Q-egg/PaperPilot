"""Apply checkpoint, cache, quota, deadline and artifact rules to every node."""
from __future__ import annotations

import asyncio
import inspect
import math
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from threading import Event
from time import monotonic, time

from research_core.common.file_utils import acquire
from research_core.common.hash_utils import digest
from research_core.config.settings import Settings
from research_core.memory import ContextOverflow
from research_core.runtime.reliability import GatewayError, execution_scope, stats
from research_core.skills.skill_selector import MODEL_AGENTS

from .checkpoint import Checkpoint
from .node_specs import node_id, validate_sections
from .state import NodeContext
from .supervisor import Supervisor
from .versioning import dependencies, fingerprint


class Stop(Exception):
    def __init__(self, status, reason, waiting=None, token=None):
        super().__init__(reason)
        self.status, self.waiting, self.token = status, waiting, token


class Superseded(Exception):
    """Another control operation invalidated this run's publication rights."""


def log(state, event, **metadata):
    state["events"].append({"event": event, "at": time(),
                            "version": state["plan_version"], **metadata})


def gaps(results: dict) -> list[str]:
    documents = [v for k, v in results.items() if k != "write"]
    documents += list(results.get("write", {}).values())
    return list(dict.fromkeys(gap for item in documents for gap in item.get("_gaps", [])))


def validate_output(op, output):
    if not isinstance(output, dict) or not output:
        raise ValueError("节点未返回有效对象")
    if not isinstance(output.get("_gaps", []), list) or any(
        not isinstance(g, str) or not g.strip() for g in output.get("_gaps", [])
    ):
        raise ValueError("缺口列表无效")
    if op == "outline":
        validate_sections(output.get("sections"))
        dependencies({}, output)
    if op in {"write", "revise"} and not (
        isinstance(output.get("text"), str) and output["text"].strip()
    ):
        raise ValueError("正文为空")
    if op == "review" and output.get("action") not in {"accept", "supplement", "revise", "pause"}:
        raise ValueError("审稿缺少操作")
    if op == "plot" and not (output.get("figures") or output.get("_gaps")):
        raise ValueError("绘图未声明图片或缺口")
    usage = output.get("_usage", {})
    for field in ("tokens", "cost", "retries", "attempts"):
        value = usage.get(field, 0)
        if not math.isfinite(value) or value < 0 or (field != "cost" and type(value) is not int):
            raise ValueError("节点用量无效")


def override(inputs, op, section):
    """An explicit user decision overrides the generator, including on resume."""
    if op == "outline" and "outline" in inputs:
        return "manual", inputs["outline"]
    if op == "search" and "evidence" in inputs:
        return "manual", inputs["evidence"]
    if op == "write" and section in inputs.get("manual", {}):
        return "manual", {"text": inputs["manual"][section], "manual": True}
    if op == "plot":
        figures = inputs.get("figures", [])
        if figures:
            files = [p["path"] if isinstance(p, dict) else p for p in figures]
            return "skipped", {"figures": figures, "_files": files}
        if not inputs.get("use_plotting", True):
            return "degraded", {"figures": [], "_gaps": ["未提供图片且已关闭绘图"]}
    return None, None


def update_results(state, task, output):
    op, section = task["node"], task["section"]
    result = state["results"]
    if op in {"write", "revise"}:
        result.setdefault("write", {})[section] = output
    else:
        result["search" if op == "supplement" else op] = output
    state["gaps"] = gaps(result)


class Executor:
    """One owner of a task's current execution epoch. All state writes are fenced."""

    def __init__(self, cp: Checkpoint, supervisor: Supervisor, state: dict, *, skills=None):
        self.skills = skills
        self.cp, self.supervisor, self.state = cp, supervisor, state
        self.settings = Settings(**state["settings"])
        self.inputs, self.epoch = state["inputs"], state["epoch"]
        self.started = monotonic()
        self.prior_time = state["budget"]["elapsed"]
        self.deadline = self.started + self.settings.timeout - self.prior_time
        if "expires_at" in self.inputs:
            self.deadline = min(self.deadline, self.started + self.inputs["expires_at"] - time())
        self.stopped = Event()
        self.reserved = 0.0

    @contextmanager
    def change(self):
        with self.cp.transaction() as state:
            if self.epoch != state["epoch"]:
                raise Superseded
            yield state
            state["budget"]["elapsed"] = self.prior_time + (monotonic() - self.started)
        self.state = state

    def account(self, state, usage=None):
        extra = state["extra"]
        if usage:
            for key in extra:
                extra[key] += usage.get(key, 0)
        current = stats(self.cp.root, self.cp.task_id, self.cp.user, self.cp.project, detailed=False)
        for key in extra:
            state["budget"][key] = current[key] + extra[key]
        for key in ("estimated", "unpriced"):
            state["budget"][key] = current.get(key, 0)

    def check(self):
        if self.stopped.is_set() or self.cp.read()["epoch"] != self.epoch:
            raise Superseded
        if monotonic() >= self.deadline:
            raise Stop("expired", "任务时间已用尽")

    def completed(self, task, output, record, event):
        """Publish one branch immediately, before the graph reaches its fan-in."""
        self.check()
        with self.change() as state:
            state["nodes"][task["id"]] = record
            update_results(state, task, output)
            if event == "node_reused":
                state["budget"]["resumed"] += 1
            elif record["status"] == "cached":
                state["budget"]["cache_hits"] += 1
            else:
                usage = output.get("_usage") if record["agent"] != "human" else None
                self.account(state, usage)
            for entry in state["plan"]:
                if entry["id"] == task["id"]:
                    entry.update(assigned=record["agent"], tools=record["tools"])
            log(state, event, node=task["id"], status=record["status"], agent=record["agent"])
        if self.settings.max_cost is not None and self.state["budget"]["cost"] > self.settings.max_cost:
            raise Stop("paused", "已用费用超出预算，请核对")

    async def invoke(self, task, handler, ctx, stop):
        slots = await self.cp.reserve(self.settings.concurrency, self.settings.per_user)
        limit = self.settings.max_cost
        estimate = task["budget"]["cost"] or 0.0
        try:
            self.check()
            if limit is not None:
                if self.state["budget"]["cost"] + self.reserved + estimate > limit:
                    raise Stop("paused", "剩余费用预算不足")
                limit = max(0.0, limit - self.state["extra"]["cost"])
            self.reserved += estimate
            try:
                with execution_scope(root=ctx.root, task_id=ctx.task_id, user_id=ctx.user,
                                     project_id=ctx.project, node=task["id"], version=ctx.receipt_version or ctx.key,
                                     max_cost=limit, deadline=ctx.deadline, cancelled=ctx.cancelled):
                    if inspect.iscoroutinefunction(handler):
                        return await handler(ctx)
                    # Contextvars propagate through to_thread. If a sync SDK ignores
                    # cancellation, hold its slot until it actually stops. Its private
                    # output directory can never replace a newer generation.
                    worker = asyncio.create_task(asyncio.to_thread(handler, ctx))
                    try:
                        value = await asyncio.shield(worker)
                    except asyncio.CancelledError:
                        stop.set()
                        retained = slots.pop_all()
                        def release(done):
                            retained.close()
                            if not done.cancelled():
                                done.exception()
                        worker.add_done_callback(release)
                        raise
                    return await value if inspect.isawaitable(value) else value
            finally:
                self.reserved -= estimate
        finally:
            slots.close()

    def _assign(self, task):
        try:
            return self.supervisor.assign(task, self.state["nodes"])
        except LookupError as exc:
            raise Stop("paused", str(exc)) from None

    async def node(self, op, results, *, section=None, round_no=0):
        self.check()
        label = node_id(op, section, round_no)
        task = next(t for t in self.state["plan"] if t["id"] == label)
        scope = results["outline"]["sections"][section] if section else None
        status, output = override(self.inputs, op, section)
        assignment = None
        # A skill may require a particular tool. Freeze the assignment once so
        # the cache key describes exactly the prompt and sources used below.
        plan = None
        uses_skills = self.skills is not None and op in MODEL_AGENTS
        if not status and (uses_skills or (op == "search" and self.inputs.get("online_search"))):
            assignment = self._assign(task)
            if uses_skills:
                plan = self.skills.for_node(op, self.inputs, results, section, assignment[2])
        version = fingerprint(self.settings, self.inputs, task, results, scope,
                              assigned_tools=assignment[2] if assignment else None, skill_plan=plan)
        key = digest([self.cp.user, self.cp.project, self.cp.task_id, label, version])
        old = self.state["nodes"].get(label, {})
        previous = self.cp.restore(old) if old.get("key") == key else None
        if previous and old["status"] in {"completed", "skipped", "manual", "cached"}:
            self.completed(task, previous, old, "node_reused")
            return previous

        cacheable = not status and self.settings.cache_ttl and op not in {"compile", "review"}
        record = {"key": key, "input_version": version, "plan_version": self.state["plan_version"],
                  "attempts": old.get("attempts", 0) + 1, "status": "running",
                  "agent": "human" if status else op, "tools": []}
        with self.change() as state:
            if old.get("artifact"):
                state["history"].append({"node": label, **old})
                if old["key"] == key and previous is None:
                    log(state, "invalid_artifact", node=label)
            state["nodes"][label] = record.copy()
            log(state, "node_started", node=label)
        receipt_version = None
        if op == "plot" and not status:
            # A skill change for one figure type must not force a paid redraw of another.
            # Only cross node versions if ALL non-skill material and settings match.
            base = fingerprint(self.settings, self.inputs, task, results, scope, skill_plan={})
            record["plot_inputs"] = base
            if previous is None and (old.get("key") == key or old.get("plot_inputs") == base):
                previous = self.cp.surviving_figures(old)
            if plan and "diagram" in plan:
                diagram_version = fingerprint(self.settings, self.inputs, task, results, scope,
                                              skill_plan={"diagram": plan["diagram"]})
                receipt_version = digest([self.cp.user, self.cp.project, self.cp.task_id, label,
                                          diagram_version])
        workdir = self.cp.attempt(key)
        deadline = min(self.deadline, monotonic() + self.settings.node_timeout)
        stop = Event()
        try:
            async with asyncio.timeout(max(0, deadline - monotonic())):
                with ExitStack() as locks:
                    if cacheable:
                        locks.enter_context(await acquire(self.cp.cache / f"{version}.lock"))
                        output = self.cp.cache_read(version, workdir, self.settings.cache_ttl, metadata=record)
                        if output is not None:
                            status, record["agent"] = "cached", "cache"
                        else:
                            with self.change() as state:
                                state["budget"]["cache_misses"] += 1
                    if output is None:
                        agent, handler, tools = assignment or self._assign(task)
                        record.update(agent=agent, tools=tools)
                        with self.change() as state:
                            state["nodes"][label].update(agent=agent, tools=tools)
                            log(state, "assigned", node=label, agent=agent, tools=tools,
                                reason="能力和工具可用" if agent == op else "选择可用替代 Agent")
                        ctx = NodeContext(
                            self.cp.task_id, self.cp.user, self.cp.project, self.cp.root,
                            workdir, op, agent, key, deepcopy(self.inputs), deepcopy(results),
                            section, scope, round_no, deadline,
                            lambda: stop.is_set() or self.stopped.is_set() or monotonic() >= deadline,
                            previous, getattr(self.cp, "stores", None), frozenset(tools), receipt_version=receipt_version, skill_plan=plan,
                        )
                        try:
                            output = await self.invoke(task, handler, ctx, stop)
                            if ctx.skill_usage:
                                record["skills"] = ctx.skill_usage
                        except GatewayError as exc:
                            if op in {"plot", "search"} and exc.code in {
                                "timeout", "unavailable", "throttled", "circuit_open"
                            }:
                                output = {"_gaps": [f"{op} 服务不可用，需补做 ({exc.code})"]}
                                if op == "plot":
                                    output["figures"] = []
                                else:
                                    output["citations"] = {}
                            else:
                                record.update(error=exc.code, retry_after=exc.retry_after)
                                raise Stop("paused", str(exc)) from None
                    if monotonic() >= deadline:
                        raise TimeoutError
                    validate_output(op, output)
                    record.update(self.cp.publish(workdir, output))
                    record["status"] = "degraded" if output.get("_gaps") else status or "completed"
                    self.completed(task, output, record, "node_completed")
                    if cacheable and record["status"] == "completed":
                        self.cp.cache_write(version, record, self.settings.cache_ttl)
                    return output
        except Superseded:
            raise
        except (Exception, asyncio.CancelledError) as exc:
            stop.set()
            if isinstance(exc, asyncio.CancelledError):
                raise
            if isinstance(exc, Stop):
                problem = exc
            elif isinstance(exc, ContextOverflow):
                problem = Stop("paused", f"{op} 关键内容需 {exc.required} Token，预算为 {exc.budget}，请调整。")
            elif isinstance(exc, TimeoutError):
                problem = Stop("expired" if monotonic() >= self.deadline else "paused",
                               f"{op} 执行超时")
            else:
                problem = Stop("draft" if op == "compile" else "failed",
                               f"{op} 执行失败 ({type(exc).__name__})")
            with self.change() as state:
                if state["nodes"][label]["status"] == "running":
                    record.update(status="failed", reason=str(problem), workdir=str(workdir))
                    state["nodes"][label] = record
                self.account(state)
                log(state, "node_failed", node=label, reason=str(problem))
            raise problem from exc
