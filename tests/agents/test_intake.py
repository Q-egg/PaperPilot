"""Black-box turns, provider failure injection, persistent sessions and dispatch."""
import asyncio
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks.offline import MODEL, Offline, prepare
from research_core.__main__ import main
from research_core.agents.intent_agent import rules
from research_core.config.settings import Settings
from research_core.memory.short_term_memory import SessionMemory
from research_core.services.project_service import Project, delivery


def reply(obj):
    raw = json.dumps(obj, ensure_ascii=False) if isinstance(obj, dict) else obj
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=raw), finish_reason="stop")],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=7))


def error(status):
    exc = RuntimeError()
    exc.status_code = status
    return exc


INTENT = {"intent": "search", "section": "", "confidence": .94}
REWRITE = {"prompt": "检索矮星系形成研究的原始论文，标明出处。", "keywords": ["矮星系", "形成"]}


class IntakeTests(unittest.TestCase):
    def setUp(self):
        home = self.enterContext(TemporaryDirectory())
        self.root = Path(home)
        self.enterContext(patch.dict(os.environ, {
            "ALIYUN_API_KEY": "fixture", "DEEPSEEK_BASE_URL": "https://fixture.invalid/v1",
            "ORCHESTRA_LIMITS_JSON": json.dumps({"model": {"backoff": .001}}),
            "ORCHESTRA_PRICES_JSON": "{}", "LANGFUSE_TRACING_ENABLED": "false",
        }))
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("no remote calls")))
        self.p = Project(self.root, settings=Settings(model=MODEL))
        self.a = self.p.assistant("main")

    def model(self, replies):
        api = self.enterContext(patch("research_core.llm.providers.deepseek.get_deepseek_client"))
        send = api.return_value.chat.completions.create
        send.side_effect = replies
        return send

    def test_bilingual_routes_negation_and_ambiguity(self):
        for text, intent, target in [
            ("帮我写一篇路由算法的完整论文", "paper", ""),
            ("不用画图，只润色结论", "section", "conclusion"),
            ("Draft the related work section", "section", "related"),
            ("Find papers about robotics", "search", ""),
            ("核对实验章节的指标和图表是否一致", "verify", ""),
            ("Plot the latency curves", "plot", ""),
            ("先查找论文然后画出柱状图", "clarify", ""),
            ("处理一下", "clarify", ""),
        ]:
            result = rules(text)
            self.assertEqual((result.intent, result.section), (intent, target), text)

    def test_recent_turns_restart_isolation_and_conflict(self):
        first = self.a.preview("改写引言，保留所有引用", use_model=False)
        other = Project(self.root).assistant("main")
        next_turn = other.preview("再短一点", use_model=False)
        self.assertEqual(next_turn["section"], "introduction")
        self.assertIn("保留所有引用", next_turn["prompt"])
        with self.assertRaises(ValueError):
            other.latest(first["version"])
        for p, thread in [(self.p, "other"), (Project(self.root, project="else"), "main"),
                          (Project(self.root, user="else"), "main")]:
            self.assertEqual(p.assistant(thread).history(), [])
        self.assertFalse(self.p.memory.list())
        self.a.clear()
        self.assertEqual(other.history(), [])
        with self.assertRaises(ValueError):
            other.latest(next_turn["version"])

    def test_session_window_expiry_and_compare_and_set(self):
        now = [10.]
        store = SessionMemory(self.root, "u", "p", ttl=12, window=2, clock=lambda: now[0])
        ver = ""
        for i in range(4):
            ver = store.append("a", i, expected_version=ver)
        self.assertEqual(store.read("a")[1], [2, 3])
        with self.assertRaises(ValueError):
            store.append("a", 99, expected_version="")
        now[0] += 13
        self.assertEqual(store.read("a"), ("", []))
        store.clear("b")
        with self.assertRaises(ValueError):
            store.append("b", 42, expected_version="")

    def test_non_retryable_authentication_never_sends_second_prompt(self):
        send = self.model([error(401)])
        result = self.a.preview("检索矮星系形成研究")
        self.assertEqual(send.call_count, 1)
        self.assertEqual((result["source"], result["rewrite_source"]), ("rule", "template"))
        self.assertEqual(result["reason"], "authentication")

    def test_independent_model_calls_and_transient_recovery(self):
        send = self.model([error(503), error(503), reply(INTENT), reply(REWRITE)])
        turn = self.a.preview("检索矮星系论文")
        self.assertEqual(turn["source"], "model")
        self.assertEqual(turn["rewrite_source"], "model")
        self.assertEqual(turn["usage"]["retries"], 2)
        self.assertEqual(turn["usage"]["attempts"], 4)
        self.assertEqual([a.kwargs["max_tokens"] for a in send.call_args_list], [160, 160, 160, 512])
        self.assertNotIn("confidence", str(send.call_args_list[-1].kwargs["messages"]))
        self.assertNotIn("矮星系", str(self.p.trace(turn["request_id"])))

    def test_low_confidence_does_not_dispatch(self):
        send = self.model([reply(dict(INTENT, confidence=.41, question="具体要查什么？"))])
        result = self.a.preview("帮我查一个")
        self.assertEqual(result["intent"], "clarify")
        self.assertEqual(send.call_count, 1)
        with self.assertRaises(ValueError):
            asyncio.run(self.a.execute(result["version"]))
        self.assertEqual(self.p.tasks(), [])

    def test_malformed_model_output_is_counted_bounded_and_recoverable(self):
        send = self.model([reply("oops"), reply(dict(INTENT, confidence=True)),
                           reply(dict(INTENT, intent="execute_sql")), reply(REWRITE)])
        result = self.a.preview("检索矮星系论文")
        self.assertEqual(send.call_count, 4)
        self.assertEqual(result["source"], "rule")
        self.assertEqual(result["rewrite_source"], "model")
        self.assertEqual(result["reason"], "invalid_output")
        self.assertEqual(result["usage"]["tokens"], 68)

    def test_numeric_constraints_guarded_with_template_fallback(self):
        invalid = dict(REWRITE, prompt="在全部论文中找出 78% 的准确率。")
        send = self.model([reply(INTENT)] + [reply(invalid)] * 3)
        result = self.a.preview("帮忙查找准确率达到 97% 的研究，不要编造。")
        self.assertEqual((send.call_count, result["rewrite_source"]), (4, "template"))
        self.assertIn("97%", result["prompt"])
        self.assertNotIn("78%", result["prompt"])
        self.assertIn("不要编造", result["prompt"])

    def test_rewrite_breaker_does_not_block_intent(self):
        os.environ["ORCHESTRA_LIMITS_JSON"] = json.dumps(
            {"model": {"backoff": .001, "min_samples": 3, "cooldown": 15}})
        send = self.model([reply(INTENT), error(503), error(503), error(503), reply(INTENT)])
        first = self.a.preview("搜索星系论文")
        self.assertEqual(first["rewrite_reason"], "unavailable")
        second = self.a.preview("检索恒星形成")
        self.assertEqual((second["source"], second["rewrite_reason"]), ("model", "circuit_open"))
        self.assertEqual(send.call_count, 5)

    def test_intent_breaker_leaves_rewriter_available(self):
        os.environ["ORCHESTRA_LIMITS_JSON"] = json.dumps(
            {"model": {"backoff": .001, "min_samples": 3, "cooldown": 15}})
        send = self.model([TimeoutError(), TimeoutError(), TimeoutError(), reply(REWRITE), reply(REWRITE)])
        first = self.a.preview("检索矮星系形成")
        second = self.a.preview("检索矮星系形成")
        self.assertEqual(first["reason"], "timeout")
        self.assertEqual((second["reason"], second["rewrite_source"]), ("circuit_open", "model"))
        self.assertEqual(send.call_count, 5)

    def test_budget_blocks_unknown_price(self):
        send = self.model([])
        p = Project(self.root, settings=Settings(model=MODEL, max_cost=.001))
        proposal = p.assistant("limited").preview("查找文献")
        self.assertEqual(proposal["reason"], "budget")
        send.assert_not_called()

    def test_memory_edit_invalidates_proposal(self):
        turn = self.a.preview("搜索星系论文", use_model=False)
        self.p.memory.remember("只采用原始来源", "author")
        with self.assertRaisesRegex(ValueError, "长期记忆"):
            asyncio.run(self.a.execute(turn["version"]))

    def test_rewrite_does_not_broaden_source_or_relax_strict_bound(self):
        from research_core.agents.rewrite_agent import _parse
        for original, prompt in [
            ("只对照附件", "只对照附件，同时核对实验记录。"),
            ("少于2500字", "起草论文，不超过2500字。"),
            ("under 500 words", "Draft at most 500 words."),
            (r"请核实 \cite{Green}", "请核查对应文献是否存在。"),
        ]:
            with self.assertRaises(ValueError):
                _parse(json.dumps(dict(prompt=prompt, keywords=[])), original, original)

    def test_rewrite_keeps_original_constraints_at_execution(self):
        self.model([reply(dict(INTENT, intent="paper")), reply(dict(prompt="根据实验内容撰写论文初稿。", keywords=[]))])
        turn = self.a.preview("请写一篇中文论文，优先介绍设备限制。")
        self.assertIn("优先介绍设备限制", self.a.instruction(turn))
        self.assertIn("论文初稿", self.a.instruction(turn))

    def test_session_snapshots_are_not_shared_with_judge_or_unrelated_thread(self):
        from benchmarks.judge_rewrites import live_judge
        self.a.preview("查找仅存在于私有会话的材料", use_model=False)
        good = reply(dict(intent=2, scope=2, utility=2, note="目标与约束一致"))
        send = self.model([good, good])
        results = live_judge([{"key": key, "request": key, "candidate": key + "-rewrite"}
                              for key in ("alpha_request", "beta_request")])
        self.assertTrue(all(row["passed"] for row in results["rows"]))
        for i, name in enumerate(("alpha_request", "beta_request")):
            messages = send.call_args_list[i].kwargs["messages"]
            self.assertEqual([m["role"] for m in messages], ["system", "user"])
            self.assertEqual(json.loads(messages[-1]["content"]),
                             {"request": name, "candidate": name + "-rewrite"})
            self.assertNotIn("私有会话", str(messages))

    def test_no_private_session_text_or_labels_in_next_request(self):
        self.a.preview("帮我写一篇旧主题的论文", use_model=False)
        send = self.model([reply(INTENT), reply(REWRITE)])
        self.p.assistant("clean").preview("检索矮星系论文")
        for call in send.call_args_list:
            self.assertNotIn("旧主题", call.kwargs["messages"][-1]["content"])
            self.assertNotIn("keep", json.loads(call.kwargs["messages"][-1]["content"]))

    def test_request_cannot_replace_a_session_that_was_cleared_during_inference(self):
        def upstream(*args, **kwargs):
            self.a.clear()
            return reply(dict(INTENT, intent="clarify"))
        self.model(upstream)
        with self.assertRaisesRegex(ValueError, "会话已变化"):
            self.a.preview("处理一下这个")
        self.assertEqual(self.a.history(), [])

    def test_limits_stop_excessive_requests_before_inference(self):
        send = self.model([])
        for text in ["", " " * 3, "长" * 2001]:
            with self.assertRaises(ValueError):
                self.a.preview(text)
        send.assert_not_called()

    def test_local_library_and_verification(self):
        raw = self.root / "source"
        prepare(raw, "supplied")
        inputs = self.p.from_folder(raw, language="en")
        turn = self.a.preview("Find papers about sparse routing", use_model=False)
        answer = asyncio.run(self.a.execute(turn["version"]))
        self.assertIn("Lin2024SparseRouting", {x["doc_id"] for x in answer["hits"]})
        with Offline("supplied").providers():
            asyncio.run(self.p.run("one", inputs))
        turn = self.a.preview("核对引文", use_model=False)
        check = asyncio.run(self.a.execute(turn["version"], task="one"))
        self.assertTrue(check["audit"][0]["supported"])
        self.assertFalse(check["issues"])

    def test_real_graph_for_paper_then_single_section_only(self):
        raw = self.root / "source"
        prepare(raw, "automatic")
        inputs = self.p.from_folder(raw, language="en")
        turn = self.a.preview("写一篇关于稀疏路由的论文", use_model=False)
        with Offline("automatic", latency=.001).providers() as model:
            first = asyncio.run(self.a.execute(turn["version"], task="new", language="en",
                                              log=inputs["experimental_log"]))
            self.assertEqual(first["status"], "completed", first["reason"])
            prior = len(model.counts)
            change = self.a.preview("润色方法章节，保留符号", use_model=False)
            with self.assertRaises(ValueError):
                self.a.stage_section(change["version"], "new", 23)
            final = asyncio.run(self.a.execute(change["version"], task="new", expected_version=1))
            self.assertEqual(final["status"], "completed", final["reason"])
            self.assertEqual(sum(op == "write" for op, _, _ in model.counts[prior:]), 1)
            self.p.decide("new", "edit", {"manual": {"method": "Researcher."}})
            with self.assertRaisesRegex(ValueError, "人工保护"):
                self.a.stage_section(change["version"], "new", 3)

    def test_chart_only(self):
        turn = self.a.preview("画出准确率柱状图", use_model=False)
        with Offline("automatic").providers() as model:
            result = asyncio.run(self.a.execute(turn["version"], log="Baseline accuracy: 82%\nRouter accuracy: 91%"))
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue(Path(result["figures"][0]["path"]).is_file())
        self.assertEqual([op for op, _, _ in model.counts], ["plot"])

    def test_verify_pending_edit_uses_visible_text_and_one_audit(self):
        raw = self.root / "manual"
        prepare(raw, "supplied")
        with Offline("supplied").providers():
            asyncio.run(self.p.run("edited", self.p.from_folder(raw, language="en")))
        text = r"Router accuracy was 97\%."
        state = self.p.decide("edited", "edit", {"manual": {"experiments": text}})
        report = delivery(state)
        self.assertTrue(report["pending_recheck"])
        self.assertFalse(report["audit"] or report["files"])
        turn = self.a.preview("核对引文", use_model=False)
        with patch.object(self.p.library, "audit", wraps=self.p.library.audit) as audit:
            answer = asyncio.run(self.a.execute(turn["version"], task="edited"))
        audit.assert_called_once()
        self.assertEqual(audit.call_args.args[0]["experiments"], text)
        self.assertTrue(any(row["section"] == "experiments" for row in answer["issues"]))

    def test_concurrent_chart_dispatch_is_single_flight_and_validates_artifacts(self):
        version = self.a.preview("画出准确率柱状图", use_model=False)["version"]
        log = "Baseline accuracy: 82%\nRouter accuracy: 91%"
        peer = Project(self.root, settings=Settings(model=MODEL)).assistant("main")

        async def submit():
            return await asyncio.gather(*(a.execute(version, log=log) for a in (self.a, peer, self.a)))

        with Offline("automatic").providers() as model:
            a, b, c = asyncio.run(submit())
            self.assertEqual(a, b)
            self.assertEqual(b, c)
            self.assertEqual(a["status"], "completed")
            self.assertEqual([op for op, _, _ in model.counts], ["plot"])
            other = asyncio.run(peer.execute(version, log=log, language="en"))
            self.assertNotEqual(other["figures"][0]["path"], a["figures"][0]["path"])
            Path(a["figures"][0]["path"]).write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "变更"):
                asyncio.run(peer.execute(version, log=log))
            self.assertEqual([op for op, _, _ in model.counts], ["plot", "plot"])

    def test_interrupted_chart_needs_explicit_new_preview(self):
        version = self.a.preview("画出准确率柱状图", use_model=False)["version"]
        with patch.object(self.a, "_render_plot", side_effect=RuntimeError("interrupted")) as render:
            with self.assertRaises(RuntimeError):
                asyncio.run(self.a.execute(version, log="accuracy 80%"))
            with self.assertRaisesRegex(ValueError, "重新生成预览"):
                asyncio.run(self.a.execute(version, log="accuracy 80%"))
            render.assert_called_once()

    def test_cli_session_and_clear(self):
        def invoke(*argv):
            fp = io.StringIO()
            with redirect_stdout(fp):
                self.assertEqual(main(["--root", str(self.root), *argv, "--json"]), 0)
            return json.loads(fp.getvalue())
        r = invoke("assist", "a", "找一下图像检索的论文", "--local")
        self.assertEqual(r["intent"], "search")
        self.assertEqual(invoke("session", "a")["version"], r["version"])
        self.assertEqual(invoke("dispatch", "a", r["version"])["hits"], [])
        self.assertEqual(invoke("session", "a", "--clear")["turns"], [])
