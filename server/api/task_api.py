"""Submit jobs, approve results, stream durable events and retrieve artifacts."""

from __future__ import annotations

import asyncio
from time import monotonic
from typing import Annotated, Literal

from fastapi import APIRouter, Header, Request, Response
from fastapi.responses import FileResponse, StreamingResponse

from research_core.runtime.reliability import resolve_write
from server.config import settings
from server.repositories import job_repository as jobs
from server.repositories.job_repository import event_batch
from server.schemas import requests as models
from server.services import task_service as tasks

from .access_api import Who

router = APIRouter(prefix="/api")


@router.get("/tasks")
def list_tasks(who: Who):
    return {"tasks": who.stores().tasks()}


@router.post("/tasks")
def submit(
    body: models.Task,
    who: Who,
    response: Response,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    result, created = tasks.submit(who.user, who.project, body, idempotency_key)
    response.status_code = 202 if created else 200
    return result


@router.get("/tasks/{task_id}")
def task(task_id: models.Identifier, who: Who):
    return jobs.current(who.task(task_id))


@router.get("/tasks/{task_id}/result")
def result(task_id: models.Identifier, who: Who):
    return tasks.result(who.task(task_id))


@router.get("/tasks/{task_id}/trace")
def trace(task_id: models.Identifier, who: Who):
    who.task(task_id)
    return who.open().trace(task_id)


@router.get("/tasks/{task_id}/files/{name}")
def artifact(
    task_id: models.Identifier, name: Literal["draft", "tex", "bib", "log", "archive", "pdf"], who: Who
):
    path = tasks.download(who.open(), who.task(task_id), name)
    return FileResponse(
        path,
        filename=task_id + "-" + name + path.suffix,
        media_type={"pdf": "application/pdf", "archive": "application/zip"}.get(
            name, "application/octet-stream"
        ),
    )


@router.post("/tasks/{task_id}/edit")
def edit(task_id: models.Identifier, body: models.Edit, who: Who):
    row = who.task(task_id)
    p = who.open(provider=row["provider"])
    return tasks.modify(p, task_id, "edit", body)


@router.post("/tasks/{task_id}/resolve")
def receipt(task_id: models.Identifier, body: models.Receipt, who: Who):
    if who.task(task_id)["status"] in jobs.ACTIVE:
        raise jobs.Conflict("请等待任务停止后核对。")
    resolve_write(settings().root, task_id, who.user, who.project, body.receipt, not_executed=True)
    return {"resolved": True}


@router.post("/tasks/{task_id}/{action}")
def control(
    task_id: models.Identifier,
    action: Literal["pause", "resume", "approve", "reject", "cancel"],
    body: models.Control,
    who: Who,
):
    row = who.task(task_id)
    p = who.open(provider=row["provider"])
    return tasks.modify(p, task_id, action, body)


@router.get("/tasks/{task_id}/stream")
async def stream(
    task_id: models.Identifier,
    who: Who,
    request: Request,
    last_event_id: Annotated[int, Header(ge=0, le=2**63 - 1)] = 0,
):
    batch = await asyncio.to_thread(event_batch, who.scope, task_id, last_event_id)

    async def send():
        rows, finished = batch
        last = last_event_id
        beat = monotonic()
        while not await request.is_disconnected():
            for row in rows:
                last = row["id"]
                yield f"id: {last}\nevent: {row['kind']}\ndata: {row['payload']}\n\n"
            if len(rows) < 100:
                if finished:
                    return
                if monotonic() - beat > 12:
                    yield ": keepalive\n\n"
                    beat = monotonic()
                await asyncio.sleep(0.25)
            rows, finished = await asyncio.to_thread(event_batch, who.scope, task_id, last)

    return StreamingResponse(
        send(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
