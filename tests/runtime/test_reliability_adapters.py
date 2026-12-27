"""Exercise production model, plot, search and OTLP adapters at mock boundaries."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import tempfile
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from PIL import Image

from research_core.literature.http_client import LiteratureHTTP, SearchError
from research_core.llm.providers.deepseek import chat, get_deepseek_client, structured_call
from research_core.llm.providers.qwen_image import generate_image_with_qwen
from research_core.runtime.reliability import (
    ContextExecutor,
    GatewayError,
    call,
    dashboard,
    execution_scope,
    flush_traces,
    record_outcome,
    stats,
    write_slot,
)


class Failure(Exception):
    def __init__(self, code):
        super().__init__("UPSTREAM_MESSAGE sk-never-log private-prompt")
        self.status_code = code
        self.body = {"type": "overloaded"}
        self.response = SimpleNamespace(headers={}, json=lambda: {
            "error": self.body, "usage": {"prompt_tokens": 3, "completion_tokens": 2},
        })


def reply(text):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=7, total_tokens=17),
    )


def picture():
    stream = BytesIO()
    Image.new("RGB", (9, 9), "blue").save(stream, "PNG")
    encoded = base64.b64encode(stream.getvalue()).decode()
    data = {"output": {"choices": [{"message": {"content": [
        {"image": "data:image/png;base64," + encoded}
    ]}}]}}
    return SimpleNamespace(status_code=200, headers={}, json=lambda: data)


@contextmanager
def endpoint(respond):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            packet = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            code, content = respond(self.path, self.headers, packet)
            body = json.dumps(content).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        try:
            yield "http://127.0.0.1:" + str(server.server_port)
        finally:
            server.shutdown()
            thread.join(2)


@contextmanager
def collector(code=200):
    """Use the same assertions in-memory and on an optional loopback HTTP socket."""
    received = []
    if os.getenv("PO_TEST_LOOPBACK") != "1":
        def receive(url, *, json, headers, timeout, allow_redirects):
            assert not allow_redirects
            received.append((url.removeprefix("http://127.0.0.1:3000"), headers, json))
            return SimpleNamespace(status_code=code, content=b"{}", json=lambda: {})

        with patch("requests.post", side_effect=receive):
            yield received
        return

    def respond(path, headers, data):
        received.append((path, headers, data))
        return code, {}

    with endpoint(respond) as url, patch.dict(os.environ, {"LANGFUSE_BASE_URL": url}):
        yield received


class ProductionCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.root = Path(temporary.name)
        self.addCleanup(temporary.cleanup)
        env = patch.dict(os.environ, {
            "ALIYUN_API_KEY": "sk-never-log",
            "DEEPSEEK_BASE_URL": "https://example.invalid/v1",
            "QWEN_IMAGE_BASE_URL": "https://example.invalid/api/v1",
            "ORCHESTRA_PRICES_JSON": json.dumps({
                "writer": {"input": 1, "output": 2},
                "backup": {"input": 1, "output": 1}, "image": {"image": .02},
            }),
            "ORCHESTRA_MODEL_MAX_OUTPUT": "128",
            "ORCHESTRA_FALLBACK_MODELS_JSON": "{}",
            "ORCHESTRA_LIMITS_JSON": '{"model":{"backoff":0},"search":{"backoff":0}}',
            "LANGFUSE_BASE_URL": "", "LANGFUSE_HOST": "",
            "LANGFUSE_SECRET_KEY": "", "LANGFUSE_PUBLIC_KEY": "", "LANGFUSE_PROJECT_ID": "",
            "LANGFUSE_TRACING_ENABLED": "true", "LITERATURE_CACHE_DIR": "",
        })
        env.start()
        self.addCleanup(env.stop)
        get_deepseek_client.cache_clear()
        self.addCleanup(get_deepseek_client.cache_clear)

    def scope(self, task="private-task", project="private-project", **kwargs):
        return execution_scope(self.root, task, "private-user", project, "write:unpublished", **kwargs)

    def detail(self):
        return stats(self.root, "private-task", "private-user", "private-project")

    def outcome(self, status="completed"):
        record_outcome(self.root, "private-task", "private-user", "private-project",
                       status=status, elapsed=1.2)
        self.assertTrue(flush_traces())


class ProviderTests(ProductionCase):
    def test_validates_each_structured_attempt_once_and_accounts_for_both(self):
        validate = Mock(wraps=json.loads)
        success = reply("false")
        # Some compatible responses keep usage in the raw body.
        success.body = {"usage": success.usage}
        success.usage = None
        with self.scope(), patch.object(
            get_deepseek_client().chat.completions, "create", side_effect=[reply("invalid"), success]
        ) as send:
            result = structured_call("writer", "intent", "rules", "input", validate, 64)
        self.assertIs(result, False)
        self.assertEqual(send.call_count, 2)
        self.assertEqual([item.args for item in validate.call_args_list], [("invalid",), ("false",)])
        detail = self.detail()
        self.assertEqual((detail["attempts"], detail["retries"], detail["tokens"]), (2, 1, 34))
        self.assertEqual(detail["estimated"], 0)
        self.assertAlmostEqual(detail["cost"], 48 / 1e6)

    def test_invalid_provider_url_keeps_local_errors_and_workflow_codes(self):
        with patch.dict(os.environ, {"DEEPSEEK_BASE_URL": "invalid", "QWEN_IMAGE_BASE_URL": "invalid"}):
            for invoke in (chat, generate_image_with_qwen):
                with self.assertRaises(ValueError):
                    invoke("test")
                with self.scope(), self.assertRaises(GatewayError) as error:
                    invoke("test")
                self.assertEqual(error.exception.code, "invalid_request")
        self.assertEqual(self.detail()["attempts"], 0)

    def test_configuration_error_does_not_open_a_connection_or_reserve_a_write(self):
        with patch("socket.socket.connect") as network, patch.dict(os.environ, {
            "ALIYUN_API_KEY": "", "DASHSCOPE_API_KEY": "", "DEEPSEEK_API_KEY": "",
        }), self.scope():
            for invoke in (chat, generate_image_with_qwen):
                with self.assertRaises(GatewayError) as absent:
                    invoke("private-prompt")
                self.assertEqual(absent.exception.code, "authentication")
            network.assert_not_called()
        self.assertFalse(self.detail()["pending_writes"])
        self.assertEqual(self.detail()["attempts"], 0)

    def test_sdk_retries_disabled_and_retry_usage_included(self):
        if os.getenv("PO_TEST_LOOPBACK") == "1":
            received = []

            def respond(path, headers, data):
                received.append((path, headers, data))
                if len(received) < 3:
                    return 503, Failure(503).response.json()
                return 200, {
                    "object": "chat.completion", "model": "writer", "created": 1000, "id": "example",
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": "text"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 7, "total_tokens": 17},
                }

            with endpoint(respond) as url, patch.dict(os.environ, {"DEEPSEEK_BASE_URL": url + "/v1"}):
                with self.scope(max_cost=.1):
                    self.assertEqual(get_deepseek_client().max_retries, 0)
                    self.assertEqual(chat("private-prompt", "writer")[0], "text")
            self.assertEqual([path for path, _, _ in received], ["/v1/chat/completions"] * 3)
            self.assertEqual(received[0][2]["max_tokens"], 128)
        else:
            client = get_deepseek_client()
            self.assertEqual(client.max_retries, 0)
            with self.scope(max_cost=.1), patch.object(
                client.chat.completions, "create", side_effect=[Failure(503), Failure(503), reply("text")]
            ) as create:
                self.assertEqual(chat("private-prompt", "writer")[0], "text")
                self.assertEqual(create.call_count, 3)
                self.assertEqual(create.call_args.kwargs["max_tokens"], 128)
                self.assertGreater(create.call_args.kwargs["timeout"], 0)
        d = self.detail()
        self.assertEqual((d["attempts"], d["tokens"], d["retries"]), (3, 27, 2))
        self.assertAlmostEqual(d["cost"], (2 * (3 + 2 * 2) + 10 + 7 * 2) / 1e6)
        self.assertEqual((d["estimated"], d["unpriced"]), (0, 0))

    def test_authorized_backup_only_for_exact_project_and_model(self):
        os.environ["ORCHESTRA_FALLBACK_MODELS_JSON"] = json.dumps({
            "private-user": {"private-project": {"writer": "backup"}},
        })

        def create(**kwargs):
            if kwargs["model"] == "writer":
                raise Failure(503)
            return reply("approved")

        with patch.object(get_deepseek_client().chat.completions, "create", side_effect=create) as upstream:
            with self.scope(project="other"), self.assertRaises(GatewayError):
                chat("private-prompt", "writer")
            self.assertEqual([c.kwargs["model"] for c in upstream.call_args_list], ["writer"] * 3)
            with self.scope():
                self.assertEqual(chat("private-prompt", "writer")[0], "approved")
            self.assertEqual(upstream.call_args_list[-1].kwargs["model"], "backup")
            self.assertEqual(self.detail()["degradations"][0]["operation"], "approved_backup")

    def test_fail_closed_for_unknown_price_and_no_fake_cost_without_budget(self):
        with patch.object(get_deepseek_client().chat.completions, "create", return_value=reply("text")) as create:
            with self.scope(max_cost=10), self.assertRaises(GatewayError) as failure:
                chat("private-prompt", "unpriced")
            self.assertEqual(failure.exception.code, "budget")
            create.assert_not_called()
            with self.scope():
                chat("private-prompt", "unpriced")
            create.assert_called_once()
            self.assertEqual(self.detail()["unpriced"], 1)

    def test_qwen_round_receipt_survives_prompt_variation(self):
        with patch("requests.post", return_value=picture()) as post:
            for prompt in ["a", "b"]:
                with self.scope(version="static-input"), write_slot("figure1", 0):
                    generate_image_with_qwen(prompt, "image")
            self.assertEqual(post.call_count, 1)
            with self.scope(version="static-input"), write_slot("figure1", 1):
                generate_image_with_qwen("second round", "image")
            self.assertEqual(post.call_count, 2)
            self.assertEqual(self.detail()["cost"], .04)
        with self.scope(version="new-input"), write_slot("figure1", 1), patch(
            "requests.post", side_effect=requests.Timeout
        ) as post:
            for _ in range(2):
                with self.assertRaises(GatewayError) as error:
                    generate_image_with_qwen("interrupted", "image")
                self.assertEqual(error.exception.code, "uncertain_write")
            post.assert_called_once()

    def test_literature_retries_cache_and_project_isolation(self):
        provider = LiteratureHTTP(ttl=120)

        def fetch():
            return provider.fetch("arxiv", "https://example.invalid/query", {"q": "private-prompt"},
                                  lambda r: r.json(), headers={"Authorization": "sk-never-log"})

        failure = SimpleNamespace(status_code=503, headers={})
        success = SimpleNamespace(status_code=200, headers={}, json=lambda: ["public"])
        with patch.dict("research_core.literature.http_client.INTERVALS", {"arxiv": 0}), patch(
            "requests.get", side_effect=[failure, failure, success, failure, failure, failure],
        ) as remote:
            with self.scope(), ContextExecutor(4) as pool:
                self.assertEqual([future.result(2) for future in [pool.submit(fetch) for _ in range(4)]],
                                 [["public"]] * 4)
            self.assertEqual(remote.call_count, 3)
            with self.scope(project="other"), self.assertRaises(SearchError):
                fetch()
            self.assertEqual(remote.call_count, 6)
            with self.scope():
                self.assertEqual(fetch(), ["public"])
            self.assertEqual(remote.call_count, 6)
            self.assertEqual(self.detail()["retries"], 2)
            for location in self.root.rglob("*.sqlite"):
                self.assertNotIn(b"sk-never-log", location.read_bytes())


class TraceTests(ProductionCase):
    def configure(self, mode):
        os.environ.update({
            "LANGFUSE_BASE_URL": "http://127.0.0.1:3000",
            "LANGFUSE_PROJECT_ID": "project-id" if mode == "bearer" else "",
            "LANGFUSE_PUBLIC_KEY": "pk-lf-id" if mode == "basic" else "",
            "LANGFUSE_SECRET_KEY": "sk-lf-secret",
        })

    def test_export_failed_trace_contains_all_attempts_and_no_material(self):
        self.configure("bearer")
        with collector() as received, patch.object(
            get_deepseek_client().chat.completions, "create", side_effect=Failure(503)
        ):
            with self.assertRaises(GatewayError), self.scope():
                call("tool", "mcp", "search_knowledge_base", lambda: "secret paper")
                chat("private-prompt", "writer")
            self.outcome("failed")
        self.assertEqual(self.detail()["trace_export"], "ok")
        self.assertEqual(len(received), 1)
        path, headers, payload = received[0]
        self.assertEqual(path, "/api/public/otel/v1/traces")
        self.assertEqual(headers["Authorization"], "Bearer sk-lf-secret")
        self.assertEqual(headers["langfuse-project-id"], "project-id")
        self.assertEqual(headers["x-langfuse-ingestion-version"], "4")
        for private in ("private-prompt", "private-task", "private-user", "secret paper",
                        "private-project", "unpublished", "sk-never-log", "sk-lf-secret", "UPSTREAM_MESSAGE"):
            self.assertNotIn(private, json.dumps(payload))
            self.assertNotIn(private.encode(), (self.root / ".service" / "runtime.db").read_bytes())
        resource = payload["resourceSpans"][0]
        self.assertIn({"key": "service.name", "value": {"stringValue": "paperpilot"}},
                      resource["resource"]["attributes"])
        self.assertEqual(resource["scopeSpans"][0]["scope"]["name"], "paperpilot")
        spans = resource["scopeSpans"][0]["spans"]
        self.assertEqual({s["traceId"] for s in spans}, {self.detail()["trace_id"]})
        root, = [s for s in spans if "parentSpanId" not in s]
        self.assertEqual(root["name"], "paperpilot")
        agent, = [s for s in spans if s.get("parentSpanId") == root["spanId"]]
        self.assertEqual(root["status"]["code"], 2)
        children = [s for s in spans if s.get("parentSpanId") == agent["spanId"]]
        self.assertTrue(any("search_knowledge_base" in s["name"] for s in children))
        observed = [{a["key"]: a["value"]["stringValue"] for a in s["attributes"]}
                    for s in children if s["name"].endswith(".chat")]
        self.assertEqual(len(observed), 3)
        self.assertEqual({attrs["langfuse.observation.metadata.attempt"] for attrs in observed},
                         {"1", "2", "3"})
        cost = sum(json.loads(attrs["langfuse.observation.cost_details"])["total"] for attrs in observed)
        self.assertAlmostEqual(self.detail()["cost"], cost)
        self.assertAlmostEqual(cost, 21 / 1e6)
        self.assertEqual(self.detail()["tokens"], 15)

    def test_real_workflow_links_failed_node_to_retries_and_delivery(self):
        from research_core.config.settings import Settings
        from research_core.services.project_service import Project

        self.configure("bearer")
        project = Project(self.root, "private-user", "private-project", settings=Settings(model="writer"))
        inputs = project.inputs("private-prompt", "A 42 and B 45")
        with collector() as received, patch.object(
            get_deepseek_client().chat.completions, "create",
            side_effect=[Failure(503), Failure(503), reply("malformed model output")],
        ):
            state = asyncio.run(project.run("private-task", inputs))
            self.assertTrue(flush_traces())
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["nodes"]["outline"]["status"], "failed")
        details = project.trace("private-task")
        attempts = [e for e in details["events"] if e["event"] == "attempt"]
        self.assertEqual([e["http_status"] for e in attempts], [503, 503, None])
        self.assertEqual({e["node"] for e in attempts}, {"outline"})
        self.assertEqual(len({e["call_id"] for e in attempts}), 1)
        self.assertEqual((state["budget"]["retries"], details["tokens"]), (2, 27))
        self.assertAlmostEqual(state["budget"]["cost"], 38 / 1e6)
        self.assertEqual(project.export(state)["trace_id"], details["trace_id"])
        spans = received[0][2]["resourceSpans"][0]["scopeSpans"][0]["spans"]
        self.assertEqual({span["traceId"] for span in spans}, {details["trace_id"]})
        self.assertEqual(len([s for s in spans if s["name"].endswith(".chat")]), 3)
        self.assertFalse(any(s in json.dumps(spans) for s in ("private-prompt", "malformed model output")))

    @unittest.skipUnless(shutil.which("pdflatex") and shutil.which("bibtex"), "requires TeX")
    def test_real_workflow_finishes_with_unavailable_collector(self):
        from benchmarks.offline import MODEL, Offline, prepare
        from research_core.config.settings import Settings
        from research_core.services.project_service import Project

        folder = self.root / "inputs"
        prepare(folder, "supplied")
        project = Project(self.root, "private-user", "private-project", settings=Settings(model=MODEL))
        with Offline("supplied", latency=0).providers(), patch(
            "requests.post", side_effect=requests.ConnectionError("collector offline")
        ), self.assertLogs("research_core.runtime.telemetry", level="WARNING"):
            self.configure("bearer")
            inputs = project.from_folder(folder, language="en", online_search=True)
            state = asyncio.run(project.run("private-task", inputs))
            self.assertTrue(flush_traces())
        self.assertEqual(state["status"], "completed", state["reason"])
        self.assertTrue(Path(state["results"]["compile"]["pdf"]).read_bytes().startswith(b"%PDF"))
        detail = project.trace("private-task")
        self.assertEqual(detail["trace_export"], "unavailable")
        self.assertEqual(detail["tokens"], state["budget"]["tokens"])
        events = {e["id"]: e for e in detail["events"]}
        database = next(e for e in events.values() if e["operation"] == "paper_lookup")
        mcp = events[database["parent"]]
        self.assertEqual(mcp["operation"], "query_database")
        self.assertEqual(events[mcp["parent"]]["node"], "review")

    def test_basic_auth_and_rejected_export_visible_without_stopping_work(self):
        self.configure("basic")
        with collector(401) as received:
            with self.scope():
                self.assertEqual(call("model", "demo", "chat", lambda: "text"), "text")
            self.outcome()
        auth = base64.b64encode(b"pk-lf-id:sk-lf-secret").decode()
        self.assertEqual(received[0][1]["Authorization"], "Basic " + auth)
        self.assertEqual(self.detail()["trace_export"], "authentication")
        self.assertEqual(dashboard(self.root)["success_rate"], 1.)
        self.assertTrue(any("鉴权" in alert for alert in dashboard(self.root)["alerts"]))

    def test_unavailable_collector_does_not_abort_writing(self):
        self.configure("bearer")
        with patch("requests.post", side_effect=requests.ConnectionError("private error")), \
                self.assertLogs("research_core.runtime.telemetry", level="WARNING") as logs:
            self.outcome("failed")
            with self.scope():
                self.assertEqual(call("model", "demo", "chat", lambda: "paper"), "paper")
            self.outcome()
        self.assertEqual(self.detail()["trace_export"], "unavailable")
        self.assertNotIn("private error", str(logs.output))
        self.assertEqual(dashboard(self.root)["success_rate"], 1.)

    def test_export_opt_in_and_reject_insecure_destination(self):
        with patch("requests.post") as send:
            self.outcome()
            self.assertIsNone(self.detail()["trace_export"])
            self.configure("bearer")
            os.environ["LANGFUSE_BASE_URL"] = "http://example.invalid"
            self.outcome()
            self.assertEqual(self.detail()["trace_export"], "invalid_config")
            send.assert_not_called()

    def test_dashboard_filters_p95_latest_outcome_and_alerts(self):
        for i, status in enumerate(["completed", "failed", "draft", "expired", "waiting"]):
            record_outcome(self.root, str(i), "a", "study", status, 1 + i)
        record_outcome(self.root, "0", "b", "study", "completed", 25)
        panel = dashboard(self.root, "a", "study")
        self.assertEqual(panel["tasks"], 4)
        self.assertEqual(panel["success_rate"], .25)
        self.assertEqual(panel["p95_ms"], 4000.)
        self.assertEqual(panel["degradation_rate"], .25)
        self.assertTrue(panel["alerts"])
        self.assertEqual(dashboard(self.root, "b", "study")["success_rate"], 1.)
        record_outcome(self.root, "2", "a", "study", "completed", .5)
        panel = dashboard(self.root, "a", "study")
        self.assertFalse(panel["alerts"])
        self.assertEqual(panel["success_rate"], .5)

    def test_dashboard_includes_prior_active_work_but_not_approval_wait(self):
        now = time.time()
        with patch("time.time", return_value=now - 7200):
            record_outcome(self.root, "x", "alice", "study", "waiting", 5.)
        record_outcome(self.root, "x", "alice", "study", "paused", 0.)
        record_outcome(self.root, "x", "alice", "study", "completed", 2.)
        panel = dashboard(self.root, "alice", "study")
        self.assertEqual(panel["tasks"], 1)
        self.assertEqual(panel["p95_ms"], 7000.)


if __name__ == "__main__":
    unittest.main()
