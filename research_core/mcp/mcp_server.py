"""The single registration and authorization boundary for in-process and stdio tools."""

import argparse
import asyncio
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import ValidationError, WithJsonSchema

from research_core.literature.paper_search_service import search_papers as discover
from research_core.runtime.reliability import GatewayError, call, execution_scope

from .context import ToolContext
from .exceptions import failure
from .permissions import (
    ANALYZE,
    CAPABILITIES,
    LOCAL_SEARCH,
    LOOKUP,
    PUBLIC_SEARCH,
    allowed_tools,
    public_queries,
)
from .schemas import Analyze, LocalSearch, Lookup, PublicSearch, Request, ToolResult
from .tools.analyze_experiment import AnalysisWorker
from .tools.query_database import query_database
from .tools.search_knowledge_base import search_knowledge_base
from .tools.search_papers import search_papers


@dataclass(frozen=True)
class Tool:
    schema: type[Request]
    handler: Callable
    isolated: bool = False


TOOLS = {
    LOCAL_SEARCH: Tool(LocalSearch, search_knowledge_base),
    PUBLIC_SEARCH: Tool(PublicSearch, search_papers),
    ANALYZE: Tool(Analyze, AnalysisWorker, isolated=True),
    LOOKUP: Tool(Lookup, query_database),
}


class MCPServer:
    """Bind one node's identity and data access. No mutable global project state."""

    def __init__(self, context: ToolContext):
        self.context = context
        self.allowed = allowed_tools(
            context.role,
            assigned=context.assigned_tools,
            online=bool(context.online and context.public_queries),
        )

    @classmethod
    def for_node(cls, ctx, *, library=None, remote=discover, timeout=30.0):
        online = None
        terms = frozenset()
        database = None
        lookup = None
        permitted = getattr(ctx, "tools", None)
        if (
            ctx.node == "search"
            and ctx.inputs.get("online_search") is True
            and (permitted is None or PUBLIC_SEARCH in permitted)
        ):
            terms = frozenset(public_queries(ctx.results.get("outline", {})))
            if terms:
                online = partial(remote, cutoff=ctx.inputs["cutoff"])
        catalog = ctx.results.get("search", {})
        if catalog.get("catalog_id") and library is not None:
            lookup = partial(library.source, catalog["catalog_id"])
        elif catalog.get("catalog"):
            database = Path(catalog["catalog"])
        return cls(
            ToolContext(
                ctx.node,
                library=library,
                database=database,
                citation_lookup=lookup,
                online=online,
                public_queries=terms,
                timeout=timeout,
                assigned_tools=permitted,
            )
        )

    def invoke(self, name, payload):
        spec = TOOLS.get(name)
        handler = spec.handler if spec else None
        if spec and spec.isolated:
            handler = spec.handler()

        def run():
            if spec is None or name not in self.allowed:
                raise GatewayError("forbidden")
            try:
                request = spec.schema.model_validate(payload)
            except ValidationError:
                raise GatewayError("invalid_request") from None
            return handler(self.context, request)

        try:
            data = call(
                "tool",
                "mcp",
                name if spec else "unknown",
                run,
                attempts=1,
                timeout=self.context.timeout,
                on_cancel=getattr(handler, "stop", None),
            )
            return ToolResult(ok=True, data=data)
        except GatewayError as exc:
            return failure(exc.code, exc.retry_after)
        except (OSError, sqlite3.Error, TimeoutError):
            return failure("unavailable")

    def _register(self, server, name, spec):
        # Each closure retains the same schema used for execution-time validation.
        @server.tool(name=name, description=spec.handler.__doc__)
        async def dispatch(
            request: Annotated[dict, WithJsonSchema(spec.schema.model_json_schema())],
        ) -> ToolResult:
            return await asyncio.to_thread(self.invoke, name, request)

    def server(self):
        server = FastMCP("Research tools", log_level="ERROR")
        for name, spec in TOOLS.items():
            self._register(server, name, spec)
        return server


def main():
    from research_core.rag.evidence_library import EvidenceLibrary
    from research_core.workflow.checkpoint import Checkpoint

    parser = argparse.ArgumentParser(
        description="Run a project-bound read-only research MCP server over stdio"
    )
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--agent", choices=CAPABILITIES, required=True)
    parser.add_argument(
        "--catalog", type=Path, help="A trusted paper catalog exported by the search node"
    )
    args = parser.parse_args()
    cp = Checkpoint(args.root, args.user, args.project, args.task)
    if args.catalog is None and cp.state.is_file():
        location = cp.read().get("results", {}).get("search", {}).get("catalog")
        if location:
            args.catalog = Path(location)
    if args.catalog is not None and not args.catalog.resolve().is_relative_to(cp.directory / "artifacts"):
        parser.error("目录必须是本任务的检索产物。")
    library = EvidenceLibrary(args.root, args.user, args.project)
    with execution_scope(args.root, args.task, args.user, args.project, args.agent):
        ctx = ToolContext(args.agent, library=library, database=args.catalog)
        MCPServer(ctx).server().run(transport="stdio")


if __name__ == "__main__":
    main()
