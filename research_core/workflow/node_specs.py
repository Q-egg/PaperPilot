"""Execution requirements and output contracts. Skills and tool grants are separate."""

from dataclasses import dataclass

from research_core.mcp.permissions import ANALYZE, LOCAL_SEARCH, LOOKUP, PUBLIC_SEARCH

GATES = ("plan", "outline", "evidence", "final")


@dataclass(frozen=True)
class NodeSpec:
    done_when: str
    tools: tuple[str, ...] = ()
    resources: tuple[str, ...] = ()
    optional_tools: tuple[str, ...] = ()


NODE_SPECS = {
    "outline": NodeSpec("non-empty section map", resources=("model",), optional_tools=(ANALYZE,)),
    "search": NodeSpec(
        "candidate evidence or explicit gap", tools=(LOCAL_SEARCH,), optional_tools=(PUBLIC_SEARCH,)
    ),
    "plot": NodeSpec("verified figures or explicit gap", tools=(ANALYZE,)),
    "write": NodeSpec("non-empty section text", resources=("model",), optional_tools=(LOOKUP,)),
    "review": NodeSpec(
        "accept, supplement, revise or pause",
        tools=(LOOKUP,),
        resources=("fact_check",),
        optional_tools=(ANALYZE,),
    ),
    "supplement": NodeSpec(
        "merged evidence for affected claims", tools=(LOCAL_SEARCH,), optional_tools=(LOOKUP,)
    ),
    "revise": NodeSpec("revised section text", resources=("fact_check",), optional_tools=(LOOKUP,)),
    "compile": NodeSpec("validated delivery files", resources=("latex",)),
}


def node_id(op: str, section: str | None = None, round_no: int = 0) -> str:
    return op + (f":{round_no}" if round_no else "") + (f":{section}" if section else "")


def validate_sections(sections: dict) -> None:
    if not isinstance(sections, dict) or not sections:
        raise ValueError("至少需要一个章节")
    for name, text in sections.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(text, str):
            raise ValueError("章节标识与研究范围必须为字符串")
