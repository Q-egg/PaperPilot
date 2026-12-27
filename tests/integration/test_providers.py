"""No credentials or network needed. End-to-end compilation uses the local TeX toolchain."""

import base64
import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from research_core.figures.chart_renderer import render_chart
from research_core.literature.http_client import LiteratureHTTP
from research_core.literature.providers.semantic_scholar import s2_title_search
from research_core.llm.llm_client import call_llm_with_text_prompt
from research_core.llm.model_config import IMAGE_MODEL, TEXT_MODEL, configuration_errors, model_endpoint
from research_core.llm.providers.deepseek import get_deepseek_client
from research_core.llm.providers.qwen_image import generate_image_with_qwen
from research_core.llm.response_parser import parse_json
from research_core.manuscript.bibliography import validate_citations
from research_core.manuscript.language import ZH_INPUT, language_instruction, localize_tex, manuscript_tex

PAPER = {
    "title": "Verified Results",
    "year": 2020,
    "authors": [{"name": "A. Smith"}],
    "paperId": "id123",
    "citationCount": 27,
    "externalIds": {"DOI": "10.1000/test"},
    "abstract": "Example for an offline pipeline test.",
    "venue": "Example",
    "publicationDate": "2020-03-04",
}
CHART = {"kind": "bar", "labels": ["A", "B"], "series": [{"name": "Score", "values": [42, 45]}]}
ENV = {
    "ALIYUN_API_KEY": "offline",
    "OPENALEX_API_KEY": "",
    "SEMANTIC_SCHOLAR_API_KEY": "",
    "DEEPSEEK_BASE_URL": "https://example.invalid/compatible-mode/v1",
    "QWEN_IMAGE_BASE_URL": "https://example.invalid/api/v1",
}


def png():
    stream = io.BytesIO()
    Image.new("RGB", (40, 40), "blue").save(stream, "PNG")
    return base64.b64encode(stream.getvalue()).decode()


def reply(data, status=200):
    return SimpleNamespace(status_code=status, headers={}, json=lambda: data)


def chat_response(data):
    raw = data if isinstance(data, str) else json.dumps(data)
    return SimpleNamespace(
        choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=raw))], usage=None
    )


class ProviderContractTests(unittest.TestCase):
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
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "second", "DEEPSEEK_API_KEY": "third"}):
            for image in (True, False):
                self.assertEqual(model_endpoint(image)[1], "offline")
                with patch.dict(os.environ, {"ALIYUN_API_KEY": ""}):
                    self.assertEqual(model_endpoint(image)[1], "second")
                with patch.dict(os.environ, {"ALIYUN_API_KEY": "", "DASHSCOPE_API_KEY": ""}):
                    self.assertEqual(model_endpoint(image)[1], "third")

    def test_json_repair_preserves_fenced_and_fallback_paths(self):
        broken = '{"source": "a\x01b\\q", "values": [1, 2,],}'
        for response in (f"```json{broken}```", f"```json invalid ``` text {broken}"):
            self.assertEqual(parse_json(response), {"source": r"ab\q", "values": [1, 2]})
        self.assertEqual(parse_json('answer [1,2,]'), [1, 2])
        self.assertIsNone(parse_json("not json"))

    def test_chat_and_response_validation(self):
        with patch.object(
            get_deepseek_client().chat.completions, "create", return_value=chat_response({"ok": True})
        ) as chat:
            self.assertTrue(call_llm_with_text_prompt("test")["parsed_response"]["ok"])
            self.assertEqual(chat.call_args.kwargs["model"], TEXT_MODEL)
        with patch.object(
            get_deepseek_client().chat.completions,
            "create",
            return_value=chat_response("unparseable output"),
        ):
            with self.assertRaisesRegex(ValueError, "could not parse"):
                call_llm_with_text_prompt("test")
        validate_citations(r"\citep{one, two}", {"one": 1, "two": 1})
        with self.assertRaises(ValueError):
            validate_citations(r"\cite{unknown}", {})
        with self.assertRaises(ValueError):
            validate_citations(r"%\cite{one}", {"one": 1}, require_citation=True)

    def test_qwen_edit(self):
        encoded = png()
        data = {
            "output": {
                "choices": [{"message": {"content": [{"image": "data:image/png;base64," + encoded}]}}]
            }
        }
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

    def test_language_instruction_preserves_shared_prompt_rules(self):
        for code, target in (("zh", "Simplified Chinese (简体中文)"), ("en", "English")):
            with self.subTest(language=code):
                prompt = language_instruction(code)
                self.assertIn(f"Required output language: {target}.", prompt)
                self.assertIn("citation keys, numbers, math, file paths and LaTeX commands", prompt)
                self.assertIn("Keep JSON keys", prompt)
                self.assertNotIn(ZH_INPUT, prompt)
        with self.assertRaisesRegex(ValueError, "Unsupported paper language"):
            language_instruction("unsupported")

    def test_language_guard(self):
        en = r"\documentclass{article}\begin{document}\section{Introduction}English only.\end{document}"
        zh = en.replace("English only.", "中文正文。")
        self.assertEqual(localize_tex(en, "en"), en)
        self.assertEqual(localize_tex(localize_tex(zh, "zh"), "zh").count(ZH_INPUT), 1)
        for tex, lang in ((en, "zh"), (zh, "en")):
            with self.assertRaisesRegex(ValueError, "Paper language mismatch"):
                manuscript_tex(tex, lang)
