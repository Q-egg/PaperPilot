"""Render declarative charts with local templates. Never execute model-generated code."""
import base64
import io
import math
import re
import threading
from decimal import Decimal
from typing import Literal

from matplotlib import font_manager
from matplotlib.figure import Figure
from matplotlib.text import Text
from pydantic import BaseModel, Field, FiniteFloat

from research_core.llm.providers.qwen_image import SIZES

_render_lock = threading.Lock()


class Series(BaseModel):
    name: str
    values: list[FiniteFloat] = Field(min_length=1, max_length=100)


class Chart(BaseModel):
    kind: Literal["bar", "line", "scatter", "radar"]
    labels: list[str] = Field(min_length=1, max_length=100)
    series: list[Series] = Field(min_length=1, max_length=12)
    x_label: str = ""
    y_label: str = ""


def render_chart(payload, source, aspect_ratio):
    chart = Chart.model_validate(payload)
    # Reject invented magnitudes before rendering. Labels and correspondence still need review.
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", source).replace("−", "-")
    values = {Decimal(n) for n in re.findall(r"[-+]?(?:\d*\.\d+|\d+)(?:[Ee][-+]?\d+)?", text)}
    for series in chart.series:
        if len(series.values) != len(chart.labels):
            raise ValueError("Each series must align with all chart labels.")
        if any(Decimal(str(v)) not in values for v in series.values):
            raise ValueError("Chart contains values missing from the experiment log.")
    with _render_lock:
        return _draw(chart, aspect_ratio)


def _draw(chart, ratio):
    width, height = map(int, SIZES[ratio].split("x"))
    figure = Figure(figsize=(width / 160, height / 160), layout="constrained")
    polar = chart.kind == "radar"
    ax = figure.subplots(subplot_kw={"polar": polar})
    x = list(range(len(chart.labels)))
    if polar:
        if len(x) < 3:
            raise ValueError("Radar charts require three or more axes.")
        x = [2 * math.pi * i / len(x) for i in x]
    numeric = chart.kind in ("scatter", "line") and all(
        re.fullmatch(r"[+-]?\d+(?:\.\d+)?", label) for label in chart.labels
    )
    if numeric:
        x = [float(label) for label in chart.labels]
    for i, row in enumerate(chart.series):
        if chart.kind == "bar":
            bar_width = 0.8 / len(chart.series)
            shift = (i - (len(chart.series) - 1) / 2) * bar_width
            ax.bar([t + shift for t in x], row.values, width=bar_width, label=row.name)
        elif chart.kind == "scatter":
            ax.scatter(x, row.values, label=row.name)
        elif polar:
            ax.plot(x + x[:1], row.values + row.values[:1], marker="o", label=row.name)
        else:
            ax.plot(x, row.values, marker="o", label=row.name)
    if not numeric:
        ax.set_xticks(x, chart.labels, rotation=30 if len(x) > 5 and not polar else 0)
    ax.set_xlabel(chart.x_label)
    ax.set_ylabel(chart.y_label)
    ax.grid(axis="y", alpha=0.22)
    ax.set_axisbelow(True)
    ax.legend()
    # Apply font fallback to this figure only. Other jobs may render English charts in parallel.
    texts = figure.findobj(Text)
    if any(re.search(r"[\u3400-\u9fff]", item.get_text()) for item in texts):
        fonts = {font.name for font in font_manager.fontManager.ttflist}
        candidates = ("Hiragino Sans GB", "Songti SC", "Noto Sans CJK SC", "Noto Serif CJK SC",
                      "Microsoft YaHei", "SimSun", "WenQuanYi Zen Hei", "Arial Unicode MS")
        family = next((font for font in candidates if font in fonts), None)
        if not family:
            raise RuntimeError("No Chinese font found for chart labels.")
        for item in texts:
            item.set_fontfamily(["DejaVu Sans", family])
    output = io.BytesIO()
    figure.savefig(output, format="png", dpi=160)
    return base64.b64encode(output.getvalue()).decode("ascii")
