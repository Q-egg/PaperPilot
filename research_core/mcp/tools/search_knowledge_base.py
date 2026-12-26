"""Search the project's local PDF index without external providers."""

from research_core.runtime.reliability import GatewayError


def search_knowledge_base(ctx, request):
    """Retrieve local PDF passages or grouped citations with page-level evidence."""
    if ctx.library is None:
        raise GatewayError("unavailable")
    if request.view == "passages":
        return {"hits": ctx.library.search(request.query, request.limit, rounds=request.rounds)}
    return {"citations": ctx.library.citation_map(request.query, request.limit, rounds=request.rounds)}
