"""Manage confirmed project memories."""

from __future__ import annotations

from fastapi import APIRouter

from server.repositories import job_repository as jobs
from server.schemas import requests as models

from .access_api import Who

router = APIRouter(prefix="/api")


@router.get("/memory")
def memories(who: Who, query: str | None = None, inactive: bool = False):
    memory = who.stores().memory
    return {"memories": memory.search(query) if query else memory.list(include_inactive=inactive)}


@router.post("/memory", status_code=201)
def remember(body: models.NewMemory, who: Who):
    try:
        return who.stores(register=True).memory.remember(**body.model_dump())
    except ValueError as exc:
        raise jobs.Conflict(str(exc)) from None


@router.patch("/memory/{key}")
def correct(key: models.Identifier, body: models.UpdateMemory, who: Who):
    try:
        return who.stores(register=True).memory.correct(
            key, body.text, body.source, expected_version=body.version, source_version=body.source_version
        )
    except ValueError as exc:
        raise jobs.Conflict(str(exc)) from None


@router.delete("/memory/{key}")
def remove_memory(key: models.Identifier, version: models.Version, who: Who):
    if not who.stores(register=True).memory.delete(key, expected_version=version):
        raise jobs.Conflict("不存在该记忆或版本不匹配。")
    return {"deleted": key}
