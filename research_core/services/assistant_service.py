"""Natural-language front door for PaperPilot. Planning has no tool permissions."""
import asyncio
import json
from dataclasses import asdict
from pathlib import Path
from time import monotonic
from uuid import uuid4

from research_core.agents.fact_check_agent import FactCheckAgent
from research_core.common.file_utils import acquire, atomic_json
from research_core.common.hash_utils import checksum, digest
from research_core.manuscript.quality import author_rules
from research_core.mcp.context import ToolContext
from research_core.mcp.mcp_client import MCPClient
from research_core.mcp.mcp_server import MCPServer
from research_core.mcp.permissions import LOCAL_SEARCH
from research_core.memory.short_term_memory import SessionMemory
from research_core.runtime.reliability import GatewayError, execution_scope, stats
from research_core.skills import SkillScene
from research_core.workflow.state import NodeContext, effective_sections


class ResearchAssistant:
    def __init__(self, project, thread):
        self.project = project
        self.thread = thread
        self.sessions = project.stores.sessions if project.stores else SessionMemory(project.root, **project.owner)

    def history(self):
        return self.sessions.read(self.thread)[1]

    def clear(self):
        self.sessions.clear(self.thread)

    def _scope(self, request, node, deadline):
        p = self.project
        return execution_scope(p.root, request, p.owner["user"], p.owner["project"],
                               node, deadline=deadline, max_cost=p.settings.max_cost)

    def preview(self, text, *, use_model=True):
        """Return a saved proposal. No document, library or long-term memory edits."""
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise ValueError("每条请求需包含 1 至 2000 个字符。")
        text = text.strip()
        version, recent = self.sessions.read(self.thread)
        p = self.project
        model = p.settings.model if use_model else None
        request = "intake-" + uuid4().hex
        end = monotonic() + min(p.settings.timeout, 90)
        skill_usage = {}

        def guidance(operation, intent=None):
            scene = SkillScene(intent=intent, has_history=bool(recent))
            selected = p.agents.skills.select(operation, scene=scene)
            extra, usage = selected.render(count=p.memory.count, budget=1536)
            if selected.skills:
                skill_usage[operation] = usage
            return extra

        with p.memory.snapshot() as memory_version:
            with self._scope(request, "intent", min(end, monotonic() + 35)):
                decision = p.agents.intent.identify(text, recent, model=model,
                    instructions=guidance("intent") if model else "")
            blocked = decision.reason in {"authentication", "budget", "forbidden", "invalid_request"}
            timed_out = monotonic() >= end
            with self._scope(request, "rewrite", None if timed_out else end):
                rewrite_model = None if blocked or timed_out or decision.intent == "clarify" else model
                rewrite = p.agents.rewrite.rewrite(
                    text, decision, recent, model=rewrite_model,
                    instructions=guidance("rewrite", decision.intent) if rewrite_model else "",
                )
            if timed_out and rewrite["rewrite_source"] == "template":
                rewrite["rewrite_reason"] = "deadline"
            if blocked and rewrite["rewrite_source"] == "template":
                rewrite["rewrite_reason"] = decision.reason
            turn = dict(original=text, request_id=request, memory_version=memory_version,
                        model=model or "", **asdict(decision), **rewrite)
            if skill_usage:
                turn["skills"] = skill_usage
            turn["usage"] = stats(p.root, request, *p.owner.values(), detailed=False)
            with p.memory.publication(memory_version) as current:
                if not current:
                    raise ValueError("项目记忆已更新，请重新解析。")
        saved = self.sessions.append(self.thread, turn, expected_version=version)
        return dict(turn, version=saved)

    def latest(self, version):
        current, history = self.sessions.read(self.thread)
        if not history or current != version:
            raise ValueError("预览已过期或会话发生变化，请重新解析。")
        proposal = history[-1]
        if self.project.versions()["memory_version"] != proposal["memory_version"]:
            raise ValueError("长期记忆已变化，请重新解析。")
        return proposal

    @staticmethod
    def instruction(turn):
        goal = turn["prompt"]
        if turn["original"] not in goal:
            goal += "\n用户原始要求（冲突时以此为准）\n" + turn["original"]
        return goal

    def stage_section(self, version, task, expected_version):
        turn = self.latest(version)
        if turn["intent"] != "section" or not task or expected_version is None:
            raise ValueError("请指定待修改任务和计划版本。")
        p, section = self.project, turn["section"]
        state = p.status(task)
        if section in state["inputs"].get("manual", {}):
            raise ValueError("该章受人工保护，请先在修改计划中确认解除保护。")
        old = state["results"].get("write", {}).get(section, {}).get("text")
        if not old or state["status"] in {"running", "expired", "cancelled"}:
            raise ValueError("请先选择有正文且已停止的可编辑任务。")
        if p.trace(task)["pending_writes"]:
            raise ValueError("该任务有待核实的写入，请先核对回执。")
        change = {"sections": {section: self.instruction(turn) + "\n待修订原文\n" + old}}
        return p.decide(task, "edit", change, note="确认单章修订", expected_version=expected_version)

    async def _find_passages(self, turn, query):
        # Single-turn search is project-local, even if a separate paper task opted into discovery.
        p = self.project
        tools = MCPClient(MCPServer(ToolContext("assistant", library=p.library)))
        with self._scope(turn["request_id"], "search", monotonic() + p.settings.node_timeout):
            data = await tools.request(LOCAL_SEARCH, query=query, limit=5, rounds=1, view="passages")
        return data["hits"]

    async def execute(self, version, *, task=None, log="", language="zh", expected_version=None):
        """Explicit user dispatch. Never trust an LLM-supplied task, path, tool name or approval."""
        turn = self.latest(version)
        intent = turn["intent"]
        p = self.project
        if intent == "clarify":
            raise ValueError(turn["question"])
        if intent == "search":
            query = " ".join(turn["keywords"]) or turn["original"]
            return {"hits": await self._find_passages(turn, query), "query": query}
        if intent == "verify":
            if task:
                state = p.status(task)
                results = state["results"]
                sections = effective_sections(state)
                if not sections:
                    raise ValueError("指定任务还没有正文。")
                citations = results.get("search", {}).get("citations", {})
                log = state["inputs"]["experimental_log"]
                figures = results.get("plot", {}).get("figures", [])
                approvals = state["inputs"].get("evidence_approvals", [])
                audit = p.library.audit(sections, citations, approvals=approvals)
                return {"audit": audit,
                        "issues": FactCheckAgent(p.library, approvals=approvals).review(
                            sections, log, citations=citations, figures=figures, audit=audit,
                            constraints=author_rules(state["inputs"]),
                            title=results.get("outline", {}).get("title", ""))}
            hits = await self._find_passages(turn, " ".join(turn["keywords"]) or turn["original"])
            return {"candidates": hits, "status": "needs_review",
                    "notice": "候选证据需人工确认。指定已有任务可逐句核查引文与数值。"}
        # Original constraints remain authoritative even when an accepted rephrasing is incomplete.
        if intent == "section":
            self.stage_section(version, task, expected_version)
            return await p.run(task)
        if not log.strip():
            raise ValueError("请补充实验记录。")
        inputs = p.inputs(self.instruction(turn), log, language=language)
        if intent == "paper":
            name = task or "paper-" + turn["request_id"].removeprefix("intake-")
            if any(t["task_id"] == name for t in p.tasks()):
                raise ValueError("任务标识已使用，请更换或续跑。")
            return await p.run(name, inputs)
        if intent != "plot":
            raise ValueError("未授权的操作。")
        try:
            return await self._plot(turn, inputs, version)
        except TimeoutError:
            raise GatewayError("timeout") from None

    async def _plot(self, turn, inputs, version):
        """Serialize duplicate dispatches of the same accepted preview across processes."""
        p = self.project
        key = digest([turn["request_id"], version, inputs["experimental_log"], inputs["language"],
                      inputs["model"], turn["memory_version"], p.settings.prompt_version,
                      inputs.get("skill_versions", {}).get("plot")])
        directory = Path(p.root) / "charts" / digest(p.owner) / key
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        receipt = directory / "dispatch.json"
        async with asyncio.timeout(min(p.settings.node_timeout, p.settings.timeout)):
            with await acquire(directory / "dispatch.lock"):
                # Revalidate after waiting for a concurrent owner, including on cache hits.
                self.latest(version)
                if receipt.exists():
                    saved = json.loads(receipt.read_bytes())
                    data = saved.get("result")
                    if data is None:
                        raise ValueError("上次绘图中断，请核对调用记录后重新生成预览。")
                    if any(not Path(f["path"]).is_file() or checksum(Path(f["path"])) != f["sha256"]
                           for f in data.get("figures", [])):
                        raise ValueError("绘图结果已变更，请重新生成预览。")
                    return data
                # A crash after a paid call must not silently resubmit it.
                atomic_json(receipt, {"status": "running"})
                result = await self._render_plot(turn, inputs, directory)
                atomic_json(receipt, {"result": result})
                return result

    async def _render_plot(self, turn, inputs, directory):
        p = self.project
        name = turn["request_id"]
        until = monotonic() + min(p.settings.node_timeout, p.settings.timeout)
        # Only local numeric charts here. No model-chosen paths or remote illustration orders.
        plan = {"figure_id": "experiment", "plot_type": "plot", "objective": inputs["goal"],
                "data_source": "experimental_log.md", "aspect_ratio": "16:9"}
        with p.memory.snapshot() as version, self._scope(name, "plot", until):
            if version != turn["memory_version"]:
                raise ValueError("记忆已变化，请重新解析。")
            ctx = NodeContext(name, *p.owner.values(), p.root, directory, "plot", "plot", digest(inputs),
                              inputs, {"outline": {"plotting_plan": [plan]}}, None, None, 0,
                              until, lambda: monotonic() >= until, None, p.stores)
            data = await p.agents.handlers()["plot"](ctx)
            if p.versions()["memory_version"] != version:
                raise ValueError("绘图期间记忆已变化，请重新解析。")
            checks = FactCheckAgent().review({}, inputs["experimental_log"], figures=data["figures"])
            if checks or data.get("_gaps"):
                return {"status": "needs_review", "issues": checks, "gaps": data.get("_gaps", [])}
            return {"status": "completed", "figures": data["figures"]}
