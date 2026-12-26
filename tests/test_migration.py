"""No credentials or network needed. End-to-end compilation uses the local TeX toolchain."""
import base64
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

import paper_writing_cli
from utils.chart_utils import render_chart
from utils.pdf_utils import load_paper
from utils.paper_language import localize_tex, manuscript_tex, ZH_INPUT
from utils.deepseek_utils import get_deepseek_client
from utils.llm_backend_utils import call_llm_with_text_prompt, parse_revision, validate_citations
from utils.model_config import IMAGE_MODEL, TEXT_MODEL, configuration_errors, model_endpoint
from utils.qwen_image_utils import generate_image_with_qwen
from utils.scholar_utils import s2_title_search
from utils.literature.transport import LiteratureHTTP

ROOT = Path(__file__).resolve().parents[1]
PAPER = {
    "title": "Verified Results", "year": 2020, "authors": [{"name": "A. Smith"}],
    "paperId": "id123", "citationCount": 27, "externalIds": {"DOI": "10.1000/test"},
    "abstract": "Example for an offline pipeline test.", "venue": "Example",
    "publicationDate": "2020-03-04",
}
CHART = {"kind": "bar", "labels": ["A", "B"], "series": [{"name": "Score", "values": [42, 45]}]}
ENV = {"ALIYUN_API_KEY": "offline", "OPENALEX_API_KEY": "",
       "SEMANTIC_SCHOLAR_API_KEY": "", "DEEPSEEK_BASE_URL": "https://example.invalid/compatible-mode/v1",
       "QWEN_IMAGE_BASE_URL": "https://example.invalid/api/v1"}


def png():
    stream = io.BytesIO()
    Image.new("RGB", (40, 40), "blue").save(stream, "PNG")
    return base64.b64encode(stream.getvalue()).decode()


def reply(data, status=200):
    return SimpleNamespace(status_code=status, headers={}, json=lambda: data)


def chat_response(data):
    raw = data if isinstance(data, str) else json.dumps(data)
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop",
                           message=SimpleNamespace(content=raw))], usage=None)


class MigrationTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)
        get_deepseek_client.cache_clear()
        self.addCleanup(get_deepseek_client.cache_clear)
        offline = patch("socket.socket.connect", side_effect=AssertionError("unexpected connection"))
        offline.start()
        self.addCleanup(offline.stop)

    def test_configuration_and_empty_key(self):
        self.assertEqual(model_endpoint(True)[1], model_endpoint(False)[1])
        self.assertFalse(configuration_errors(True))
        self.assertEqual(model_endpoint(True)[1], "offline")

    def test_chat_and_response_validation(self):
        with patch.object(get_deepseek_client().chat.completions, "create",
                          return_value=chat_response({"ok": True})) as chat:
            self.assertTrue(call_llm_with_text_prompt("test")["parsed_response"]["ok"])
            self.assertEqual(chat.call_args.kwargs["model"], TEXT_MODEL)
        with self.assertRaises(ValueError):
            parse_revision('{"json":{}}')
        validate_citations(r"\citep{one, two}", {"one": 1, "two": 1})
        with self.assertRaises(ValueError):
            validate_citations(r"\cite{unknown}", {})
        with self.assertRaises(ValueError):
            validate_citations(r"%\cite{one}", {"one": 1}, require_citation=True)

    def test_qwen_edit(self):
        encoded = png()
        data = {"output": {"choices": [{"message": {"content": [
            {"image": "data:image/png;base64," + encoded}]}}]}}
        with patch("requests.post", return_value=reply(data)) as post:
            result = generate_image_with_qwen("Correct arrows", reference_image=encoded)
        self.assertTrue(base64.b64decode(result).startswith(b"\x89PNG"))
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["parameters"]["size"], "1536*864")
        self.assertIn("image", body["input"]["messages"][0]["content"][0])
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer offline")
        self.assertEqual(body["model"], IMAGE_MODEL)

    def test_plot_rejects_fabricated_numbers(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            render_chart(CHART, "A: 42, B: 44", "16:9")

    def test_verification(self):
        http = LiteratureHTTP()
        with patch.object(http, "fetch", return_value=[PAPER]) as fetch:
            self.assertIsNone(s2_title_search("Fiction", cutoff_date="2021-01", http=http))
            self.assertIsNone(s2_title_search(PAPER["title"], cutoff_date="2020-03", http=http))
            self.assertEqual(s2_title_search(PAPER["title"], cutoff_date="2020-04", http=http), PAPER)
            self.assertEqual(fetch.call_args.kwargs["headers"], {})
            os.environ["SEMANTIC_SCHOLAR_API_KEY"] = "test-s2"
            s2_title_search(PAPER["title"], http=http)
            self.assertEqual(fetch.call_args.kwargs["headers"], {"x-api-key": "test-s2"})

    def test_language_guard(self):
        en = r"\documentclass{article}\begin{document}\section{Introduction}English only.\end{document}"
        zh = en.replace("English only.", "中文正文。")
        self.assertEqual(localize_tex(en, "en"), en)
        self.assertEqual(localize_tex(localize_tex(zh, "zh"), "zh").count(ZH_INPUT), 1)
        for tex, lang in ((en, "zh"), (zh, "en")):
            with self.assertRaisesRegex(ValueError, "Paper language mismatch"):
                manuscript_tex(tex, lang)

    @unittest.skipUnless(shutil.which("pdflatex") and shutil.which("bibtex"), "needs TeX")
    def test_pipeline(self):
        for plotting in (False, True):
            with self.subTest(plotting=plotting), tempfile.TemporaryDirectory() as tmp:
                self.run_pipeline(Path(tmp), plotting, "en", "cvpr2025" if not plotting else "iclr2025")

    @unittest.skipUnless(shutil.which("xelatex") and shutil.which("bibtex"), "needs XeLaTeX")
    def test_chinese_pipeline(self):
        for plotting in (False, True):
            with self.subTest(plotting=plotting), tempfile.TemporaryDirectory() as tmp:
                self.run_pipeline(Path(tmp), plotting, "zh", "iclr2025" if not plotting else "cvpr2025")

    def run_pipeline(self, folder, plotting, language, venue):
        materials = folder / "materials"
        figures = materials / "figures"
        figures.mkdir(parents=True)
        (materials / "idea_sparse.md").write_text("Two methods A and B.")
        (materials / "experimental_log.md").write_text("Scores: A 42, B 45.")
        (figures / "input.png").write_bytes(base64.b64decode(png()))
        (figures / "info.json").write_text('[{"name":"input.png","caption":"Example"}]')
        out = folder / "results"
        template = ROOT / "templates" / venue
        is_zh = language == "zh"
        args = ["paper_writing_cli.py", "--raw_materials_dir", str(materials),
                "--latex_template_dir", str(template), "--output_dir", str(out),
                "--use_plotting", str(plotting), "--research_cutoff", "2025-01"]
        if not is_zh:  # Chinese exercises the CLI default.
            args += ["--paper_language", "en"]
        names = ["fig_diagram.png", "fig_chart.png"] if plotting else ["input.png"]
        graphics = "".join(r"\includegraphics[width=0.25\linewidth]{figures/" + name + "}" for name in names)
        template_text = (template / "template.tex").read_text()
        title = "多模态模型的对比研究" if is_zh else "Comparing Methods"
        caption = "实验结果对比" if is_zh else "Comparing scores"
        latex = template_text.replace("My Title", title).replace(
            "Introduction here.", ("引用检查" if is_zh else "Offline citation check") + r" \cite{Smith2020VerifiedResults}."
        ).replace("Experimental setup, results, and analysis here.",
                  r"\begin{figure}[ht]" + graphics + r"\caption{" + caption + r"}\end{figure}")
        if is_zh:
            latex = latex.replace("Abstract here.", "本研究比较了两种方法在多个场景中的表现。")
            latex = latex.replace("Methodology here.", r"\subsection{方法细节}使用相同测试集，比较模型准确率。")
            latex = latex.replace("Conclusion here.", "第二种方法的表现更好。")
            latex = latex.replace("Related work here.", "先前研究采用了同样的评价指标。")
        seen, engines = [], []

        os.environ["LITERATURE_CACHE_DIR"] = str(folder / "cache")

        def search(url, **kwargs):
            host = url.split("/")[2]
            engines.append(host)
            if host == "api.openalex.org":
                self.assertEqual(kwargs["params"]["search"], "test query")
                return reply({"results": [{
                    "id": "https://openalex.org/W123", "title": PAPER["title"],
                    "publication_year": PAPER["year"], "publication_date": PAPER["publicationDate"],
                    "authorships": [{"author": {"display_name": "A. Smith"}}],
                    "abstract_inverted_index": {"Example": [0], "abstract": [1]},
                    "primary_location": {"source": {"display_name": "Example"}},
                    "doi": "https://doi.org/10.1000/test",
                }]})
            if host == "export.arxiv.org":
                return reply({}, 503)
            if host == "dblp.org":
                return reply({}, 202)
            if host == "api.crossref.org":
                return reply({"message": {"DOI": "10.1000/test", "title": [PAPER["title"]],
                                          "author": [{"given": "A.", "family": "Smith"}],
                                          "container-title": ["Example"],
                                          "published": {"date-parts": [[2020, 3, 4]]}}})
            self.assertTrue(url.endswith("/paper/search/match"))
            return reply({}, 429) if plotting else reply({"data": [PAPER]})

        def model(**kw):
            self.assertEqual(kw["model"], TEXT_MODEL)
            content = kw["messages"][-1]["content"]
            images = []
            if isinstance(content, list):
                images = [c["image_url"]["url"] for c in content if c["type"] == "image_url"]
                text = "".join(c["text"] for c in content if c["type"] == "text").strip()
            else:
                text = content.strip()
            if not text.startswith("Write one short"):
                expected = "Simplified Chinese" if is_zh else "English"
                self.assertIn(f"Required output language: {expected}", kw["messages"][0]["content"])
            if text.startswith("'idea.md'"):
                self.assertEqual(ZH_INPUT in text, is_zh)
                if is_zh:
                    self.assertNotIn("All manuscripts must be in English.", text)
                return chat_response({
                    "intro_related_work_plan": {"introduction_strategy": {"search_directions": ["test"]}},
                    "section_plan": [], "plotting_plan": [
                        {"figure_id": "fig_diagram", "plot_type": "diagram", "data_source": "idea.md"},
                        {"figure_id": "fig_chart", "plot_type": "plot", "data_source": "experimental_log.md"},
                    ],
                })
            if text.startswith("Write one short"):
                return chat_response({"query": "test query"})
            if text.startswith("Rank actual"):
                return chat_response({"selected": [{"index": 99, "reason": "hallucinated"},
                                                   {"index": 0, "reason": "on topic"}]})
            if text.startswith("Generate the LaTeX"):
                self.assertIn("Smith2020VerifiedResults", text)
                return chat_response(latex)
            if text.startswith("Here are the input"):
                self.assertEqual(len(images), len(names))
                seen.append("writer")
                return chat_response(latex)
            if text.startswith("REFLECTION ITERATION"):
                self.assertTrue(images)
                seen.append("revision")
                return chat_response("```json\n{}\n```\n```latex\n" + latex + "\n```")
            if text.startswith("Analyze the provided page"):
                self.assertTrue(images)
                seen.append("format")
                if plotting:
                    return chat_response({"other_issues": [{"detected_issue": "Adjust spacing."}]})
                return chat_response({"figure_and_tables": {}, "other_issues": []})
            if text.startswith("You are a LaTeX formatting expert"):
                seen.append("layout_fix")
                return chat_response(latex)
            if text.startswith("Chart instructions:"):
                spec = dict(CHART, labels=["方法甲", "方法乙"], y_label="准确率") if is_zh else CHART
                return chat_response(spec)
            if text.startswith("Target "):
                self.assertTrue(images)
                seen.append("critic")
                return chat_response({"critic_suggestions": "No changes needed."})
            if text.startswith("## INPUT DATA"):
                self.assertTrue(images)
                seen.append("caption")
                return chat_response(caption)
            if text.startswith(("Now, based", "Detailed Description:")):
                return chat_response("A diagram of two methods.")
            seen.append("review")
            return chat_response({"Overall": 7, "Confidence": 4})

        image_response = {"output": {"choices": [{"message": {"content": [
            {"image": "data:image/png;base64," + png()}]}}]}}
        with patch.object(sys, "argv", args), patch("requests.get", side_effect=search), \
             patch("requests.post", return_value=reply(image_response)) as generate, \
             patch.object(get_deepseek_client().chat.completions, "create", side_effect=model), \
             patch("utils.paper_banana_utils.PB_DIR", str(folder / "empty")):
            paper_writing_cli.main()
        self.assertEqual(generate.call_count, int(plotting))
        if plotting:
            prompt = generate.call_args.kwargs["json"]["input"]["messages"][0]["content"][-1]["text"]
            self.assertIn("Simplified Chinese" if is_zh else "English", prompt)
            info = json.loads((out / "latex_writeup/figures/info.json").read_text())
            self.assertEqual([item["caption"] for item in info], [caption, caption])
        self.assertCountEqual(engines, ["api.openalex.org", "export.arxiv.org", "dblp.org",
                                        "api.crossref.org", "api.semanticscholar.org"])
        self.assertTrue({"writer", "review", "revision", "format"}.issubset(seen))
        if plotting:
            self.assertIn("layout_fix", seen)
            self.assertEqual(seen.count("critic"), 2)
            self.assertEqual(seen.count("caption"), 2)
        citation_map = json.loads((out / "literature_agent_output/citation_map.json").read_text())
        item = citation_map["Smith2020VerifiedResults"]
        self.assertEqual(item["paper_id"], "doi:10.1000/test" if plotting else "id123")
        self.assertEqual(item["verification"], "cross_checked")
        self.assertEqual(item["abstract_source"], "s2" if not plotting else "openalex")
        self.assertEqual(len(citation_map), 1)
        self.assertTrue((out / "final_paper.pdf").read_bytes().startswith(b"%PDF"))
        work = out / "content_refinement_workdir"
        self.assertIn("{Smith2020VerifiedResults}", (work / "initial_draft.bbl").read_text())
        self.assertEqual((template / "template.tex").read_text(), template_text)
        self.assertEqual((work / "paper_zh.tex").exists(), is_zh)
        self.assertEqual((out / "latex_writeup/paper_zh.tex").exists(), is_zh)
        self.assertTrue((work / "refined_paper_v1.pdf").is_file())
        if plotting:
            self.assertTrue((work / "formatted_candidate_v1.pdf").is_file())
        for log_path in work.glob("*.log"):
            log = log_path.read_text(errors="replace")
            self.assertNotIn("Missing character:", log)
            self.assertIn("XeTeX" if is_zh else "pdfTeX", log)
        text = "".join(load_paper(str(out / "final_paper.pdf")).split())
        self.assertIn(caption.replace(" ", ""), text)
        if is_zh:
            for phrase in (title, "摘要", "引言", "方法细节", "参考文献"):
                self.assertIn(phrase, text)
        else:
            self.assertIn("introduction", text.casefold())
            self.assertNotIn("参考文献", text)
        self.assertFalse([line for line in (work / "initial_draft.log").read_text().splitlines() if line.startswith("!")])


if __name__ == "__main__":
    unittest.main()
