"""Snapshot consistency across node threads, retries, publication and user scopes."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from benchmarks.offline import MODEL, Offline, prepare
from research_core.config.settings import Settings
from research_core.memory import ContextOverflow, MemoryStore
from research_core.services.project_service import Project, delivery
from research_core.workflow import compile_node


class MemoryConsistencyTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.app = Project(self.root / "state", settings=Settings(model=MODEL, per_user=3))
        self.store = self.app.memory
        self.store.remember("STYLE_A", "author", key="style")
        self.other = Project(self.root / "state")

    def inputs(self):
        prepare(self.root / "raw", "supplied")
        return self.app.from_folder(self.root / "raw", language="en")

    async def test_edit_in_outline_all_writers_frozen_until_explicit_resume(self):
        project, seen = self.other, []
        class Update(Offline):
            def chat(self, messages, **kwargs):
                prompt = messages[-1]["content"]
                seen.append(("STYLE_A" in prompt, "STYLE_B" in prompt))
                if len(seen) == 1 and "STYLE_A" in prompt:
                    project.memory.correct("style", "STYLE_B", "author")
                return super().chat(messages, **kwargs)

        with Update("supplied", latency=.005).providers():
            draft = await self.app.run("frozen", self.inputs())
            self.assertEqual(seen, [(True, False)] * 8)
            self.assertEqual(draft["status"], "draft")
            self.assertIn("记忆", str(draft["gaps"]))
            self.assertNotIn("pdf", delivery(draft)["files"])
            self.assertNotIn("STYLE_A", str(draft["inputs"]))
            seen.clear()
            complete = await self.other.run("frozen")
            self.assertEqual(seen, [(False, True)] * 8)
            self.assertEqual(complete["status"], "completed")
            self.assertEqual(complete["inputs"]["memory_version"], project.versions()["memory_version"])
            self.assertEqual(complete["plan_version"], 2)
            self.assertIn("pdf", delivery(complete)["files"])

    async def test_change_after_compiler_finishes_blocks_publication(self):
        original = compile_node.compile_paper
        def change(ctx):
            result = original(ctx)
            self.assertIn("pdf", result)
            self.store.delete("style")
            return result

        with Offline("supplied", latency=.001).providers():
            with patch("research_core.workflow.compile_node.compile_paper", side_effect=change):
                draft = await self.app.run("final", self.inputs())
            self.assertEqual(draft["status"], "draft")
            self.assertNotIn("compile", draft["results"])
            self.assertNotIn("pdf", self.app.export(draft)["files"])
            self.assertEqual((await self.other.run("final"))["status"], "completed")

    async def test_version_refresh_invalidates_approvals(self):
        app = Project(self.app.root, settings=Settings(model=MODEL, approvals=("plan",)))
        with Offline("supplied").providers() as sim:
            initial = await app.run("approval", self.inputs())
            self.assertEqual(initial["waiting"], "plan")
            self.store.correct("style", "STYLE_C", "human")
            app.decide("approval", "approve")
            self.assertEqual((await app.run("approval"))["waiting"], "plan")
            self.assertEqual(len(sim.counts), 0)

    async def test_concurrent_snapshots_never_cross_tasks(self):
        anchored, updated = asyncio.Event(), asyncio.Event()
        async def first():
            with self.store.snapshot():
                anchored.set()
                await updated.wait()
                return await asyncio.to_thread(self.other.memory.context, "write")
        async def second():
            await anchored.wait()
            self.other.memory.correct("style", "STYLE_B", "author")
            with self.other.memory.snapshot():
                updated.set()
                return await asyncio.to_thread(self.store.context, "write")

        left, right = await asyncio.gather(first(), second())
        self.assertIn("STYLE_A", left["text"])
        self.assertIn("STYLE_B", right["text"])
        self.assertIn("STYLE_B", self.store.context("write")["text"])
        self.assertNotIn("STYLE_A", self.store.context("write")["text"])

    async def test_expiration_and_scope_isolation(self):
        now = [4.]
        mem = MemoryStore(self.root, "person", "a", clock=lambda: now[0])
        mem.remember("internal", "source", expires_at=10.)
        with mem.snapshot() as version:
            now[0] = 11.
            self.assertIn("internal", mem.context("write")["text"])
            self.assertNotIn("internal", MemoryStore(self.root, "person", "b").context("write")["text"])
            with mem.publication(version) as current:
                self.assertFalse(current)
        self.assertNotIn("internal", mem.context("write")["text"])

    async def test_history_noise_has_lower_priority_than_measurements_and_latest_turn(self):
        history = [{"role": "user", "content": "版本记录 " + str(i)} for i in range(200)]
        history.insert(0, r"Accuracy = 92.1% \cite{blue}.")
        history.insert(100, "人工审批通过，保留对照组")
        history.append({"role": "user", "content": "仅改最后一段。"})
        result = self.store.context("write", history=history, budget=330)
        self.assertGreater(result["dropped"], 100)
        for part in ["92.1%", "blue", "人工审批", "仅改最后一段"]:
            self.assertIn(part, result["text"])
        with self.assertRaises(ContextOverflow):
            self.store.context("write", shared={"experimental_log": "x" * 500}, budget=60)

    async def test_memory_retrieval_and_version_invalidation(self):
        self.store.remember("使用分类准确率比较模型", "analysis", key="metric", source_version="v1")
        self.assertEqual(self.store.search("accuracy")[0]["key"], "metric")
        self.assertEqual(self.store.search("准确率")[0]["key"], "metric")
        self.assertEqual(self.store.invalidate("analysis", "v2"), 1)
        self.assertEqual(self.store.search("准确率"), [])

    async def test_snapshot_also_pins_retrieval_and_ranks_relevant_notes_first(self):
        self.store.remember("accuracy baseline", "method", key="score")
        self.store.remember("unrelated typography", "design", key="font")
        with self.store.snapshot():
            self.other.memory.delete("score")
            self.assertEqual(self.store.search("accuracy")[0]["key"], "score")
            body = self.store.context("write", shared={"goal": "accuracy"}, budget=54)
            self.assertIn("accuracy baseline", body["text"])
            self.assertNotIn("typography", body["text"])
        self.assertFalse(self.store.search("accuracy"))
