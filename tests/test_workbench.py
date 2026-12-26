"""Exercise the real Streamlit workbench with isolated local files and no paid services."""
import asyncio
import os
import shutil
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from benchmarks.offline import MODEL, Offline, prepare
from orchestra.checkpoint import digest
from orchestra.project import Project
from orchestra.reliability import GatewayError, call, execution_scope
from orchestra.workflow import Settings


ROOT = Path(__file__).resolve().parents[1]


class WorkbenchTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.root = Path(temp) / "state"
        self.raw = Path(temp) / "materials"
        self.enterContext(patch.dict(os.environ, {
            "ORCHESTRA_ROOT": str(self.root), "ORCHESTRA_USER": "tester",
            "LANGFUSE_TRACING_ENABLED": "false", "LANGCHAIN_TRACING_V2": "false",
            "LANGSMITH_TRACING": "false", "ALIYUN_API_KEY": "", "DASHSCOPE_API_KEY": "",
            "DEEPSEEK_API_KEY": "",
        }))
        self.project = Project(self.root, "tester", settings=Settings(model=MODEL, approvals=("final",)))
        self.enterContext(patch.object(sys, "path", [str(ROOT / "frontend"), *sys.path]))

    def launch(self, file="workbench.py"):
        self.app = AppTest.from_file(str(ROOT / "frontend" / file), default_timeout=30).run()
        self.ok()
        return self.app

    def item(self, kind, label):
        return next(item for item in getattr(self.app, kind) if item.label == label)

    def ok(self):
        self.assertFalse(self.app.exception, str(self.app.exception))
        self.assertFalse(self.app.error, [error.value for error in self.app.error])

    def choose(self, label, value):
        self.item("radio", label).set_value(value).run()
        self.ok()

    def click(self, label):
        button = self.item("button", label)
        self.assertFalse(button.disabled, label)
        button.click().run()
        self.ok()

    def finish_worker(self):
        scope = digest([str(self.root.resolve()), "tester", "default"])[:20]
        for future in self.app.session_state[f"wb_{scope}_jobs"].values():
            future.result(timeout=20)
        self.app.run()
        self.ok()

    def test_assistant_local_search_and_draft_handoff(self):
        with patch("socket.socket.connect", side_effect=AssertionError("No external calls")):
            self.launch()
            self.choose("工作区", "科研助手")
            self.item("text_area", "本轮写作需求").set_value("搜一下稀疏路由相关文献")
            self.click("识别意图并改写")
            self.click("执行本地检索")
            self.item("text_area", "本轮写作需求").set_value("帮我写一篇路由机制的论文")
            self.click("识别意图并改写")
            self.click("带入新建任务")
            self.assertIn("路由机制", self.item("text_area", "研究思路").value)
            self.assertEqual(self.project.tasks(), [])
            self.choose("工作区", "科研助手")
            self.item("checkbox", "确认清除此会话").check().run()
            self.click("清除短期记忆")
            self.assertEqual(self.project.assistant("default").history(), [])

    def test_existing_app_navigation_create_wait_reject_and_edit_without_credentials(self):
        with patch("socket.socket.connect", side_effect=AssertionError("No external calls")):
            app = self.launch("app.py")
            self.item("toggle", "进入 PaperPilot 协作工作台").set_value(True).run()
            self.ok()
            self.assertEqual(self.item("multiselect", "人工审批点").value, ["plan"])
            self.click("创建并等待审批")
            self.assertIn("请先填写", app.warning[0].value)
            self.click("载入 CVPR 示例")
            self.item("text_input", "任务标识（留空自动生成）").set_value("demo")
            self.click("创建并等待审批")
            self.finish_worker()
            state = self.project.status("demo")
            self.assertEqual(state["waiting"], "plan")
            self.assertFalse(state["inputs"]["online_search"])
            self.assertEqual(self.project.trace("demo")["attempts"], 0)
            self.assertTrue(Path(state["inputs"]["figures"][0]["path"]).is_file())
            self.launch()
            self.choose("工作区", "任务与审批")
            self.item("text_input", "审批意见").set_value("修改研究问题")
            self.click("驳回并停止")
            self.assertEqual(self.project.status("demo")["status"], "rejected")
            self.choose("任务详情", "修改计划")
            self.item("text_area", "修改研究思路").set_value("新问题")
            self.click("预览修改影响")
            self.assertEqual(self.project.status("demo")["plan_version"], 1)
            self.assertTrue(any("受影响节点" in x.value for x in self.app.text))
            self.click("应用修改并暂停")
            edited = self.project.status("demo")
            self.assertEqual(edited["plan_version"], 2)
            self.assertEqual(edited["inputs"]["goal"], "新问题")
            self.assertTrue(self.item("button", "确认续跑").disabled)
            self.choose("任务详情", "审批记录")
            self.assertIn("修改研究问题", [x.value for x in self.app.text])
            self.item("text_input", "项目标识").set_value("other").run()
            self.choose("工作区", "任务与审批")
            self.assertFalse(self.app.selectbox)

    def test_upload_search_correct_and_delete_records(self):
        prepare(self.raw, "supplied")
        with patch("socket.socket.connect", side_effect=AssertionError("No external calls")):
            app = self.launch()
            self.choose("工作区", "文献与记忆")
            paper = self.raw / "papers" / "Lin2024SparseRouting.pdf"
            self.item("file_uploader", "导入论文 PDF").set_value(
                ("Source.pdf", paper.read_bytes(), "application/pdf")).run()
            self.assertEqual(self.project.library.documents(), [])
            self.click("导入本地论文库")
            record, = self.project.library.documents()
            self.assertEqual((record["doc_id"], record["title"]), ("Source", "Source"))
            self.assertTrue(self.item("button", "导入本地论文库").disabled)
            self.item("text_input", "检索本地原文").set_value("selected experts").run()
            self.ok()
            self.assertTrue(any("第 2 页" in text.value for text in app.text))
            self.choose("项目资料", "长期记忆")
            self.item("text_area", "新增记忆").set_value("保留全部对照组")
            self.item("text_input", "来源").set_value("实验审批")
            self.click("保存记忆")
            self.assertEqual(self.project.memory.list()[0]["version"], 1)
            self.item("text_area", "修正内容").set_value("保留全部有效对照组")
            self.click("保存修正")
            self.assertEqual(self.project.memory.list()[0]["version"], 2)
            self.assertTrue(self.item("button", "删除记忆").disabled)
            self.item("checkbox", "确认从项目记忆中删除此条记录").check().run()
            self.click("删除记忆")
            self.assertEqual(self.project.memory.list(), [])

    def test_evidence_approval_resume_protected_edit_trace_and_downloads(self):
        prepare(self.raw, "supplied")
        with Offline("supplied", latency=0).providers() as provider:
            inputs = self.project.from_folder(self.raw, language="en")
            # Same fact, different wording: only the named evidence can be manually confirmed.
            inputs["manual"] = {"related": r"Only selected experts are activated in sparse routing \cite{Lin2024SparseRouting}."}
            state = asyncio.run(self.project.run("manual", inputs))
            self.assertEqual(state["status"], "paused", state["reason"])
            audit, = state["results"]["review"]["audit"]
            self.assertFalse(audit["supported"])
            self.assertEqual(audit["evidence"]["page"], 2)
            app = self.launch()
            self.choose("工作区", "任务与审批")
            self.choose("任务详情", "引文核验")
            self.assertTrue(any(audit["evidence"]["evidence_id"] in line.value for line in app.caption))
            self.item("checkbox", "我已查阅该片段，确认支持上述论点").check().run()
            self.click("记录所选论点的核验结论")
            self.assertEqual(self.project.status("manual")["inputs"]["evidence_approvals"], [audit["approval_id"]])
            self.assertTrue(self.item("button", "确认续跑").disabled)
            before = len(provider.counts)
            self.item("checkbox", "我已确认材料可发送，并同意本次可能产生的费用").check().run()
            self.click("确认续跑")
            self.finish_worker()
            state = self.project.status("manual")
            self.assertEqual(state["waiting"], "final", state["reason"])
            self.assertTrue(state["results"]["review"]["audit"][0]["supported"])
            self.assertGreater(len(provider.counts), before)
            self.choose("任务详情", "交付文件")
            labels = {button.label for button in app.get("download_button")}
            self.assertTrue({"下载交付报告", "下载核验数据", "下载草稿"} <= labels)
            self.assertNotIn("下载定稿 PDF", labels)
            self.choose("任务详情", "修改计划")
            self.choose("修改内容", "手工正文")
            self.item("selectbox", "选择章节").select("method").run()
            body = "Edited by the researcher."
            self.item("text_area", "正文（LaTeX 片段）").set_value(body)
            self.click("预览修改影响")
            self.click("应用修改并暂停")
            self.assertEqual(self.project.status("manual")["inputs"]["manual"]["method"], body)
            self.choose("任务详情", "调用明细")
            cost = self.project.trace("manual")["cost"]
            self.assertGreater(cost, 0.)
            self.assertEqual(self.item("metric", "含重试费用 (USD)").value, f"{cost:.6f}")
            self.assertTrue(any(f"USD {cost:.6f}" in line.value for line in app.caption))
            self.assertTrue(app.dataframe)
            self.choose("工作区", "运行看板")
            self.assertTrue({"任务 P95", "降级率", "限流次数", "熔断次数", "调用尝试"}
                            <= {m.label for m in app.metric})

    def test_prompt_and_upload_preview_never_modify_checkpoint_or_files_before_apply(self):
        prepare(self.raw, "supplied")
        with Offline("supplied", latency=0).providers():
            inputs = self.project.inputs("Example", "log")
            settings = Settings(model=MODEL, approvals=("plan",))
            project = Project(self.root, "tester", settings=settings)
            asyncio.run(project.run("draft", inputs))
            self.launch()
            self.choose("工作区", "任务与审批")
            self.choose("任务详情", "修改计划")
            self.choose("修改内容", "配图与检索")
            figure = (self.raw / "figures" / "accuracy.png").read_bytes()
            self.item("file_uploader", "上传配图").set_value([("image.png", figure, "image/png")]).run()
            self.ok()
            self.click("预览修改影响")
            self.assertFalse(list(self.root.rglob("*.png")))
            self.assertEqual(project.status("draft")["plan_version"], 1)
            self.click("应用修改并暂停")
            self.assertTrue(Path(project.status("draft")["inputs"]["figures"][0]["path"]).is_file())
            self.choose("任务详情", "修改计划")
            self.choose("修改内容", "上下文预算")
            self.item("number_input", "大纲").set_value(4096)
            self.click("预览修改影响")
            self.click("应用修改并暂停")
            self.assertEqual(project.status("draft")["inputs"]["prompt_limits"], {"outline": 4096})

    @unittest.skipUnless(shutil.which("pdflatex") and shutil.which("bibtex"), "requires local TeX")
    def test_uploaded_materials_to_complete_manuscript_without_live_provider(self):
        prepare(self.raw, "supplied")
        with Offline("supplied", latency=0).providers() as provider:
            app = self.launch()
            for field, filename in [("导入研究思路", "idea_sparse.md"), ("导入实验记录", "experimental_log.md")]:
                self.item("file_uploader", field).set_value(
                    (filename, (self.raw / filename).read_bytes(), "text/markdown"))
            app.run()
            self.click("填入下方输入框")
            self.item("radio", "论文语言").set_value("en")
            self.item("file_uploader", "添加参考论文").set_value(
                [(p.name, p.read_bytes(), "application/pdf") for p in (self.raw / "papers").glob("*.pdf")])
            image = (self.raw / "figures" / "accuracy.png").read_bytes()
            self.item("file_uploader", "上传配图").set_value([("test.png", image, "image/png")])
            self.item("checkbox", "提供变更预览所用的节点估价").check().run()
            self.item("number_input", "写作估价").set_value(.02)
            self.item("text_input", "任务标识（留空自动生成）").set_value("bundle")
            self.item("text_input", "配图 1 的图注").set_value("Validation accuracy")
            self.click("创建并等待审批")
            self.finish_worker()
            state = self.project.status("bundle")
            self.assertEqual(state["settings"]["estimates"], {"write": .02})
            self.assertEqual(state["inputs"]["language"], "en")
            self.assertEqual(len(self.project.library.documents()), 2)
            self.assertTrue(app.get("image"))
            self.click("通过审批")
            self.assertEqual(provider.counts, [])
            self.item("checkbox", "我已确认材料可发送，并同意本次可能产生的费用").check().run()
            self.click("确认续跑")
            self.finish_worker()
            state = self.project.status("bundle")
            self.assertEqual(state["status"], "completed", state["reason"])
            self.assertTrue(Path(state["results"]["compile"]["pdf"]).read_bytes().startswith(b"%PDF-"))
            self.choose("任务详情", "交付文件")
            labels = {d.label for d in app.get("download_button")}
            self.assertTrue({"下载定稿 PDF", "下载源文件包", "下载编译日志", "下载BibTeX"} <= labels)

    def test_uncertain_write_blocks_resume_until_explicit_receipt_review(self):
        prepare(self.raw, "supplied")
        with Offline("supplied", latency=0).providers():
            project = Project(self.root, "tester", settings=Settings(model=MODEL, approvals=("plan",)))
            asyncio.run(project.run("receipt", project.inputs("Idea", "Log")))
            project.decide("receipt", "approve")

            def interrupted():
                raise TimeoutError()

            with execution_scope(self.root, "receipt", "tester", "default", "plot"):
                with self.assertRaises(GatewayError):
                    call("image", "fixture", "generate", interrupted, write_key="key")
            self.launch()
            self.choose("工作区", "任务与审批")
            self.assertFalse(any(b.label == "确认续跑" for b in self.app.button))
            self.choose("任务详情", "调用明细")
            self.assertFalse(any(b.label == "提交回执核对结果" for b in self.app.button))
            self.choose("供应商查询结果", "确认已生成图像")
            image = (self.raw / "figures" / "accuracy.png").read_bytes()
            self.item("file_uploader", "上传供应商返回的原图").set_value(
                ("from_vendor.png", image, "image/png")).run()
            self.click("提交回执核对结果")
            self.assertEqual(project.trace("receipt")["pending_writes"], [])
            with execution_scope(self.root, "receipt", "tester", "default", "plot"):
                restored = call("image", "fixture", "generate", lambda: self.fail("duplicate"), write_key="key")
            self.assertTrue(restored.startswith("iVBOR"))

    def test_worker_pause_and_cancel_never_start_without_confirmation(self):
        started = threading.Event()

        def wait(ctx):
            started.set()
            until = time.monotonic() + 8
            while time.monotonic() < until and not ctx.cancelled():
                time.sleep(.01)
            return {"sections": {"method": "Method"}}

        with Offline("supplied", latency=0).providers(), patch("orchestra.nodes.ResearchNodes.outline", side_effect=wait):
            self.launch()
            self.item("text_area", "研究思路").set_value("Idea")
            self.item("text_area", "实验记录").set_value("Accuracy 91%")
            self.item("text_input", "任务标识（留空自动生成）").set_value("active")
            self.item("multiselect", "人工审批点").set_value([]).run()
            self.assertTrue(self.item("button", "创建并执行").disabled)
            self.assertFalse(self.project.tasks())
            self.item("checkbox", "我已确认材料可发送，并同意本次可能产生的费用").check().run()
            self.click("创建并执行")
            self.assertTrue(started.wait(timeout=3))
            self.click("暂停任务")
            self.finish_worker()
            self.assertEqual(self.project.status("active")["status"], "paused")
            self.item("checkbox", "确认永久终止此任务，终止后无法续跑").check().run()
            self.click("取消任务")
            self.assertEqual(self.project.status("active")["status"], "cancelled")
            self.assertFalse(any(button.label == "确认续跑" for button in self.app.button))


if __name__ == "__main__":
    unittest.main()
