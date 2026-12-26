"""Persisted scheduling and budget configuration."""

import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Settings:
    max_rounds: int = 3
    timeout: float = 3600
    node_timeout: float = 600
    max_cost: float | None = None
    approvals: tuple[str, ...] = ()
    concurrency: int = 4
    per_user: int = 2
    cache_ttl: float = 86400
    model: str = "default"
    prompt_version: str = "1"
    data_version: str = "1"
    estimates: dict[str, float] = field(default_factory=dict)

    def __post_init__(self):
        from research_core.workflow.node_specs import GATES, NODE_SPECS

        for name in ("max_rounds", "concurrency", "per_user"):
            n = getattr(self, name)
            if type(n) is not int or n < (0 if name == "max_rounds" else 1):
                raise ValueError(f"invalid {name}")
        for name in ("timeout", "node_timeout", "cache_ttl", "max_cost"):
            n = getattr(self, name)
            if name == "max_cost" and n is None:
                continue
            if not math.isfinite(n) or n < 0 or (name.endswith("timeout") and not n):
                raise ValueError(f"invalid {name}")
        if set(self.approvals) - set(GATES):
            raise ValueError("unsupported approval point")
        if set(self.estimates) - NODE_SPECS.keys() or any(
            not math.isfinite(n) or n < 0 for n in self.estimates.values()
        ):
            raise ValueError("invalid per-node cost estimates")
