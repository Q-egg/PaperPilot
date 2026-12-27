"""LangGraph writing workflow. See docs/workflow.md for the public contract."""

from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from pathlib import Path
from time import monotonic, time

from research_core.common.file_utils import acquire, try_lock
from research_core.common.hash_utils import encode
from research_core.config.settings import Settings
from research_core.runtime.reliability import record_outcome

from .approval import replace_inputs
from .checkpoint import Checkpoint
from .executor import Stop, Superseded, log
from .graph import WritingGraph
from .planner import Planner
from .retention import sweep_project
from .state import initial_state
from .supervisor import Supervisor
from .versioning import impact, merge, validate_inputs


def _end(state, status, reason, *, waiting=None, token=None):
    state.update(status=status, reason=reason, waiting=waiting, pending_token=token)
    for item in state["nodes"].values():
        if item["status"] == "running":
            item["status"] = status if status in ("expired", "cancelled") else "interrupted"
    log(state, "workflow_status", status=status, reason=reason, waiting=waiting)


class Workflow:
    def __init__(
        self,
        root,
        handlers,
        settings: Settings | None = None,
        *,
        agents=(),
        tool_available=None,
        publication_guard=None,
        checkpoint_factory=Checkpoint,
        skills=None,
    ):
        self.root = Path(root).resolve()
        self.checkpoint = checkpoint_factory
        self.skills = skills if skills is not None else getattr(handlers, "skills", None)
        self.publication_guard = publication_guard
        self.settings = settings or Settings()
        self.supervisor = Supervisor(handlers, agents, tool_available)

    def bind_skills(self, inputs):
        """A run uses the installed skill snapshot, never version claims in a task request."""
        if not isinstance(inputs, dict):
            return inputs
        bound = dict(inputs)
        bound.pop("skill_versions", None)
        if self.skills is not None:
            versions = self.skills.workflow_versions(bound)
            if versions:
                bound["skill_versions"] = versions
        return bound

    def status(self, task_id, *, user="local", project="default"):
        return self.checkpoint(self.root, user, project, task_id).read()

    def preview(self, task_id, changes, *, user="local", project="default"):
        state = self.status(task_id, user=user, project=project)
        return {**impact(state, self.bind_skills(merge(state["inputs"], changes))), "plan_version": state["plan_version"]}

    def decide(
        self,
        task_id,
        decision,
        changes=None,
        note="",
        *,
        user="local",
        project="default",
        expected_version=None,
    ):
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
            diff = replace_inputs(state, self.bind_skills(merge(state["inputs"], changes)), note) if changes else {}
            state["approvals"].append(
                {
                    "decision": decision,
                    "point": point,
                    "note": note,
                    "at": time(),
                    "actor": user,
                    "before": before,
                    "version": state["plan_version"],
                    "diff": diff,
                }
            )
            state["epoch"] += 1
            status = {"reject": "rejected", "cancel": "cancelled"}.get(decision, "paused")
            _end(state, status, note or decision)
        # The active runner reports after its worker tasks finish cancellation.
        # If no runner owns the task (including after SIGKILL), record it here.
        lease = try_lock(cp.runner)
        if lease is not None:
            with lease:
                if cp.read_epoch() == state["epoch"]:
                    record_outcome(cp.root, task_id, user, project, status=status, elapsed=0)
        return state

    def cancel(self, task_id, *, user="local", project="default", expected_version=None):
        return self.decide(
            task_id, "cancel", user=user, project=project, expected_version=expected_version
        )

    def _start(self, cp, inputs):
        with cp.transaction() as state:
            if state and state["status"] in {"cancelled", "expired"}:
                return None
            if inputs is None and state and state["status"] not in {"waiting", "rejected"}:
                inputs = self.bind_skills(state["inputs"])
            if inputs is not None:
                inputs = json.loads(encode(inputs))
                validate_inputs(inputs)
            if not state:
                if inputs is None:
                    raise FileNotFoundError(cp.task_id)
                state.update(initial_state(cp, inputs, self.settings))
            elif inputs is not None and inputs != state["inputs"]:
                replace_inputs(state, inputs, "更新输入")
            elif state["status"] in {"waiting", "rejected"}:
                if state["inputs"].get("expires_at", float("inf")) <= time():
                    _end(state, "expired", "任务已过期")
                    record_outcome(cp.root, cp.task_id, cp.user, cp.project, status="expired", elapsed=0)
                return None
            state["epoch"] += 1
            settings = Settings(**state["settings"])
            state.update(
                status="running",
                waiting=None,
                pending_token=None,
                reason="",
                results={},
                gaps=[],
                plan=Planner(settings).build(state["inputs"]),
            )
            log(state, "workflow_started", epoch=state["epoch"])
        return WritingGraph(cp, self.supervisor, state, skills=self.skills)

    @staticmethod
    def _interrupted(cp, execution):
        # Only the final accounting is shared across execution epochs. Never
        # republish the superseded graph's node data or its prior plan.
        with cp.transaction() as state:
            execution.account(state)
            state["budget"]["elapsed"] = execution.prior_time + (monotonic() - execution.started)
        record_outcome(
            cp.root,
            cp.task_id,
            cp.user,
            cp.project,
            status=state["status"],
            elapsed=monotonic() - execution.started,
        )
        return state

    async def run(self, task_id, inputs=None, *, user="local", project="default"):
        cp = self.checkpoint(self.root, user, project, task_id)
        if not getattr(cp, "stores", None):
            await asyncio.to_thread(sweep_project, cp.base)
        inputs = self.bind_skills(inputs)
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
                guard = (
                    self.publication_guard(execution.inputs.get("memory_version"))
                    if self.publication_guard and result.status == "completed"
                    else nullcontext(True)
                )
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
            record_outcome(
                cp.root,
                task_id,
                user,
                project,
                status=result.status,
                elapsed=monotonic() - execution.started,
            )
            if cancelled:
                raise asyncio.CancelledError
            return cp.read()
