"""Commands shared by the FastAPI endpoints. Only workers start manuscript inference."""
import json
import re
from uuid import uuid4

from research_core.common.hash_utils import checksum, digest
from research_core.llm.model_config import configuration_errors
from research_core.runtime.reliability import GatewayError
from research_core.services.project_service import delivery
from research_core.workflow.state import effective_sections
from server.config import settings
from server.demo import LOG
from server.repositories import job_repository as jobs
from server.services.project_factory import open_project


def require_provider(confirm, drawing=False):
    if not settings().live or not confirm:
        raise GatewayError("forbidden")
    if configuration_errors(drawing):
        raise GatewayError("authentication")


def assets(project, figures):
    directory = project.root / "assets" / digest(project.owner)
    output = []
    for item in figures:
        path = directory / item.asset
        if not path.is_file() or checksum(path) != path.stem:
            raise ValueError("配图不属于该项目或已变更。")
        output.append({"name": item.asset, "path": str(path), "caption": item.caption, "sha256": path.stem})
    return output


def submit(user, project, request, idempotency=None):
    if idempotency is not None and not re.fullmatch(r"[\w.-]{1,128}", idempotency):
        raise ValueError("幂等键格式无效。")
    identifier = request.task_id or ("job-"+digest(idempotency)[:32] if idempotency else uuid4().hex)
    live = request.provider == "live"
    if live and user == "verification":
        raise GatewayError("forbidden")
    if not live and (request.online_search or request.figures or request.thread or request.version):
        raise ValueError("演示任务只使用内置合成材料。")
    if live and request.demo_scenario != "normal":
        raise ValueError("真实任务不支持故障样例。")
    options = dict(max_cost=request.max_cost, approvals=tuple(dict.fromkeys(request.approvals)),
                   max_rounds=request.max_rounds, timeout=request.timeout)
    p = open_project(user, project, provider=request.provider, options=options, register=True)
    request_hash = digest(request.model_dump())
    # Early replay is safe even if a referenced preview has subsequently expired.
    try:
        existing = jobs.state_for(p.stores.scope, identifier)
    except jobs.NotFound:
        pass
    else:
        if existing["request_hash"] != request_hash:
            raise jobs.Conflict("同一任务标识已用于不同请求。")
        return jobs.current(existing), False
    if live:
        require_provider(request.confirm_cost, request.use_plotting and not request.figures)
    goal = request.goal
    if request.thread or request.version:
        if not (request.thread and request.version) or goal:
            raise ValueError("请只指定预览的会话和版本，或直接填写研究目标。")
        assistant = p.assistant(request.thread)
        proposal = assistant.latest(request.version)
        if proposal["intent"] != "paper":
            raise ValueError("该预览不属于全文写作。")
        goal = assistant.instruction(proposal)
    if live and not goal:
        raise ValueError("请提供研究目标。")
    raw = p.inputs(goal if live else "Evaluate sparse routing on a synthetic example.",
                   request.experimental_log if live else LOG,
                   figures=assets(p, request.figures), language=request.language,
                   template_name=request.template, online_search=request.online_search,
                   use_plotting=request.use_plotting)
    raw["constraints"] = request.constraints
    if request.thread and raw["memory_version"] != proposal["memory_version"]:
        raise ValueError("长期记忆已变化，请重新解析。")
    if not live:
        raw["demo_scenario"] = request.demo_scenario
    return jobs.new_job(p, identifier, raw, request.provider, request_hash)


def modify(p, task, action, command):
    row = jobs.state_for(p.stores.scope, task)
    if row["plan_version"] != command.version:
        raise jobs.Conflict("计划版本冲突，请刷新。")
    p.stores.expected_epoch = command.expected_epoch
    if action == "resume":
        if p.trace(task)["pending_writes"]:
            raise jobs.Conflict("请先核实未决写入。")
        jobs.resume(p.stores.scope, task, command.version, command.expected_epoch)
    else:
        changes = None
        if action == "edit":
            changes = command.model_dump(exclude={"version", "note", "expected_epoch"}, exclude_none=True)
            if command.figures is not None:
                changes["figures"] = assets(p, command.figures)
        p.stores.action = action
        p.decide(task, action, changes, note=command.note, expected_version=command.version)
    return jobs.current(jobs.state_for(p.stores.scope, task))


def result(row):
    state = json.loads(row["state_json"])
    report = delivery(state)
    data = state["results"]
    source = state["inputs"]
    plan = {k: source[k] for k in ("goal", "experimental_log", "constraints", "language", "template",
                                     "online_search", "use_plotting", "sections") if k in source}
    evidence = [{"key": key, "title": item["title"], "evidence": item.get("evidence", [])}
                for key, item in data.get("search", {}).get("citations", {}).items()]
    return dict(task_id=state["task_id"], status=row["status"], waiting=row["waiting"],
                plan=plan, evidence=evidence, approvals=source.get("evidence_approvals", []),
                plan_version=row["plan_version"], gaps=report["gaps"], files=sorted(report["files"]),
                outline=data.get("outline", {}), notices=report["notices"],
                sections=effective_sections(state), protected=list(source.get("manual", {})),
                pending_recheck=report.get("pending_recheck", False), derivations=report.get("derivations", []),
                audit=report["audit"], issues=report["issues"], budget=report["budget"])


def download(p, row, name):
    from pathlib import Path
    state = json.loads(row["state_json"])
    if row["status"] in jobs.ACTIVE:
        raise jobs.Conflict("任务尚未结束。")
    raw = delivery(state)["files"].get(name)
    if not raw:
        raise jobs.NotFound(name)
    path = Path(raw).resolve()
    cp = p.stores.checkpoint(p.root, *p.owner.values(), row["task_id"])
    if not path.is_relative_to(cp.directory / "artifacts") or not path.is_file():
        raise jobs.NotFound(name)
    expected = {v.get("files", {}).get(raw) for v in state["nodes"].values()}
    if checksum(path) not in expected:
        raise jobs.Conflict("产物校验失败。")
    return path
