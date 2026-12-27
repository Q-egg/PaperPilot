"""End-to-end LangGraph checks. All external dependencies stay offline."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from pathlib import Path

from research_core.runtime.reliability import GatewayError, call, current_scope
from research_core.workflow import Agent, Planner, Settings, Workflow

MATERIALS = {"goal": "Compare methods", "experimental_log": "A 42, B 45"}


class Handlers:
    def __init__(self):
        self.calls = Counter()
        self.outage = set()
        self.assessments = []

    @property
    def handlers(self):
        return {op: getattr(self, op) for op in
                ("outline", "search", "plot", "write", "review", "revise", "supplement", "compile")}

    def outline(self, ctx):
        self.calls["outline"] += 1
        return {"sections": {"intro": "Earlier work", "method": "Method", "results": "Findings"},
                "dependencies": {"intro": ["search"], "method": [], "results": ["plot"]}}

    def search(self, ctx):
        self.calls["search"] += 1
        if "search" in self.outage:
            raise GatewayError("timeout")
        catalog = ctx.workdir / "catalog.json"
        key = "Smith" + ctx.inputs.get("library_version", "1")
        catalog.write_text(json.dumps({key: "cited paper"}))
        return {"citations": json.loads(catalog.read_text()), "catalog": str(catalog),
                "_files": [str(catalog)]}

    def plot(self, ctx):
        self.calls["plot"] += 1
        if "plot" in self.outage:
            return {"figures": [], "_gaps": ["missing graph"]}
        fig = ctx.workdir / "fig.png"
        fig.write_bytes(b"figure for " + ctx.inputs["goal"].encode())
        return {"figures": [{"path": str(fig), "caption": "chart"}], "_files": [str(fig)]}

    def write(self, ctx):
        self.calls["write:" + ctx.section] += 1
        text = ctx.scope
        if ctx.section == "intro":
            text += str(list(ctx.results["search"]["citations"]))
        if ctx.section == "results":
            text += str(len(ctx.results["plot"]["figures"]))
        return {"text": text}

    def review(self, ctx):
        self.calls["review"] += 1
        if ctx.round < len(self.assessments):
            return self.assessments[ctx.round]
        return {"action": "accept"}

    def supplement(self, ctx):
        self.calls["supplement"] += 1
        assert ctx.results["review"]["action"] == "supplement"
        data = ctx.results["search"]
        data["citations"]["Jones"] = "additional evidence"
        return data

    def revise(self, ctx):
        self.calls["revise:" + ctx.section] += 1
        return {"text": ctx.results["write"][ctx.section]["text"] + " [corrected]"}

    def compile(self, ctx):
        self.calls["compile"] += 1
        if "compile" in self.outage:
            log = ctx.workdir / "build.log"
            log.write_text("LaTeX failed")
            return {"_files": [str(log)], "_gaps": ["compilation failed"]}
        pdf = ctx.workdir / "paper.pdf"
        pdf.write_bytes(b"%PDF-1.0\n" + json.dumps(ctx.results["write"]).encode())
        return {"pdf": str(pdf), "_files": [str(pdf)]}


class WorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fixture = Handlers()
        self.wf = Workflow(self.root, self.fixture.handlers)

    async def test_three_routes_and_fan_in(self):
        both = asyncio.Barrier(2)
        done = set()

        async def wait(ctx):
            await asyncio.wait_for(both.wait(), timeout=1)
            done.add(ctx.node)
            return self.fixture.handlers[ctx.node](ctx)

        def write(ctx):
            self.assertEqual(done, {"search", "plot"})
            return self.fixture.write(ctx)

        wf = Workflow(self.root, {**self.fixture.handlers, "search": wait, "plot": wait, "write": write})
        auto = await wf.run("auto", MATERIALS)
        self.assertEqual(auto["status"], "completed", auto["events"])
        ordered = [e["node"] for e in auto["events"] if e["event"] == "node_started"]
        self.assertEqual(ordered[0], "outline")
        self.assertEqual(set(ordered[1:3]), {"search", "plot"})
        self.assertEqual(ordered[-2:], ["review", "compile"])
        user = self.root / "given.png"
        user.write_bytes(b"supplied figure")
        given = await self.wf.run("given", {**MATERIALS, "figures": [{"path": str(user)}]})
        self.assertEqual(given["status"], "completed")
        self.assertEqual(given["nodes"]["plot"]["status"], "skipped")
        self.assertEqual(self.fixture.calls["plot"], 1)
        missing = await self.wf.run("missing", {**MATERIALS, "experimental_log": ""})
        self.assertEqual(missing["status"], "paused")
        self.assertIn("experimental_log", missing["reason"])
        self.assertFalse(missing["nodes"])
        self.assertEqual((await self.wf.run("missing", MATERIALS))["status"], "completed")

    async def test_kill_after_search_before_plot(self):
        # Kill a different process while its parallel graph superstep is incomplete.
        child = """
import asyncio, sys
from tests.workflow.test_workflow import Handlers, Workflow, MATERIALS
async def pending(ctx):
    await asyncio.sleep(90)
w = Workflow(sys.argv[1], {**Handlers().handlers, "plot": pending})
asyncio.run(w.run("crashed", MATERIALS))
"""
        p = subprocess.Popen([sys.executable, "-c", child, str(self.root)],
                             cwd=Path(__file__).resolve().parents[2])
        try:
            end = time.monotonic() + 10
            while time.monotonic() < end:
                try:
                    state = self.wf.status("crashed")
                    search = state["nodes"]["search"]
                    if search["status"] == "completed" and state["nodes"]["plot"]["status"] == "running":
                        break
                except (FileNotFoundError, KeyError):
                    pass
                self.assertIsNone(p.poll())
                await asyncio.sleep(.02)
            else:
                self.fail("child did not checkpoint its search branch")
        finally:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=5)
        resumed = await self.wf.run("crashed")
        self.assertEqual(resumed["status"], "completed", resumed["events"])
        self.assertEqual(resumed["nodes"]["search"]["artifact"], search["artifact"])
        self.assertEqual(resumed["nodes"]["plot"]["key"], state["nodes"]["plot"]["key"])
        self.assertEqual(resumed["nodes"]["plot"]["attempts"], 2)
        self.assertEqual(self.fixture.calls["search"], 0)
        self.assertEqual(self.fixture.calls["outline"], 0)
        self.assertEqual(self.fixture.calls["plot"], 1)
        self.assertEqual(list(resumed["results"]["search"]["citations"]), ["Smith1"])
        for name in ("catalog.json", "fig.png", "paper.pdf"):
            self.assertEqual(len(list(self.root.rglob(name))), 1)

    async def test_corrupted_outputs_and_changed_inputs(self):
        first = await self.wf.run("a", MATERIALS)
        Path(first["results"]["search"]["catalog"]).write_text("damaged catalog")
        Path(first["nodes"]["write:results"]["artifact"]).write_text("bad json")
        second = await self.wf.run("a")
        self.assertEqual(second["status"], "completed")
        self.assertEqual(self.fixture.calls, Counter({
            "outline": 1, "search": 2, "plot": 1, "write:results": 2, "write:method": 1,
            "write:intro": 1, "review": 1, "compile": 1,
        }))
        update = await self.wf.run("a", {**MATERIALS, "library_version": "2"})
        self.assertEqual(update["status"], "completed")
        self.assertEqual(self.fixture.calls["search"], 3)
        self.assertEqual(self.fixture.calls["write:intro"], 2)
        self.assertEqual(self.fixture.calls["write:results"], 2)
        self.assertEqual(self.fixture.calls["plot"], 1)
        self.assertEqual(self.fixture.calls["review"], 2)
        self.assertIn("Smith2", update["results"]["write"]["intro"]["text"])

    async def test_unchanged_filename_but_modified_contents(self):
        path = self.root / "user.png"
        path.write_bytes(b"Before")
        first = await self.wf.run("fig", {**MATERIALS, "figures": [{"path": str(path)}]})
        path.write_bytes(b"After")
        second = await self.wf.run("fig")
        self.assertNotEqual(first["nodes"]["plot"]["key"], second["nodes"]["plot"]["key"])
        self.assertEqual(self.fixture.calls["write:results"], 2)
        self.assertEqual(self.fixture.calls["write:intro"], 1)
        self.assertEqual(self.fixture.calls["compile"], 2)

    async def test_corrupted_figure_preserves_valid_siblings(self):
        generated = Counter()

        def plot(ctx):
            figures = []
            recovered = {entry["name"]: entry for entry in (ctx.previous or {}).get("figures", [])}
            for name in ("results.png", "method.png"):
                path = ctx.workdir / name
                if name in recovered:
                    path.write_bytes(Path(recovered[name]["path"]).read_bytes())
                else:
                    generated[name] += 1
                    path.write_bytes(name.encode())
                figures.append({"name": name, "path": str(path)})
            return {"figures": figures, "_files": [f["path"] for f in figures]}

        wf = Workflow(self.root, {**self.fixture.handlers, "plot": plot})
        first = await wf.run("multiple", MATERIALS)
        files = first["results"]["plot"]["_files"]
        Path(files[0]).write_bytes(b"broken")
        fixed = await wf.run("multiple")
        self.assertEqual(fixed["status"], "completed")
        self.assertEqual(generated, Counter({"results.png": 2, "method.png": 1}))
        self.assertEqual([Path(f).read_bytes() for f in fixed["results"]["plot"]["_files"]],
                         [b"results.png", b"method.png"])

    async def test_public_search_flag_and_unverified_approval_guard(self):
        for key in ("online_search", "use_plotting"):
            with self.assertRaises(ValueError):
                await self.wf.run(key, {**MATERIALS, key: "false"})
        # A provider returning an inconsistent "accept" flag cannot finalize.
        async def incomplete(ctx):
            return {"action": "accept", "audit": [{"supported": False}]}
        wf = Workflow(self.root, {**self.fixture.handlers, "review": incomplete})
        draft = await wf.run("guard", MATERIALS)
        self.assertEqual(draft["status"], "draft")
        self.assertTrue(draft["gaps"])
        self.assertNotIn("compile", draft["nodes"])

    async def test_concurrent_resume_does_not_implicitly_retry_failure(self):
        async def unavailable(ctx):
            self.fixture.calls["search"] += 1
            await asyncio.sleep(.05)
            raise GatewayError("unavailable")
        wf = Workflow(self.root, {**self.fixture.handlers, "search": unavailable})
        results = await asyncio.gather(*(wf.run("pending", MATERIALS) for _ in range(5)))
        self.assertEqual({r["status"] for r in results}, {"draft"})
        self.assertEqual(self.fixture.calls["search"], 1)
        self.assertEqual(len({r["epoch"] for r in results}), 1)

    async def test_degraded_draft_and_targeted_recovery(self):
        self.fixture.outage = {"search", "plot"}
        report = await self.wf.run("a", MATERIALS)
        self.assertEqual(report["status"], "draft")
        self.assertEqual(len(report["gaps"]), 2)
        self.assertEqual(len(report["results"]["write"]), 3)
        self.assertNotIn("compile", report["nodes"])
        self.fixture.outage = {"compile"}
        report = await self.wf.run("a")
        self.assertEqual(report["status"], "draft")
        self.assertEqual(report["gaps"], ["compilation failed"])
        self.assertTrue(Path(report["results"]["compile"]["_files"][0]).exists())
        self.assertEqual(self.fixture.calls["write:method"], 1)
        self.assertEqual(self.fixture.calls["write:intro"], 2)
        self.assertEqual(self.fixture.calls["write:results"], 2)
        before = self.fixture.calls.copy()
        self.fixture.outage.clear()
        fixed = await self.wf.run("a")
        self.assertEqual(fixed["status"], "completed")
        self.assertFalse(fixed["gaps"])
        self.assertEqual(self.fixture.calls - before, Counter({"compile": 1}))

    async def test_targeted_supplement_then_recheck_and_revise(self):
        self.fixture.assessments = [
            {"action": "supplement", "sections": ["intro"], "reason": "missing citation"},
            {"action": "revise", "sections": ["intro"], "reason": "use Jones"},
        ]
        report = await self.wf.run("dynamic", MATERIALS)
        self.assertEqual(report["status"], "completed", report["events"])
        self.assertIn("Jones", report["results"]["search"]["citations"])
        self.assertEqual(self.fixture.calls["review"], 3)
        self.assertEqual(self.fixture.calls["supplement"], 1)
        self.assertEqual(self.fixture.calls["revise:intro"], 1)
        self.assertEqual(self.fixture.calls["write:method"], 1)
        self.assertEqual(self.fixture.calls["write:results"], 1)
        self.assertIn("corrected", report["results"]["write"]["intro"]["text"])
        original = json.loads(Path(report["nodes"]["write:intro"]["artifact"]).read_text())
        self.assertNotIn("corrected", original["text"])
        Planner.validate(report["plan"])
        self.assertEqual([t["id"] for t in report["plan"]][-5:],
                         ["supplement:1", "review:1", "revise:2:intro", "review:2", "compile"])
        self.assertEqual(report["budget"]["rounds"], 2)
        before = self.fixture.calls.copy()
        again = await self.wf.run("dynamic")
        self.assertEqual(again["status"], "completed")
        self.assertEqual(self.fixture.calls, before)

    async def test_repeated_finding_and_identical_body_stop_before_second_rewrite(self):
        calls = []

        def unchanged(ctx):
            calls.append(ctx.section)
            return {"text": ctx.results["write"][ctx.section]["text"]}

        self.fixture.assessments = [
            {"action": "revise", "sections": ["intro"],
             "issues": [{"type": "fact", "source": "review", "section": "intro", "paragraph": 1, "suggestion": text}]}
            for text in ("please check the claim", "same claim still needs a check")
        ]
        wf = Workflow(self.root, {**self.fixture.handlers, "revise": unchanged}, Settings(max_rounds=3))
        result = await wf.run("stalled", MATERIALS)
        self.assertEqual(result["status"], "paused")
        self.assertIn("停止重复修订", result["reason"])
        self.assertEqual(calls, ["intro"])
        self.assertEqual(self.fixture.calls["review"], 2)
        self.assertNotIn("compile", result["results"])

    async def test_unchanged_deterministic_failure_needs_no_extra_review(self):
        self.fixture.assessments = [{"action": "revise", "sections": ["intro"],
                                     "issues": [{"type": "cross_reference", "section": "intro", "paragraph": 1}]}]
        wf = Workflow(self.root, {**self.fixture.handlers,
                                  "revise": lambda ctx: ctx.results["write"][ctx.section]})
        result = await wf.run("no-op", MATERIALS)
        self.assertEqual(result["status"], "paused")
        self.assertIn("停止重复修订", result["reason"])
        self.assertEqual(self.fixture.calls["review"], 1)
        self.assertNotIn("compile", result["results"])

    async def test_changed_text_is_not_a_stalled_revision(self):
        self.fixture.assessments = [{"action": "revise", "sections": ["method"]}] * 2
        result = await self.wf.run("progress", MATERIALS)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.fixture.calls["revise:method"], 2)

    async def test_graph_preflight_capabilities_and_round_limit(self):
        for tasks in ([{"id": "a", "requires": ["b"]}],
                      [{"id": "a", "requires": ["b"]}, {"id": "b", "requires": ["a"]}]):
            with self.assertRaises(ValueError):
                Planner.validate(tasks)
        fallback = Agent("local-search", {"search": self.fixture.search}, {"search": ("local-db",)})
        wf = Workflow(self.root, self.fixture.handlers, Settings(max_rounds=1), agents=[fallback],
                      tool_available=lambda t: t != "search_knowledge_base")
        self.fixture.assessments = [{"action": "revise", "sections": ["intro"]}] * 3
        limited = await wf.run("limited", MATERIALS)
        self.assertEqual(limited["nodes"]["search"]["agent"], "local-search")
        self.assertEqual(limited["status"], "paused")
        self.assertIn("上限", limited["reason"])
        self.assertEqual(self.fixture.calls["revise:intro"], 1)
        self.assertEqual(self.fixture.calls["compile"], 0)

    async def test_durable_approvals_and_scoped_manual_edits(self):
        settings = Settings(approvals=("plan", "outline", "evidence", "final"),
                            estimates={"write": 0.25, "review": 0.1, "compile": 0})
        wf = Workflow(self.root, self.fixture.handlers, settings)
        state = await wf.run("gates", MATERIALS)
        self.assertEqual(state["waiting"], "plan")
        # A new process has no in-memory gate decisions and loads the saved settings.
        wf = Workflow(self.root, self.fixture.handlers)
        for gate in settings.approvals:
            state = await wf.run("gates")
            self.assertEqual(state["status"], "waiting")
            self.assertEqual(state["waiting"], gate)
            if gate == "final":
                break
            wf.decide("gates", "approve", note="approved")
        self.assertNotIn("compile", state["nodes"])
        preview = wf.preview("gates", {"sections": {"intro": "Reframed"}})
        self.assertEqual(preview["estimated_cost"], .35)
        self.assertEqual(preview["nodes"], ["write:intro", "review", "compile"])
        self.assertIn(state["nodes"]["write:intro"]["artifact"], preview["artifacts"])
        wf.decide("gates", "edit", {"manual": {"method": "Hand-written!"}})
        self.assertEqual((await wf.run("gates"))["waiting"], "final")
        wf.decide("gates", "reject", note="scope wrong")
        self.assertEqual((await wf.run("gates"))["status"], "rejected")
        wf.decide("gates", "edit", {"sections": {"intro": "Reframed"}})
        with self.assertRaises(ValueError):
            wf.decide("gates", "edit", {"manual": {"method": "Older"}}, expected_version=1)
        for gate in ("plan", "outline", "final"):
            state = await wf.run("gates")
            self.assertEqual(state["waiting"], gate, state["events"][-5:])
            wf.decide("gates", "approve")
        done = await wf.run("gates")
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["results"]["write"]["method"]["text"], "Hand-written!")
        self.assertEqual(self.fixture.calls["write:method"], 1)
        self.assertEqual(self.fixture.calls["write:results"], 1)
        self.assertEqual(self.fixture.calls["write:intro"], 2)
        self.assertEqual(self.fixture.calls["search"], 1)
        self.assertEqual(self.fixture.calls["plot"], 1)
        self.assertEqual(done["plan_version"], 3)
        self.assertTrue(any("sections" in a["diff"] for a in done["approvals"]))

    async def test_evidence_decision_rechecks_and_protects_manual_text(self):
        await self.wf.run("e", MATERIALS)
        before = self.fixture.calls.copy()
        self.wf.decide("e", "edit", {"evidence_approvals": ["reviewed:1"]})
        state = await self.wf.run("e")
        self.assertEqual(state["status"], "completed")
        self.assertEqual(self.fixture.calls - before, Counter({"review": 1, "compile": 1}))
        self.fixture.assessments = [{"action": "revise", "sections": ["method"]}]
        self.wf.decide("e", "edit", {"manual": {"method": "Protected paragraph"}})
        state = await self.wf.run("e")
        self.assertEqual(state["status"], "paused")
        self.assertIn("人工正文", state["reason"])
        self.assertNotIn("compile", state["results"])

    async def test_cache_isolation_coalescing_and_freshness(self):
        async def delayed(ctx):
            await asyncio.sleep(.04)
            return self.fixture.search(ctx)

        wf = Workflow(self.root, {**self.fixture.handlers, "search": delayed})
        first, second = await asyncio.gather(wf.run("p", MATERIALS), wf.run("q", MATERIALS))
        self.assertEqual(first["status"], "completed")
        self.assertEqual(second["status"], "completed")
        for op in ("outline", "search", "plot", "write:method", "write:intro", "write:results"):
            self.assertEqual(self.fixture.calls[op], 1)
        self.assertEqual(sum(s["budget"]["cache_hits"] for s in (first, second)), 6)
        self.assertNotEqual(first["results"]["search"]["catalog"], second["results"]["search"]["catalog"])
        for user, project in (("other", "default"), ("local", "../../test")):
            with self.assertRaises(FileNotFoundError):
                wf.status("p", user=user, project=project)
            report = await wf.run("p", MATERIALS, user=user, project=project)
            self.assertEqual(report["budget"]["cache_hits"], 0)
        self.assertEqual(self.fixture.calls["search"], 3)
        for change in ("prompt_version", "data_version", "model"):
            report = await wf.run(change, {**MATERIALS, change: "updated"})
            self.assertEqual(report["budget"]["cache_hits"], 0)
        short = Workflow(self.root, self.fixture.handlers, Settings(cache_ttl=.01))
        report = await short.run("short", MATERIALS)
        self.assertEqual(report["budget"]["cache_hits"], 0)

    async def test_process_shared_singleflight_for_sixteen_tasks(self):
        worker = """
import asyncio, json, sys
from pathlib import Path
from tests.workflow.test_workflow import Handlers, Workflow, Settings, MATERIALS

root, proc = Path(sys.argv[1]), int(sys.argv[2])
fixture = Handlers()

async def tracked(ctx):
    await asyncio.sleep(.03)
    return fixture.handlers[ctx.node](ctx)

async def main():
    wf = Workflow(root, {op: tracked for op in fixture.handlers}, Settings(concurrency=6, per_user=3))
    (root / f"ready-{proc}").touch()
    for _ in range(500):
        if len(list(root.glob("ready-*"))) == 4:
            break
        await asyncio.sleep(.02)
    else:
        raise TimeoutError("workers did not reach start barrier")
    reports = await asyncio.gather(*(wf.run(f"job-{proc}-{i}", MATERIALS) for i in range(4)))
    print(json.dumps({"statuses": [r["status"] for r in reports], "calls": fixture.calls,
                      "hits": sum(r["budget"]["cache_hits"] for r in reports)}))

asyncio.run(main())
"""
        children = [subprocess.Popen(
            [sys.executable, "-c", worker, str(self.root), str(i)],
            cwd=Path(__file__).resolve().parents[2], text=True,
            env={**os.environ, "LANGFUSE_SECRET_KEY": "", "LANGSMITH_TRACING": "false"},
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ) for i in range(4)]
        try:
            rows = await asyncio.gather(*(asyncio.to_thread(p.communicate, timeout=30) for p in children))
        finally:
            for p in children:
                if p.poll() is None:
                    p.kill()
                p.wait(timeout=5)
        counts, hits = Counter(), 0
        for child, (stdout, stderr) in zip(children, rows):
            self.assertEqual(child.returncode, 0, stderr)
            result = json.loads(stdout)
            self.assertEqual(result["statuses"], ["completed"] * 4)
            counts.update(result["calls"])
            hits += result["hits"]
        self.assertEqual(counts, Counter({
            "outline": 1, "search": 1, "plot": 1, "write:intro": 1, "write:method": 1,
            "write:results": 1, "review": 16, "compile": 16,
        }))
        self.assertEqual(hits, 90)
        self.assertEqual(len(list(self.root.rglob("paper.pdf"))), 16)

    async def test_identical_task_exclusion_and_per_user_limits(self):
        one, two = await asyncio.gather(self.wf.run("same", MATERIALS), self.wf.run("same", MATERIALS))
        self.assertEqual((one["status"], two["status"]), ("completed", "completed"))
        self.assertEqual(self.fixture.calls["compile"], 1)
        active, peaks = Counter(), Counter()
        async def tracked(ctx):
            for group in ("all", ctx.user):
                active[group] += 1
                peaks[group] = max(peaks[group], active[group])
            try:
                await asyncio.sleep(.04)
                return self.fixture.handlers[ctx.node](ctx)
            finally:
                active["all"] -= 1
                active[ctx.user] -= 1

        wf = Workflow(self.root, {op: tracked for op in self.fixture.handlers},
                      Settings(cache_ttl=0, concurrency=3, per_user=2))
        reports = await asyncio.gather(*(wf.run(str(i), MATERIALS, user=str(i % 2)) for i in range(4)))
        self.assertEqual([r["status"] for r in reports], ["completed"] * 4)
        self.assertEqual(peaks, Counter({"all": 3, "0": 2, "1": 2}))
        self.assertFalse(any(active.values()))

    async def test_expiry_timeout_and_budget(self):
        expired = await self.wf.run("expired", {**MATERIALS, "expires_at": time.time() - 1})
        self.assertEqual(expired["status"], "expired")
        self.assertFalse(expired["nodes"])
        stopped = asyncio.Event()

        async def slow(ctx):
            try:
                await asyncio.sleep(10)
            finally:
                stopped.set()

        wf = Workflow(self.root, {**self.fixture.handlers, "outline": slow}, Settings(node_timeout=.15))
        timeout = await wf.run("timeout", MATERIALS)
        self.assertTrue(stopped.is_set())
        self.assertEqual(timeout["status"], "paused")
        self.assertIn("超时", timeout["reason"])
        wf = Workflow(self.root, self.fixture.handlers, Settings(max_cost=.1, estimates={"outline": .2}))
        self.assertEqual((await wf.run("cost", MATERIALS))["status"], "paused")
        self.assertFalse(self.fixture.calls)

        def billed(ctx):
            self.assertEqual(current_scope().version, ctx.key)
            return call("model", "fixture", "outline", lambda: self.fixture.outline(ctx),
                        estimated_cost=.2, tokens=11)

        wf = Workflow(self.root, {**self.fixture.handlers, "outline": billed}, Settings(max_cost=.25))
        done = await wf.run("billed", MATERIALS)
        self.assertEqual(done["status"], "completed", done["events"])
        self.assertAlmostEqual(done["budget"]["cost"], .2)
        self.assertEqual(done["budget"]["tokens"], 11)
        self.assertEqual((await self.wf.run("billed"))["budget"]["cost"], .2)

    async def test_cancel_and_reclaim_slot(self):
        active, stopped = asyncio.Event(), asyncio.Event()
        async def blocked(ctx):
            active.set()
            try:
                await asyncio.sleep(30)
            finally:
                stopped.set()

        wf = Workflow(self.root, {**self.fixture.handlers, "plot": blocked}, Settings(concurrency=1))
        runner = asyncio.create_task(wf.run("cancel", MATERIALS))
        await asyncio.wait_for(active.wait(), 3)
        wf.cancel("cancel")
        self.assertEqual((await asyncio.wait_for(runner, 2))["status"], "cancelled")
        self.assertTrue(stopped.is_set())
        self.assertEqual(self.fixture.calls["review"], 0)
        self.assertEqual((await wf.run("cancel"))["status"], "cancelled")
        next_wf = Workflow(self.root, self.fixture.handlers, Settings(concurrency=1))
        ready = await asyncio.wait_for(next_wf.run("after", MATERIALS), 3)
        self.assertEqual(ready["status"], "completed")

    async def test_stale_sync_worker_cannot_publish_over_new_plan(self):
        started, finish, stopped = threading.Event(), threading.Event(), threading.Event()
        def delayed(ctx):
            started.set()
            finish.wait(3)
            artifact = self.fixture.plot(ctx)
            if ctx.cancelled():
                stopped.set()
            return artifact

        wf = Workflow(self.root, {**self.fixture.handlers, "plot": delayed})
        runner = asyncio.create_task(wf.run("replace", MATERIALS))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            wf.decide("replace", "edit", {"goal": "New scope"})
            # A resume after the edit may arrive before the old graph notices its cancellation.
            next_runner = asyncio.create_task(self.wf.run("replace"))
            stale = await asyncio.wait_for(runner, 2)
            self.assertEqual(stale["status"], "paused")
            fresh = await asyncio.wait_for(next_runner, 2)
            self.assertEqual(fresh["status"], "completed", fresh["events"])
        finally:
            finish.set()
        self.assertTrue(await asyncio.to_thread(stopped.wait, 2))
        latest = wf.status("replace")
        self.assertEqual(latest["plan_version"], 2)
        self.assertEqual(latest["results"], fresh["results"])
        self.assertIn("New scope", Path(latest["results"]["plot"]["_files"][0]).read_text())


if __name__ == "__main__":
    unittest.main()
