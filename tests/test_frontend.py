"""Exercise the web entry point and a real CLI child with all network access disabled by configuration."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from utils.model_config import TEXT_MODEL

ROOT = Path(__file__).resolve().parents[1]


def begin(app):
    return next(button for button in app.button if "开始写作" in button.label)


class FrontendTests(unittest.TestCase):
    def test_missing_key_and_macos_start(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "DEEPSEEK_API_KEY": "", "DASHSCOPE_API_KEY": "", "ALIYUN_API_KEY": "", "OPENALEX_API_KEY": "",
            "SEMANTIC_SCHOLAR_API_KEY": "", "SMTP_PASSWORD": "",
        }):
            project = Path(tmp) / "app"
            shutil.copytree(ROOT / "frontend", project / "frontend")
            shutil.copytree(ROOT / "utils", project / "utils")
            shutil.copy(ROOT / "paper_writing_cli.py", project)
            with patch.object(sys, "path", [str(project / "frontend"), *sys.path]):
                app = AppTest.from_file(str(project / "frontend/app.py"), default_timeout=20).run()
                self.assertFalse(app.exception)
                self.assertTrue(begin(app).disabled)
                self.assertTrue(any("ALIYUN_API_KEY" in w.value for w in app.warning))
                self.assertEqual(app.sidebar.selectbox[0].value, TEXT_MODEL)
                self.assertEqual(app.sidebar.radio[0].label, "论文语言")
                self.assertEqual(app.sidebar.radio[0].options, ["中文", "英文"])
                self.assertEqual(app.sidebar.radio[0].value, "zh")
                app.sidebar.radio[0].set_value("en").run()
                os.environ["ALIYUN_API_KEY"] = "offline"
                app.sidebar.button[0].click().run()
                self.assertFalse(app.exception)
                self.assertFalse(begin(app).disabled)
                self.assertTrue(app.session_state["figures"])
                # Force the child to stop in preflight, before model calls or template reads.
                import subprocess
                start = subprocess.Popen
                forwarded = []

                def no_key(*args, **kwargs):
                    if "PAPERPILOT_PARENT" in kwargs.get("env", {}):
                        forwarded.append(args[0][args[0].index("--paper_language")+1])
                        kwargs["env"]["ALIYUN_API_KEY"] = ""
                    return start(*args, **kwargs)

                with patch("subprocess.Popen", side_effect=no_key):
                    begin(app).click().run()
                self.assertFalse(app.exception)
                self.assertEqual(forwarded, ["en"])
                self.assertTrue(app.sidebar.radio[0].disabled)
                logs = "".join(app.session_state["logs"].values())
                self.assertIn("ALIYUN_API_KEY", logs)
                self.assertNotIn("preexec_fn", logs)
                info = Path(app.session_state["run_directory"]) / "raw_materials/figures/info.json"
                self.assertTrue(json.loads(info.read_text())[0]["caption"])

    def app(self):
        path = patch.object(sys, "path", [str(ROOT / "frontend"), *sys.path])
        path.start()
        self.addCleanup(path.stop)
        env = patch.dict(os.environ, {"ALIYUN_API_KEY": "offline", "SMTP_PASSWORD": ""})
        env.start()
        self.addCleanup(env.stop)
        return AppTest.from_file(str(ROOT / "frontend/app.py"), default_timeout=20).run()

    def test_chinese_form_and_example(self):
        app = self.app()
        self.assertFalse(app.exception)
        self.assertEqual([s.label for s in app.sidebar.selectbox], ["写作与审稿模型", "论文模板", "自动绘图"])
        self.assertEqual(app.sidebar.selectbox[2].options, ["开启", "关闭"])
        self.assertEqual(app.sidebar.selectbox[2].value, "Yes")
        begin(app).click().run()
        self.assertIn("请先填写研究思路和实验记录", app.error[0].value)
        self.assertFalse(app.session_state["running"])
        app.radio[0].set_value("上传文件").run()
        self.assertIn("上传研究思路", app.get("file_uploader")[0].label)
        app.sidebar.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(app.radio[0].value, "直接输入")
        self.assertIn("研究问题", app.text_area[0].value)
        self.assertIn("实验设置", app.text_area[1].value)
        self.assertIn("时序分支", app.session_state["figures"][0]["caption"])
        self.assertEqual(app.sidebar.radio[0].value, "zh")
        app.sidebar.radio[0].set_value("en").run()
        self.assertIn("研究问题", app.text_area[0].value)
        app.sidebar.selectbox[2].set_value("No").run()
        self.assertIn("仅使用你添加的配图", " ".join(c.value for c in app.caption))
        self.assertEqual(app.sidebar.selectbox[1].value, "cvpr2025")
        app.sidebar.selectbox[1].set_value("iclr2025").run()
        self.assertFalse(app.exception)
        self.assertEqual(app.sidebar.selectbox[1].value, "iclr2025")
        self.assertEqual(app.sidebar.radio[0].value, "en")
        self.assertIn("研究问题", app.text_area[0].value)

    def test_example_preserves_experimental_results(self):
        examples = ROOT / "frontend/examples"

        def numeric_columns(filename):
            log = json.loads((examples / filename).read_text(encoding="utf-8"))["log"]
            results = []
            for row in log.splitlines():
                if row.startswith("|"):
                    results.append([s for s in row.split("|") if s.strip().strip("*").replace(".", "").isdigit()])
            return results

        self.assertEqual(numeric_columns("cvpr_example_zh.json"), numeric_columns("cvpr_example.json"))

    def test_localized_progress_and_results(self):
        app = self.app()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            review = root / "content_refinement_workdir"
            review.mkdir()
            (root / "literature_agent_output").mkdir()
            (root / "latex_writeup").mkdir()
            (root / "outline.json").write_text(json.dumps({
                "section_plan": [{"section_title": "Abstract", "subsections": []}],
                "plotting_plan": [{"plot_type": "diagram", "title": "框架", "objective": "展示输入和输出"}],
            }))
            (root / "literature_agent_output/citation_map.json").write_text(json.dumps({
                "Smith2020": {"title": "Test Paper", "verification": "cross_checked", "sections": ["Introduction"]},
                "Jones2022": {"title": "Other Paper", "verification": "single_source"},
            }))
            for path in [root / "final_paper.pdf", review / "initial_draft.pdf", review / "final_refined_paper.pdf"]:
                path.write_bytes(b"%PDF-1.4")
            (review / "final_refined_paper.tex").write_text("test")
            (review / "content_refinement_worklog.json").write_text(json.dumps({
                "v1": {"round": 1, "outcome": "ACCEPTED_SCORE_INCREASE",
                       "scores_before": {"Overall": 6}, "scores_after": {"Overall": 7}},
                "v2": {"round": 2, "outcome": "ACCEPTED_NEUTRAL_IMPROVEMENT"},
                "v3": {"round": 3, "outcome": "REJECTED_SCORE_DECREASE"},
            }))
            (review / "format_refinement_worklog.json").write_text(json.dumps({
                "v1": {"outcome": "REJECTED_COMPILE_FAILURE"},
            }))
            app.session_state["hide_inputs"] = True
            app.session_state["run_directory"] = tmp
            app.session_state["locked"] = True
            app.session_state["current_step"] = 4
            app.session_state["logs"]["Literature Review"] = "Final Count: 2 unique enriched papers retrieved."
            app.run()
            self.assertFalse(app.exception)
            self.assertEqual([t.label for t in app.tabs],
                             ["写作进度", "研究材料", "图表", "论文大纲", "文献与引用", "审稿与修订"])
            self.assertIn("摘要", [e.label for e in app.expander])
            self.assertIn("已交叉核验 · Test Paper", [e.label for e in app.expander])
            self.assertIn("单一来源 · Other Paper", [e.label for e in app.expander])
            screen = " ".join(m.value for m in app.markdown)
            self.assertIn("去重后获得 2 篇文献", screen)
            self.assertIn("综合评分", screen)
            self.assertIn("最终采用第 2 轮修订稿", app.success[-1].value)
            self.assertNotIn("REJECTED_COMPILE_FAILURE", screen)
            app.session_state["current_step"] = 1
            app.session_state["logs"]["Literature Review"] += "\nValueError: No citable metadata with authors"
            app.run()
            self.assertFalse(app.exception)
            self.assertIn("没有找到同时包含作者和摘要", app.error[0].value)
