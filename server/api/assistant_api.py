"""Preview and explicit dispatch of research requests."""

from __future__ import annotations

import asyncio
from base64 import b64encode
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from research_core.runtime.reliability import GatewayError
from research_core.services.assistant_service import ResearchAssistant
from server.repositories import job_repository as jobs
from server.schemas import requests as models
from server.services import task_service as tasks

from .access_api import Who

router = APIRouter(prefix="/api")


@router.post("/chat")
def chat(body: models.Chat, who: Who):
    if body.use_model and who.user == "verification":
        raise GatewayError("forbidden")
    if body.use_model:
        tasks.require_provider(body.confirm_cost)
    p = who.open(register=True, options={"max_cost": body.max_cost})
    return p.assistant(body.thread).preview(body.text, use_model=body.use_model)


@router.post("/chat/dispatch")
async def dispatch(body: models.ApplyRequest, who: Who):
    project = await asyncio.to_thread(who.open, register=True)
    assistant = project.assistant(body.thread)
    proposal = await asyncio.to_thread(assistant.latest, body.version)
    if who.user == "verification" and proposal["intent"] in {"plot", "paper"}:
        raise GatewayError("forbidden")
    if proposal["intent"] == "paper":
        task = models.Task(
            thread=body.thread,
            version=body.version,
            task_id=body.task_id,
            experimental_log=body.experimental_log,
            language=body.language,
            confirm_cost=body.confirm_cost,
            approvals=["plan"],
        )
        result, created = await asyncio.to_thread(
            tasks.submit, who.user, who.project, task, proposal["request_id"]
        )
        return JSONResponse(result, status_code=202 if created else 200)
    if proposal["intent"] == "section":
        project.stores.action = "edit"
        await asyncio.to_thread(assistant.stage_section, body.version, body.task_id, body.plan_version)
        return jobs.current(await asyncio.to_thread(who.task, body.task_id))
    if proposal["intent"] == "plot":
        tasks.require_provider(body.confirm_cost)
    if proposal["intent"] == "verify" and body.task_id:
        row = await asyncio.to_thread(who.task, body.task_id)
        project = await asyncio.to_thread(who.open, provider=row["provider"])
        assistant = project.assistant(body.thread)
    result = await asyncio.to_thread(
        lambda: asyncio.run(
            assistant.execute(
                body.version, task=body.task_id, log=body.experimental_log, language=body.language
            )
        )
    )
    for figure in result.get("figures", []):
        path = Path(figure.pop("path")).resolve()
        if not path.is_relative_to(project.root / "charts") or path.suffix != ".png":
            raise jobs.NotFound("chart")
        figure["png"] = b64encode(path.read_bytes()).decode("ascii")
    return result


@router.get("/sessions/{thread}")
def history(thread: models.Identifier, who: Who):
    version, turns = who.stores().sessions.read(thread)
    result = {"version": version, "turns": turns}
    if turns and turns[-1]["intent"] == "paper":
        result["instruction"] = ResearchAssistant.instruction(turns[-1])
    return result


@router.delete("/sessions/{thread}")
def forget(thread: models.Identifier, who: Who):
    who.stores().sessions.clear(thread)
    return {"cleared": True}
