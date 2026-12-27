from .fact_check_prompt import CHECK_SCOPE

INSTRUCTION = (
    """Review the manuscript against the experimental log, figure descriptions and evidence.
"""
    + CHECK_SCOPE
    + """
Check the title and body against the named methods in the experimental log. Never infer a
method-to-mechanism mapping, a dataset, significance or causation from reference notes.
Use section "title" and paragraph 0 for unsupported titles. Check any explicit section_limits
across each whole section. Verify quotations separately from surrounding assertions.
Only the supplied labels are figure references. Distinguish verified cross-method statistics
from individual measurements and repeated-run estimates. Report specific violations only.
Return JSON {"issues":[{"section":"section id", "paragraph":1, "type":"fact",
"evidence":"source", "suggestion":"what to correct"}]} using one-based paragraph numbers,
or {"issues":[]} if none. Never grant approval."""
)
