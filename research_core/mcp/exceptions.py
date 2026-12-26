"""Map gateway failures to the public MCP recovery contract."""

from .schemas import ToolResult

RECOVERY = {
    "forbidden": "deny",
    "invalid_request": "correct",
    "timeout": "pause",
    "cancelled": "stop",
    "deadline": "stop",
    "budget": "pause",
    "authentication": "configure",
    "uncertain_write": "verify",
}


def failure(code, retry_after=None):
    return ToolResult(
        ok=False, error=code, recovery=RECOVERY.get(code, "degrade"), retry_after=retry_after
    )
