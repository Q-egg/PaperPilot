"""Role ceilings. Runtime bindings can only narrow access to the registered tools."""

LOCAL_SEARCH = "search_knowledge_base"
PUBLIC_SEARCH = "search_papers"
ANALYZE = "analyze_experiment"
LOOKUP = "query_database"

CAPABILITIES = {
    "outline": frozenset({ANALYZE}),
    "plot": frozenset({ANALYZE}),
    "search": frozenset({LOCAL_SEARCH, PUBLIC_SEARCH}),
    "supplement": frozenset({LOCAL_SEARCH, LOOKUP}),
    "review": frozenset({LOOKUP, ANALYZE}),
    "write": frozenset({LOOKUP}),
    "revise": frozenset({LOOKUP}),
    "compile": frozenset(),
    "assistant": frozenset({LOCAL_SEARCH}),
}


def public_queries(outline):
    """Only the four short terms in a validated outline can leave the project."""
    raw = outline.get("queries")
    if not isinstance(raw, list):
        return []
    return [q.strip() for q in raw if isinstance(q, str) and 0 < len(q.strip()) <= 300][:4]


def allowed_tools(role, *, online=False, assigned=None):
    tools = CAPABILITIES.get(role, frozenset())
    if assigned is not None:
        tools = tools.intersection(assigned)
    return tools if online else tools - {PUBLIC_SEARCH}
