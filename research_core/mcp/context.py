"""Trusted tool dependencies supplied by the project, never by the model."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class Library(Protocol):
    def citation_map(self, query, limit, *, rounds): ...
    def search(self, query, limit, *, rounds): ...


@dataclass(frozen=True)
class ToolContext:
    role: str
    library: Library | None = None
    database: Path | None = None
    citation_lookup: Callable | None = None
    # The presence of an online callback alone cannot authorize arbitrary queries.
    online: Callable | None = None
    public_queries: frozenset[str] = frozenset()
    timeout: float = 30.0
    assigned_tools: frozenset[str] | None = None
