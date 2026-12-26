"""External discovery returns candidates only, never verified passages."""

from research_core.runtime.reliability import GatewayError


def search_papers(ctx, request):
    """Search public academic platforms using only this task's authorized outline keywords."""
    if not ctx.online or request.query not in ctx.public_queries:
        raise GatewayError("forbidden")
    records = ctx.online(request.query, request.limit)
    return {
        "citations": {
            key: {**item, "verification": "metadata_only", "evidence": []}
            for key, item in records.items()
        }
    }
