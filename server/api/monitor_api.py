"""Project dashboard."""

from __future__ import annotations

from fastapi import APIRouter

from research_core.runtime.reliability import dashboard

from .access_api import Who

router = APIRouter(prefix="/api")


@router.get("/dashboard")
def monitor(who: Who):
    p = who.open()
    return dashboard(p.root, who.user, who.project)
