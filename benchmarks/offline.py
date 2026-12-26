"""Provider doubles for a fixed offline workload. No authored text, TeX or checks are mocked in the engine."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
import threading
import time
from unittest.mock import patch

import pymupdf

from orchestra.manuscript import FIELDS, template
from orchestra.nodes import INSTRUCTIONS
from orchestra.reliability import GatewayError
from utils.chart_utils import render_chart
from utils.literature.records import Publication
from utils.search_utils import SearchHit

DATA = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))
CASES = {row["id"]: row for row in DATA["cases"]}
MODEL = "fixture-routing-v1"
PRICES = {MODEL: {"input": 1, "output": 2}}
QUERY = "sparse dense routing"
PLAN = {"figure_id": "accuracy", "title": "Validation accuracy", "plot_type": "plot",
        "data_source": "experimental_log.md", "objective": "Compare accuracy", "aspect_ratio": "16:9"}


def prepare(folder, case):
    """Generate real two-page source documents and numeric input plots, all from the fixture."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "idea_sparse.md").write_text(DATA["goal"])
    if case != "missing":
        (folder / "experimental_log.md").write_text(DATA["experimental_log"])
    if not CASES[case].get("auto"):
        figures = folder / "figures"
        figures.mkdir(exist_ok=True)
        chart = render_chart(DATA["chart"], DATA["experimental_log"], "16:9")
        (figures / "accuracy.png").write_bytes(base64.b64decode(chart))
        (figures / "info.json").write_text(json.dumps([{"name": "accuracy.png", "caption": PLAN["title"]}]))
    if case == "outage":
        return
    papers = folder / "papers"
    papers.mkdir(exist_ok=True)
    for paper in DATA["sources"]:
        with pymupdf.open() as pdf:
            pdf.new_page().insert_text((60, 80), paper["title"])
            page = pdf.new_page()
            page.insert_text((60, 70), "2. Results")
            page.insert_text((60, 120), paper["claim"])
            pdf.save(papers / (paper["id"] + ".pdf"), no_new_id=True)
        meta = {"title": paper["title"], "authors": [paper["author"]], "year": paper["year"]}
        (papers / (paper["id"] + ".json")).write_text(json.dumps(meta))


def generated_sections(case):
    sections = DATA["sections"].copy()
    if case == "wrong_reference":
        sections["related"] = sections["related"].replace("Lin2024SparseRouting", "Wu2024DenseRouting")
    if case == "wrong_number":
        sections["experiments"] = sections["experiments"].replace("91", "97")
    if case == "unsupported":
        sections["related"] = sections["related"].replace("selected experts", "every available expert")
    if case == "outage":
        sections["related"] = "Evidence pending."
    return sections


def legacy_tex(case):
    source = (template("cvpr2025") / "template.tex").read_text()
    sections = generated_sections(case)
    sections["experiments"] += r"\includegraphics[width=\linewidth]{figures/accuracy.png}"
    for name, placeholder in FIELDS.items():
        source = source.replace(placeholder, sections[name])
    return source.replace("My Title", "Sparse routing")


def _units(value):
    """Deterministic token proxy for the simulated provider. Never a live token count."""
    return len(re.findall(r"\w+|[^\s\w]", value))


class Offline:
    def __init__(self, case, latency=.025):
        self.case = case
        self.latency = latency
        self.interrupted = False
        self.counts = []
        self.errors = []
        self.lock = threading.Lock()
        self.offline = case == "outage"

    @contextmanager
    def providers(self):
        """Replace the remote boundary. Any stray network connection is a test failure."""
        dummy = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=self.chat)))
        environment = {
            "ALIYUN_API_KEY": "fixture", "DEEPSEEK_BASE_URL": "https://fixture.invalid/v1",
            "QWEN_IMAGE_BASE_URL": "https://fixture.invalid/image", "LANGFUSE_BASE_URL": "",
            "LANGFUSE_HOST": "", "LANGFUSE_SECRET_KEY": "", "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false", "ORCHESTRA_FALLBACK_MODELS_JSON": "{}",
            "ORCHESTRA_PRICES_JSON": json.dumps(PRICES),
            "ORCHESTRA_LIMITS_JSON": json.dumps({"model": {"backoff": .001, "rpm": 2000,
                "user_rpm": 2000, "tpm": 5000000, "user_tpm": 5000000, "concurrency": 8, "user_concurrency": 6},
                "tool": {"rpm": 1000, "user_rpm": 1000}}),
        }
        def blocked(*_args, **_kw):
            self.errors.append("unexpected network access")
            raise AssertionError("unexpected network access")
        with patch.dict(os.environ, environment), patch("socket.socket.connect", side_effect=blocked), \
             patch("utils.deepseek_utils.get_deepseek_client", return_value=dummy), \
             patch("utils.search_utils.FreePaperSearch.search", side_effect=self.search), \
             patch("utils.search_utils.MetadataResolver.resolve", side_effect=lambda hit, cutoff: list(hit.records)):
            yield self
        assert not self.errors, self.errors

    def search(self, query, cutoff):
        time.sleep(self.latency)
        if self.offline:
            return []
        return [SearchHit((Publication("openalex", p["title"], "https://example.invalid/" + p["id"],
                                       p["year"], (p["author"],), p["claim"], "Fixture",
                                       identifier=p["id"]),)) for p in DATA["sources"]]

    def chat(self, messages, **kwargs):
        system = messages[0]["content"] if messages[0]["role"] == "system" else ""
        prompt = messages[-1]["content"]
        images = 0
        if isinstance(prompt, list):
            images = sum(part["type"] == "image_url" for part in prompt)
            prompt = " ".join(part["text"] for part in prompt if part["type"] == "text")
        prompt = prompt.strip()
        op = next((name for name, prefix in INSTRUCTIONS.items() if system.startswith(prefix)), "legacy")
        time.sleep(self.latency)
        if self.case == "resume" and (op == "write" or prompt.startswith("Here are the input")):
            with self.lock:
                if not self.interrupted:
                    self.interrupted = True
                    error = GatewayError("cancelled")
                    error.usage = {"prompt_tokens": 0, "completion_tokens": 0}
                    raise error
        if op == "outline":
            data = {"title": "Sparse routing", "sections": {k: "Evaluate " + k for k in FIELDS},
                    "queries": [QUERY], "plotting_plan": [PLAN]}
        elif op == "write":
            section = re.search(r"\[private.section\] (\w+)", prompt)[1]
            data = {"text": generated_sections("supplied" if self.case == "outage" and not self.offline else self.case)[section]}
        elif op == "review":
            data = {"issues": []}
        elif op == "revise":
            # No credit for fabricated corrections by the simulated LLM.
            data = {"text": re.search(r"\[private.original\] (.+)", prompt)[1]}
        elif op == "plot":
            if self.offline:
                error = GatewayError("unavailable")
                error.usage = {"prompt_tokens": 0, "completion_tokens": 0}
                raise error
            data = {"caption": PLAN["title"], "chart": DATA["chart"]}
        else:
            data = self._legacy(prompt)
        text = data if isinstance(data, str) else json.dumps(data)
        inp = _units(system + " " + prompt) + 256 * images
        out = _units(text)
        with self.lock:
            self.counts.append((op, inp, out))
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=text))],
                               usage=SimpleNamespace(prompt_tokens=inp, completion_tokens=out, total_tokens=inp + out))

    def _legacy(self, text):
        if text.startswith("'idea.md'"):
            return {"intro_related_work_plan": {"introduction_strategy": {"search_directions": [QUERY]}},
                    "section_plan": [], "plotting_plan": [PLAN]}
        if text.startswith("Write one short"):
            return {"query": QUERY}
        if text.startswith("Rank actual"):
            return {"selected": [{"index": i, "reason": "routing"} for i in (0, 1)]}
        if text.startswith(("Generate the LaTeX", "Here are the input")):
            return legacy_tex(self.case)
        if text.startswith("REFLECTION ITERATION"):
            return "```json\n{}\n```\n```latex\n" + legacy_tex(self.case) + "\n```"
        if text.startswith("Analyze the provided page"):
            return {"figure_and_tables": {}, "other_issues": []}
        if text.startswith(("Now, based", "Detailed Description:")):
            return "Compare accuracy."
        if text.startswith("Chart instructions:"):
            if self.offline:
                error = GatewayError("unavailable")
                error.usage = {"prompt_tokens": 0, "completion_tokens": 0}
                raise error
            return DATA["chart"]
        if text.startswith("## INPUT DATA"):
            return PLAN["title"]
        return {"Overall": 7, "Confidence": 4}
