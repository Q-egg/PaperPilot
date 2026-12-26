"""Align manuscript and chart measurements with a local log, without guessing values."""
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from research_core.manuscript.text import CITE, GRAPHIC, LABEL, REF, norm, sentences

_NUMBER = re.compile(
    r"(?<![a-zA-Z0-9_])[-+−]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[Ee][+-]?\d+)?(?![0-9])(?=ms\b|s\b|GB\b|MB\b|[^a-zA-Z_]|$)"
)
_UNIT = re.compile(r"\s*(\\?%|ms\b|s\b|GB\b|MB\b|秒|毫秒|个百分点)", re.I)
_STRUCTURE = re.compile(
    r"\\(?:begin|end|[a-z]*section|paragraph|url|input|bibliography)\*?(?:\[[^\]]*\])?\{[^{}]*\}|"
    r"(?:\b(?:fig(?:ure)?s?|tables?|sec(?:tion)?|equation|algorithm)\.?\s*|[图表第]\s*)\d+(?:[.]\d+)*|"
    r"\\(?:vspace|hspace|fontsize|multicolumn|multirow)\*?\{[^{}]+\}|"
    r"\d*\.?\d+\s*\\(?:line|text|column)width", re.I
)
_WORD = re.compile(r"[a-zA-Z][a-zA-Z0-9]*|[\u3400-\u9fff]+")
_STOP = frozenset("""
a an the and at on to of in with for from by our ours this that these is as has was are be
were we model method models methods proposed approach achieved achieves achieve reached reaches
scored showed shows show reported reports obtains obtained yields is result results code value
percent percentage textbf textit emph mathbf our test experiments measured
""".split())
_CN_TERMS = {"准确率": "accuracy", "精确率": "precision", "召回率": "recall",
             "延迟": "latency", "时延": "latency", "得分": "score", "损失": "loss"}


def _mask(match):
    return " " * len(match[0])


def _words(text):
    keys = set()
    for word in _WORD.findall(text):
        if word[0] >= "\u3400":
            for term, canonical in _CN_TERMS.items():
                if term in word:
                    keys.add(canonical)
            cleaned = re.sub(r"准确率|精确率|召回率|延迟|时延|得分|损失|"
                             r"我们的|本方法|本模型|本文|方法|模型|获得|取得|达到了?|提升到|结果|为|的|是", "", word)
            if len(cleaned) >= 2:
                keys.add(cleaned)
        elif word == "A" or word.lower() not in _STOP:
            keys.add(word.lower())
    return frozenset(keys)


def _number(value):
    return Decimal(str(value).replace(",", "").replace("−", "-"))


def _unit(tail):
    match = _UNIT.match(tail)
    if match is None:
        return ""
    unit = match[1].lstrip("\\").casefold()
    return {"秒": "s", "毫秒": "ms"}.get(unit, unit)


def _cell(row, column):
    """Keep the two axes separate, including digits lost by loose prose matching."""
    label, metric = (" ".join(norm(str(v)).replace("**", "").replace(r"\%", "%").split())
                     for v in (row, column))
    # Direction arrows describe the preferred trend, not a different metric.
    metric = re.sub(r"(?:\(\s*[↑↓]\s*\)|[↑↓])$", "", metric).strip()
    suffix = re.search(r"(?:\(\s*(%|ms|s|gb|mb|毫秒|秒|个百分点)\s*\)|(%))$", metric)
    unit = "%" if "%" in metric else ""
    if suffix:
        unit = _unit(suffix[1] or suffix[2])
        metric = metric[:suffix.start()].strip()
    return ((label, metric) if label and metric else None), unit


@dataclass(frozen=True)
class Reading:
    value: Decimal
    raw: str
    keys: frozenset
    unit: str
    source: str
    offset: int = 0
    cell: tuple[str, str] | None = None


def _values(text, *, offset=0, axes=None, source=""):
    """Do not bind A's value to B in e.g. 'A 42, B 45'."""
    label = " ".join(axes or ())
    cell, header_unit = _cell(*axes) if axes else (None, "")
    matches = list(_NUMBER.finditer(text))
    for i, match in enumerate(matches):
        before = text[matches[i-1].end() if i else 0:match.start()]
        after = text[match.end():matches[i+1].start() if i+1 < len(matches) else len(text)]
        left = re.split(r"[,，;；&|\n]|\band\b", before)[-1]
        right = re.split(r"[,，;；&|\n]|\band\b", after)[0]
        right = _UNIT.sub("", right, count=1)
        keys = _words(label + " " + left)
        if not keys or len(matches) == 1:
            keys |= _words(right)
        unit = _unit(after) or header_unit
        yield Reading(_number(match[0]), match[0], keys, unit, source or text, offset+match.start(), cell)


def _log_values(log):
    if isinstance(log, dict):
        log = "\n".join(f"{key}: {value}" for key, value in log.items())
    headings = []
    for line in str(log or "").splitlines():
        line = line.strip().replace("**", "")
        if not line or line.startswith("#"):
            headings = []
            continue
        if line.startswith("|") and line.count("|") >= 2:
            cells = [s.strip() for s in line.strip("|").split("|")]
            if all(re.fullmatch(r":?-+:?", cell) for cell in cells):
                continue
            if not headings:
                headings = cells
                continue
            for i, value in enumerate(cells[1:], start=1):
                header = headings[i] if i < len(headings) else ""
                yield from _values(value, axes=(cells[0], header), source=line)
        else:
            headings = []
            for _, sentence in sentences(_STRUCTURE.sub(_mask, line)):
                yield from _values(sentence, source=line)


class Measurements:
    def __init__(self, log):
        self.values = list(_log_values(log))
        self.cells = defaultdict(list)
        for entry in self.values:
            if entry.cell:
                self.cells[entry.cell].append(entry)

    def _check(self, reading):
        # A comparison sentence can name multiple methods before the first number.
        # Never mix it into the evidence for a cell with a known row AND column.
        direct = self.cells.get(reading.cell)
        if direct:
            compatible = direct
        else:
            compatible = [entry for entry in self.values if entry.keys and reading.keys and
                          (entry.keys <= reading.keys or reading.keys <= entry.keys)]
            if compatible:
                best = max(len(row.keys & reading.keys) for row in compatible)
                compatible = [row for row in compatible if len(row.keys & reading.keys) == best]
        same_unit = [row for row in compatible or self.values
                     if not (row.unit and reading.unit) or row.unit == reading.unit]
        if direct and reading.unit:
            same_unit = [row for row in direct if row.unit == reading.unit] or same_unit
        # Repeated tables must agree. The plotted value cannot decide which source to trust.
        values = {row.value for row in same_unit}
        units = {row.unit for row in same_unit if row.unit}
        ambiguous = bool(direct) and (len(values) > 1 or len(units) > 1)
        if not ambiguous and reading.value in values:
            return None
        expected = None
        if compatible and len(values) == 1 and not ambiguous:
            if direct or len({row.keys for row in same_unit}) == 1:
                expected = same_unit[0].raw
        sources = (same_unit or compatible) if compatible else ()
        evidence = {"source": "experimental_log", "found": reading.raw,
                    "unit": reading.unit, "expected": expected,
                    "lines": list(dict.fromkeys(row.source for row in sources))[:3]}
        if ambiguous:
            evidence["reason"] = "ambiguous_cell"
        return {"type": "numeric", "evidence": evidence, "start": reading.offset,
                "end": reading.offset+len(reading.raw), "actual": reading.raw,
                "replacement": expected,
                "suggestion": (f"按实验日志将 {reading.raw} 改为 {expected}。" if expected
                               else "核对实验日志、指标与单位，补充可验证的数据来源。")}

    def check_text(self, visible):
        for start, sentence in sentences(visible):
            # External results belong to their cited sources, not the author's experiment.
            if CITE.search(sentence):
                continue
            for pattern in (LABEL, REF, GRAPHIC, _STRUCTURE):
                sentence = pattern.sub(_mask, sentence)
            for reading in _values(sentence, offset=start):
                problem = self._check(reading)
                if problem:
                    yield problem

    def check_figure(self, figure):
        caption = str(figure.get("caption", ""))
        for issue in self.check_text(caption):
            yield {**issue["evidence"], "field": "caption"}
        chart = figure.get("chart", figure)
        if not isinstance(chart, dict) or not (chart.get("series") or chart.get("labels")):
            return
        labels = chart.get("labels", [])
        if not labels or not chart.get("series"):
            yield {"field": "chart", "reason": "missing_labels_or_series"}
            return
        for row in chart["series"]:
            series = row.get("name", "")
            if len(row.get("values", [])) != len(labels):
                yield {"field": "chart", "series": series, "reason": "shape_mismatch"}
                continue
            for label, value in zip(labels, row["values"]):
                try:
                    amount = _number(value)
                    if not amount.is_finite():
                        raise ValueError("nonfinite")
                except ArithmeticError:
                    amount = None
                except ValueError:
                    amount = None
                if amount is None:
                    yield {"field": "chart", "series": series, "label": label, "reason": "invalid_value"}
                    continue
                keys = _words(f"{label} {series}")
                cell, unit = _cell(label, series)
                problem = self._check(Reading(amount, str(value), keys, unit, str(label), cell=cell))
                if problem:
                    yield {**problem["evidence"], "field": "chart", "series": series, "label": label}
