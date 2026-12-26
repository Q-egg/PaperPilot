from .fact_check_prompt import CHECK_SCOPE

INSTRUCTION = (
    """Review the manuscript against the experimental log, figure descriptions and evidence.
"""
    + CHECK_SCOPE
    + """
Return JSON {"issues":[{"section":"section id", "paragraph":1, "type":"fact",
"evidence":"source", "suggestion":"what to correct"}]} using one-based paragraph numbers,
or {"issues":[]} if none. Never grant approval."""
)
