"""In-process MCP transport. The same server can be used separately via stdio."""

from contextlib import AsyncExitStack, asynccontextmanager

from mcp.shared.memory import create_connected_server_and_client_session

from research_core.common.exceptions import GatewayError

from .mcp_server import MCPServer
from .schemas import ToolResult


class MCPClient:
    def __init__(self, server: MCPServer):
        self.server = server

    @classmethod
    def for_node(cls, ctx, **bindings):
        return cls(MCPServer.for_node(ctx, **bindings))

    def available(self, name):
        return name in self.server.allowed

    @asynccontextmanager
    async def session(self):
        """One lazy transport for sequential requests with the same node bindings."""
        stack = AsyncExitStack()
        client = None

        async def request(name, **params):
            nonlocal client
            if client is None:
                client = await stack.enter_async_context(
                    create_connected_server_and_client_session(self.server.server())
                )
            reply = await client.call_tool(name, {"request": params})
            if reply.isError:
                raise GatewayError("invalid_request")
            result = ToolResult.model_validate(reply.structuredContent)
            if not result.ok:
                raise GatewayError(result.error, result.retry_after)
            return result.data

        try:
            yield request
        finally:
            await stack.aclose()

    async def request(self, name, **params):
        async with self.session() as request:
            return await request(name, **params)
