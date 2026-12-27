"""Exercise the two research tools through real MCP sessions and isolated provider doubles."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from benchmarks.offline import MODEL, QUERY, Offline, prepare
from research_core.agents.literature_agent import LiteratureAgent
from research_core.config.settings import Settings
from research_core.mcp.mcp_client import MCPClient
from research_core.mcp.mcp_server import TOOLS
from research_core.mcp.permissions import CAPABILITIES, LOCAL_SEARCH, PUBLIC_SEARCH
from research_core.runtime.reliability import GatewayError
from research_core.services import Project
from research_core.workflow.node_specs import NODE_SPECS


class SearchRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.ctx = SimpleNamespace(
            node="search",
            inputs={"online_search": True, "goal": "private goal", "cutoff": "2024-01"},
            results={"outline": {"queries": ["sparse routing"]}},
            workdir=self.root,
        )
        self.remote = Mock(
            return_value={
                "Public": {
                    "title": "Routing",
                    "paper_id": "catalog-id",
                    "evidence": [{"text": "not a passage"}],
                    "verification": "local_pdf",
                }
            }
        )
        self.library = Mock(spec=["citation_map", "search", "rewrite"])
        self.library.citation_map.return_value = {"Local": {"title": "Example", "paper_id": "local"}}
        self.ctx.stores = SimpleNamespace(library=self.library)

    def client(self):
        return MCPClient.for_node(self.ctx, library=self.library, remote=self.remote)

    def test_all_dependencies_and_grants_reference_registered_tools(self):
        self.assertEqual(
            set(TOOLS), {"search_knowledge_base", "search_papers", "query_database", "analyze_experiment"}
        )
        for role, tools in CAPABILITIES.items():
            self.assertTrue(tools.issubset(TOOLS), role)
        for op, spec in NODE_SPECS.items():
            self.assertEqual(set(spec.tools + spec.optional_tools), CAPABILITIES[op], op)

    async def test_local_tool_never_calls_online_provider(self):
        result = await self.client().request(LOCAL_SEARCH, query="private result", rounds=1)
        self.assertIn("Local", result["citations"])
        self.library.citation_map.assert_called_once_with("private result", 5, rounds=1)
        self.remote.assert_not_called()

    async def test_full_local_results_skip_public_search(self):
        self.library.citation_map.return_value = {f"Key{i}": {"title": f"Local {i}"} for i in range(6)}
        with patch.object(MCPClient, "for_node", return_value=self.client()):
            result = await LiteratureAgent().search(self.ctx)
        self.assertEqual(len(result["citations"]), 6)
        self.remote.assert_not_called()
        self.assertEqual(result["notices"], [])

    async def test_one_session_per_node_and_permissions_per_call(self):
        client = self.client()
        with patch.object(client.server, "server", wraps=client.server.server) as factory:
            async with client.session() as request:
                for word in ("a", "b"):
                    await request(LOCAL_SEARCH, query=word)
                with self.assertRaises(GatewayError):
                    await request(PUBLIC_SEARCH, query="not in the outline")
            factory.assert_called_once()
            self.remote.assert_not_called()
        with patch.object(MCPClient, "for_node", return_value=client):
            await LiteratureAgent().search(self.ctx)
        self.remote.assert_called_once_with("sparse routing", 5, cutoff="2024-01")

    async def test_external_tool_is_metadata_only_and_does_not_read_local_index(self):
        response = await self.client().request(PUBLIC_SEARCH, query="sparse routing")
        self.remote.assert_called_once_with("sparse routing", 5, cutoff="2024-01")
        self.library.citation_map.assert_not_called()
        record = response["citations"]["Public"]
        self.assertEqual(record["verification"], "metadata_only")
        self.assertFalse(record["evidence"])

    async def test_online_requires_opt_in_role_declared_terms_and_availability(self):
        for role, enabled, terms, tools in [
            ("search", False, ["sparse routing"], None),
            ("supplement", True, ["sparse routing"], None),
            ("search", True, [], None),
            ("search", True, ["sparse routing"], frozenset({LOCAL_SEARCH})),
            ("search", True, ["different term"], None),
            ("write", True, ["sparse routing"], None),
        ]:
            with self.subTest(role=role, enabled=enabled, terms=terms, tools=tools):
                self.ctx.node = role
                self.ctx.inputs["online_search"] = enabled
                self.ctx.results["outline"]["queries"] = terms
                self.ctx.tools = tools
                with self.assertRaises(GatewayError) as denied:
                    await self.client().request(PUBLIC_SEARCH, query="sparse routing")
                self.assertEqual(denied.exception.code, "forbidden")
        self.remote.assert_not_called()

    async def test_cannot_inject_network_mode_user_identity_or_provider(self):
        for name in (LOCAL_SEARCH, PUBLIC_SEARCH):
            with self.assertRaises(GatewayError) as result:
                await self.client().request(name, query="sparse routing", user="other", online=True)
            self.assertEqual(result.exception.code, "invalid_request")
        self.remote.assert_not_called()
        self.library.citation_map.assert_not_called()

    async def test_empty_outline_never_sends_fallback_goal(self):
        self.ctx.results["outline"]["queries"] = []
        with patch(
            "research_core.literature.paper_search_service.FreePaperSearch.search",
            side_effect=AssertionError("private query escaped"),
        ):
            result = await LiteratureAgent().search(self.ctx)
        self.assertEqual(result["queries"], [])
        self.library.citation_map.assert_called_once_with("private goal", 6, rounds=0)

    async def test_recovery_preserves_private_text_and_local_evidence(self):
        project = Project(self.root / "state", settings=Settings(model=MODEL))
        materials = self.root / "fixture"
        prepare(materials, "wrong_reference")
        data = project.from_folder(materials, language="en", online_search=True)
        with Offline("wrong_reference", latency=0).providers():
            with patch(
                "research_core.literature.paper_search_service.FreePaperSearch.search", return_value=[]
            ) as online:
                state = await project.run("repair", data)
        self.assertEqual(state["status"], "completed", state["reason"])
        self.assertIn("supplement:1", state["nodes"])
        online.assert_called_once_with(QUERY, data["cutoff"])
        calls = [
            row["operation"]
            for row in project.trace("repair")["events"]
            if row["event"] == "attempt" and row["kind"] == "tool"
        ]
        self.assertEqual(calls.count(LOCAL_SEARCH), 2)
        self.assertEqual(calls.count(PUBLIC_SEARCH), 1)
        self.assertTrue(state["results"]["review"]["audit"][0]["supported"])

    async def test_empty_assignment_denies_every_role_capability(self):
        self.ctx.tools = frozenset()
        self.ctx.node = "review"
        client = self.client()
        for tool, args in (
            ("analyze_experiment", {"values": [1]}),
            ("query_database", {"cite_key": "x"}),
        ):
            self.assertFalse(client.available(tool))
            with self.assertRaises(GatewayError) as denied:
                await client.request(tool, **args)
            self.assertEqual(denied.exception.code, "forbidden")

    async def test_long_local_request_preserves_all_keywords(self):
        project = Project(self.root)
        assistant = project.assistant("long")
        turn = assistant.preview("检索论文 " + "神经网络" * 140, use_model=False)
        self.assertEqual(turn["intent"], "search")
        with patch.object(project.library, "search", return_value=[]) as search:
            result = await assistant.execute(turn["version"])
        self.assertGreater(len(result["query"]), 500)
        self.assertEqual(result["query"], search.call_args.args[0])
        self.remote.assert_not_called()

    async def test_external_key_collision_does_not_replace_original_evidence(self):
        local = {
            "title": "Local",
            "doi": "10.1000/local",
            "paper_id": "original",
            "version": "v1",
            "evidence": [{"evidence_id": "here", "page": 4}],
        }
        self.library.citation_map.return_value = {"Public": local}
        client = self.client()
        with patch.object(MCPClient, "for_node", return_value=client):
            result = await LiteratureAgent().search(self.ctx)
        self.remote.assert_called_once()
        self.assertEqual(result["citations"]["Public"], {**local, "citation_key": "Public"})

    async def test_discovery_availability_separates_cached_results(self):
        project = Project(self.root / "state", settings=Settings(model=MODEL, approvals=("evidence",)))
        materials = self.root / "fixture"
        prepare(materials, "supplied")
        inputs = project.from_folder(materials, language="en", online_search=True)
        with (
            Offline("supplied", latency=0).providers(),
            patch(
                "research_core.literature.paper_search_service.FreePaperSearch.search", return_value=[]
            ) as online,
        ):
            project.workflow.supervisor.available = lambda tool: tool != PUBLIC_SEARCH
            restricted = await project.run("restricted", inputs)
            online.assert_not_called()
            project.workflow.supervisor.available = lambda tool: True
            enabled = await project.run("enabled", inputs)
            online.assert_called_once()
            again = await project.run("again", inputs)
            online.assert_called_once()
        self.assertNotEqual(
            enabled["nodes"]["search"]["input_version"], restricted["nodes"]["search"]["input_version"]
        )
        self.assertEqual(again["nodes"]["search"]["status"], "cached")
