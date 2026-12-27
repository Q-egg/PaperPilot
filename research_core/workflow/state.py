"""LangGraph state, immutable handler input and durable task initialization."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TypedDict


def effective_sections(state):
    """The manuscript visible between a manual edit and the next execution."""
    generated = {k: v["text"] for k, v in state["results"].get("write", {}).items()}
    return {**generated, **state["inputs"].get("manual", {})}


class GraphState(TypedDict, total=False):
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
    revision_attempts: dict


@dataclass(frozen=True)
class NodeContext:
    task_id: str
    user: str
    project: str
    root: Path
    workdir: Path
    node: str
    agent: str
    key: str
    inputs: dict
    results: dict
    section: str | None
    scope: str | None
    round: int
    deadline: float
    cancelled: Callable[[], bool]
    previous: dict | None
    stores: object | None = None
    tools: frozenset[str] | None = None
    receipt_version: str | None = None
    skill_plan: dict | None = field(default=None, repr=False, compare=False)
    skill_usage: list[dict] = field(default_factory=list, repr=False, compare=False)


def initial_state(cp, inputs, settings):
    return {
        "task_id": cp.task_id,
        "user": cp.user,
        "project": cp.project,
        "plan_version": 1,
        "epoch": 0,
        "inputs": inputs,
        "settings": asdict(settings),
        "status": "paused",
        "approvals": [],
        "approved": {},
        "events": [],
        "nodes": {},
        "results": {},
        "waiting": None,
        "reason": "",
        "gaps": [],
        "history": [],
        "plan": [],
        "budget": {
            "tokens": 0,
            "cost": 0.0,
            "retries": 0,
            "attempts": 0,
            "elapsed": 0.0,
            "rounds": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "resumed": 0,
        },
        "extra": {"tokens": 0, "cost": 0.0, "retries": 0, "attempts": 0},
    }
