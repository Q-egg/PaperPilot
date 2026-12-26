"""Project-scoped MCP tools. The server binds identity, capabilities and file paths."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationError, WithJsonSchema

from .reliability import GatewayError, call, request_timeout


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Search(Request):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=20)
    rounds: int = Field(default=0, ge=0, le=2)


class Analyze(Request):
    values: list[Annotated[FiniteFloat, Field(gt=-1e100, lt=1e100)]] = Field(min_length=1, max_length=4096)


class Lookup(Request):
    cite_key: str = Field(min_length=1, max_length=160, pattern=r"^[a-zA-Z0-9_:.+-]+$")


class ToolResult(BaseModel):
    ok: bool
    data: dict | None = None
    error: str | None = None
    recovery: str | None = None
    retry_after: float | None = None


# Permission bindings cannot be supplied or overridden by tool arguments.
CAPABILITIES = {
    "outline": {"analyze_experiment"}, "plot": {"analyze_experiment"},
    "search": {"paper_search"}, "supplement": {"paper_search", "query_database"},
    "review": {"query_database", "analyze_experiment"}, "write": {"query_database"},
    "revise": {"query_database"}, "compile": set(),
}
SCHEMAS = {"paper_search": Search, "analyze_experiment": Analyze, "query_database": Lookup}
RECOVERY = {"forbidden": "deny", "invalid_request": "correct", "timeout": "pause",
            "cancelled": "stop", "deadline": "stop", "budget": "pause",
            "authentication": "configure", "uncertain_write": "verify"}


def catalog(path: Path, citations: dict):
    """Materialize only approved columns, never the checkpoint, memory or telemetry DB."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE papers(cite_key TEXT PRIMARY KEY,title TEXT,doc_id TEXT,version TEXT)")
        db.executemany("INSERT INTO papers VALUES(?,?,?,?)", [
            (key, item["title"], item.get("doc_id", item.get("paper_id")), item.get("version"))
            for key, item in citations.items()])


def _lookup(path, key):
    if path is None or not path.is_file():
        raise GatewayError("unavailable")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True,
                                 timeout=min(2, request_timeout(2)))) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT cite_key,title,doc_id,version FROM papers WHERE cite_key=?",
                         (key,)).fetchone()
        return {"paper": dict(row) if row else None}


class _Analysis:
    def __init__(self):
        self.process = None

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.kill()

    def run(self, values, timeout):
        # No code, path, inherited environment, credentials or network handles from the caller.
        with TemporaryDirectory() as empty:
            with subprocess.Popen(
                [sys.executable, "-ISB", str(Path(__file__).with_name("analysis_worker.py").resolve())],
                cwd=empty, env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            ) as child:
                self.process = child
                try:
                    output, _ = child.communicate(json.dumps(values, allow_nan=False).encode(),
                                                  timeout=min(timeout, request_timeout(3)))
                except subprocess.TimeoutExpired:
                    self.stop()
                    child.communicate()
                    raise GatewayError("timeout") from None
                if child.returncode:
                    raise GatewayError("invalid_response")
                return json.loads(output)


class Tools:
    """One trusted node identity per server, for either in-process MCP or stdio."""
    def __init__(self, agent, *, library=None, database=None, online=None, timeout=30.0,
                 citation_lookup=None):
        self.agent = agent
        self.library = library
        self.database = database
        self.citation_lookup = citation_lookup
        self.online = online
        self.timeout = timeout

    def invoke(self, name, payload):
        worker = _Analysis()

        def run():
            if name not in CAPABILITIES.get(self.agent, ()):
                raise GatewayError("forbidden")
            try:
                req = SCHEMAS[name].model_validate(payload)
            except ValidationError:
                raise GatewayError("invalid_request") from None
            if name == "analyze_experiment":
                return worker.run(req.values, self.timeout)
            if name == "query_database":
                if self.citation_lookup is not None:
                    return call("database", "mysql", "paper_lookup",
                                lambda: {"paper": self.citation_lookup(req.cite_key)}, attempts=1)
                return call("database", "sqlite", "paper_lookup",
                            lambda: _lookup(self.database, req.cite_key), attempts=1)
            if self.library is None:
                raise GatewayError("unavailable")
            data = self.library.citation_map(req.query, req.limit, rounds=req.rounds)
            local_only = False
            if self.online:
                # Only explicitly public keywords from the online discovery stage.
                remote = self.online(req.query, req.limit)
                if not remote and not data:
                    raise GatewayError("unavailable")
                local_only = not remote
                for key, record in remote.items():
                    if len(data) >= req.limit:
                        break
                    data.setdefault(key, record)
            return {"citations": data, "local_only": local_only}

        try:
            result = call("tool", "mcp", name if name in SCHEMAS else "unknown", run,
                          attempts=1, timeout=self.timeout, on_cancel=worker.stop)
            return ToolResult(ok=True, data=result)
        except GatewayError as exc:
            code, wait = exc.code, exc.retry_after
        except (OSError, sqlite3.Error, TimeoutError):
            code, wait = "unavailable", None
        return ToolResult(ok=False, error=code, recovery=RECOVERY.get(code, "degrade"), retry_after=wait)

    def server(self):
        server = FastMCP("Research tools", log_level="ERROR")

        @server.tool()
        async def paper_search(request: Annotated[dict, WithJsonSchema(Search.model_json_schema())]) -> ToolResult:
            """Search authorized paper records with public keywords and return evidence."""
            return await asyncio.to_thread(self.invoke, "paper_search", request)

        @server.tool()
        async def analyze_experiment(request: Annotated[dict, WithJsonSchema(Analyze.model_json_schema())]) -> ToolResult:
            """Summarize one finite numeric series without executing supplied code."""
            return await asyncio.to_thread(self.invoke, "analyze_experiment", request)

        @server.tool()
        async def query_database(request: Annotated[dict, WithJsonSchema(Lookup.model_json_schema())]) -> ToolResult:
            """Look up a single citation key in the read-only paper catalog."""
            return await asyncio.to_thread(self.invoke, "query_database", request)

        return server

    async def request(self, name, **params):
        # Exercise the MCP protocol and its schemas without a public listening socket.
        async with create_connected_server_and_client_session(self.server()) as client:
            reply = await client.call_tool(name, {"request": params})
            if reply.isError:
                raise GatewayError("invalid_request")
            result = ToolResult.model_validate(reply.structuredContent)
        if not result.ok:
            raise GatewayError(result.error, result.retry_after)
        return result.data


def main():
    from .checkpoint import Checkpoint
    from .evidence import EvidenceLibrary
    from .reliability import execution_scope
    parser = argparse.ArgumentParser(description="Run a project-bound read-only research MCP server over stdio")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--agent", choices=CAPABILITIES, required=True)
    parser.add_argument("--catalog", type=Path, help="A trusted paper catalog exported by the search node")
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
        Tools(args.agent, library=library, database=args.catalog).server().run(transport="stdio")


if __name__ == "__main__":
    main()
