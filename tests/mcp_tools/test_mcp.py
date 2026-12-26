"""Real MCP sessions, including an isolated stdio server. No SaaS credentials needed."""
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.memory import create_connected_server_and_client_session

from research_core.mcp.context import ToolContext
from research_core.mcp.mcp_client import MCPClient
from research_core.mcp.mcp_server import MCPServer
from research_core.rag.citation_catalog import write_catalog
from research_core.runtime.reliability import GatewayError, execution_scope, stats
from research_core.workflow.checkpoint import Checkpoint


class MCPAcceptance(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = Checkpoint(self.root, "user", "project", "test").attempt("search") / "catalog.sqlite"
        self.identity = (self.root, "test", "user", "project")
        write_catalog(self.db, {"Smith": {"title": "Model merging", "doc_id": "Smith", "version": "v1"}})
        self.enterContext(patch.dict(os.environ, {"ORCHESTRA_LIMITS_JSON": "{}"}))
        self.enterContext(execution_scope(*self.identity, "review"))

    async def test_stdio_catalog_is_readonly(self):
        params = StdioServerParameters(command=sys.executable, args=[
            "-m", "research_core.mcp.mcp_server", "--root", str(self.root), "--agent", "review", "--user", "user",
            "--project", "project", "--catalog", str(self.db), "--task", "test",
        ], env={"LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_SECRET_KEY": ""})
        async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
            await client.initialize()
            tools = await client.list_tools()
            self.assertSetEqual({t.name for t in tools.tools},
                                {"analyze_experiment", "search_knowledge_base", "search_papers", "query_database"})
            info = await client.call_tool("query_database", {"request": {"cite_key": "Smith"}})
            self.assertEqual(info.structuredContent["data"]["paper"]["title"], "Model merging")
            attempt = await client.call_tool("query_database", {"request": {"cite_key": "Smith", "sql": "DELETE FROM papers"}})
            self.assertEqual(attempt.structuredContent["error"], "invalid_request")
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM papers").fetchone()[0], 1)
        self.assertIn("paper_lookup", {e["operation"] for e in stats(*self.identity)["events"]})

    async def test_permissions_validation_and_trace(self):
        async with create_connected_server_and_client_session(MCPServer(ToolContext("write", database=self.db)).server()) as client:
            denied = await client.call_tool("analyze_experiment", {"request": {"values": [1, 2]}})
            self.assertEqual(denied.structuredContent["recovery"], "deny")
            invalid = await client.call_tool("query_database", {"request": {"cite_key": "bad key"}})
            self.assertEqual(invalid.structuredContent["recovery"], "correct")
        self.assertEqual([e["status"] for e in stats(*self.identity)["events"]], ["forbidden", "invalid_request"])

    async def test_isolated_analysis(self):
        tools = MCPClient(MCPServer(ToolContext("plot")))
        result = await tools.request("analyze_experiment", values=[90, 95, 91])
        self.assertEqual((result["mean"], result["median"]), (92, 91))
        for invalid in ([], ["1"], [1] * 4097):
            with self.assertRaises(GatewayError) as rejected:
                await tools.request("analyze_experiment", values=invalid)
            self.assertEqual(rejected.exception.code, "invalid_request")
        with self.assertRaises(GatewayError):
            await tools.request("analyze_experiment", values=[1], path="/tmp/input", agent="review")

    async def test_unavailable_timeout_and_recovery(self):
        class Library:
            def citation_map(self, query, limit, rounds):
                time.sleep(.14)
                return {"Smith": {"title": "Model merging"}}
        with self.assertRaises(GatewayError) as unavailable:
            await MCPClient(MCPServer(ToolContext("review"))).request("query_database", cite_key="Smith")
        self.assertEqual(unavailable.exception.code, "unavailable")
        tool = MCPClient(MCPServer(ToolContext("search", library=Library(), timeout=.025)))
        with self.assertRaises(GatewayError) as timeout:
            await tool.request("search_knowledge_base", query="merge")
        self.assertEqual(timeout.exception.code, "timeout")
        tool = MCPClient(MCPServer(ToolContext("search", library=Library(), timeout=1)))
        data = await tool.request("search_knowledge_base", query="merge")
        self.assertIn("Smith", data["citations"])
        self.assertTrue({"unavailable", "timeout", "ok"}.issubset(
            {e["status"] for e in stats(*self.identity)["events"]}))
