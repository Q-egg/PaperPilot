"""Align manuscript and chart measurements with a local log, without guessing values."""
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from statistics import fmean, median

from research_core.manuscript.text import CITE, GRAPHIC, LABEL, REF, norm, sentences
from research_core.manuscript.figure_refs import figure_aliases, figure_label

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
             "延迟": "latency", "时延": "latency", "得分": "score", "损失": "loss",
             "内存": "memory", "速度": "speed", "吞吐量": "throughput"}
_METRICS = set(_CN_TERMS.values()) | {"f1", "auc", "error", "runtime", "duration"}
_AGGREGATE = re.compile(r"\b(mean|average|median)\b|均值|平均值?|中位数", re.I)
_GROUP_SCOPE = re.compile(
    r"\b(?:chart|figure|across (?:the |both |two |all )*(?:methods|groups|models|categories))\b"
    r"|图中|图表|跨(?:方法|组别|模型)|各(?:方法|组别|模型)", re.I
)
_DISCLAIMER = re.compile(
    r"\bnot (?:an? )?repeated[- ](?:runs?|trials?)(?: estimate)?\b"
    r"|(?:不代表|并非|不是)(?:多次|重复)(?:实验|试验|运行)"
)
_REPEATED = re.compile(
    r"\b(?:runs?|seeds?|trials?|folds?|replicates?|repetitions?)\b|(?:多次|重复)(?:实验|试验|运行)|多轮"
)


def _mask(match):
    return " " * len(match[0])


def _words(text):
    keys = set()
    for word in _WORD.findall(text):
        if word[0] >= "\u3400":
            for term, canonical in _CN_TERMS.items():
                if term in word:
                    keys.add(canonical)
            cleaned = re.sub("|".join(_CN_TERMS) + r"|"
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


def scoped_measurements(visible):
    """Find measurements for placement rules, excluding LaTeX identifiers and versions."""
    for pattern in (CITE, LABEL, REF, GRAPHIC, _STRUCTURE):
        visible = pattern.sub(_mask, visible)
    for match in _NUMBER.finditer(visible):
        unit = _unit(visible[match.end():])
        if not unit:
            prefix = visible[max(0, match.start()-48):match.start()]
            if "." not in match[0] or re.search(r"[a-zA-Z]\w*-$|\bversion\s+$", prefix, re.I):
                continue
        yield _number(match[0]), unit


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
        self.derivations = []
        self.aliases = {}
        self.has_chart = False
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

    def _series_values(self, labels, series):
        """Bind every operand to a unique method, metric and unit from the log."""
        values = series.get("values", [])
        metric = series.get("name", "")
        if len(labels) < 2 or len(labels) != len(values) or len(set(map(norm, labels))) != len(labels):
            return
        operands = []
        for label, value in zip(labels, values):
            cell, unit = _cell(label, metric)
            if not cell:
                return
            keys = _words(f"{label} {cell[1]}")
            rows = self.cells.get(cell) or [
                row for row in self.values if not row.cell and keys and row.keys == keys
            ]
            if unit:
                rows = [row for row in rows if row.unit == unit]
            if len({(r.value, r.unit) for r in rows}) != 1:
                return
            row = rows[0]
            if row.value != _number(value):
                return
            operands.append(row)
        if len({r.unit for r in operands}) == 1:
            return operands

    def bind_figures(self, figures):
        """Recompute statistics from logged cells, never trust a model's summary."""
        self.derivations = []
        self.aliases = figure_aliases(figures)
        self.has_chart = any(f.get("chart") for f in figures)
        for i, figure in enumerate(figures):
            chart = figure.get("chart") or {}
            if not isinstance(chart, dict):
                continue
            labels = chart.get("labels") or []
            for series, summary in zip(chart.get("series", []), figure.get("summaries", [])):
                if not isinstance(summary, dict) or summary.get("count") != len(labels):
                    continue
                try:
                    rows = self._series_values(labels, series)
                    if not rows:
                        continue
                    values = [r.value for r in rows]
                    # The isolated MCP worker uses binary floats. Reproduce its rounding
                    # exactly while keeping the logged decimal values for the manuscript.
                    floats = list(map(float, values))
                    for kind, value, worker in (("mean", sum(values) / len(values), fmean(floats)),
                                                ("median", median(values), median(floats))):
                        if type(summary.get(kind)) not in (float, int) or summary[kind] not in (worker, float(value)):
                            continue
                        self.derivations.append({
                            "figure": figure_label(i), "metric": series.get("name", ""),
                            "statistic": kind, "unit": rows[0].unit, "value": str(value),
                            "formula": "sum(values) / len(values)" if kind == "mean" else "median(values)",
                            "labels": labels, "operands": [r.raw for r in rows],
                            "sources": [r.source for r in rows],
                        })
                except (ValueError, TypeError, ArithmeticError):
                    continue

    def _derived(self, reading, sentence, refs):
        # Never use a cross-method statistic to justify a result for a single method.
        numbers = list(_NUMBER.finditer(sentence))
        if len(numbers) != 1 or not (refs or _GROUP_SCOPE.search(sentence)):
            return None
        match = _AGGREGATE.search(sentence)
        if not match or match.start() > numbers[0].start():
            return None
        kind = "median" if match[0].lower() in ("median", "中位数") else "mean"
        scope = _DISCLAIMER.sub("", norm(sentence))
        if _REPEATED.search(scope):
            return False
        named = _words(scope) & _METRICS
        candidates = [d for d in self.derivations if d["statistic"] == kind
                      and (not refs or refs == {d["figure"]}) and named <= _words(d["metric"])]
        if len(candidates) != 1:
            return False
        item = candidates[0]
        if reading.value != _number(item["value"]) or (reading.unit and reading.unit != item["unit"]):
            return False
        if any(re.search(r"(?<![a-z0-9_])" + re.escape(norm(label)) + r"(?![a-z0-9_])", scope)
               for label in item["labels"]):
            return False
        metric = _words(item["metric"])
        # Reject an unrelated statistic, even if it happens to have the same value.
        link = norm(sentence[match.end():numbers[0].start()])
        link = re.sub(r"\bacross (?:the |both |two |all )*(?:methods|groups|models|categories)\b", "", link)
        link = re.sub(r"\b(?:of|for|is|was|equals?|reported|at|value)\b|为|是|等于|达到", "", link)
        if _words(link) - metric:
            return False
        return True

    def check_text(self, visible, *, figure=None):
        for start, sentence in sentences(visible):
            # External results belong to their cited sources, not the author's experiment.
            if CITE.search(sentence):
                continue
            refs = {self.aliases.get(key, key) for group in REF.findall(sentence)
                    for key in map(str.strip, group.split(",")) if key.startswith("fig:")}
            if figure:
                refs.add(figure)
            for pattern in (LABEL, REF, GRAPHIC, _STRUCTURE):
                sentence = pattern.sub(_mask, sentence)
            for reading in _values(sentence, offset=start):
                derived = self._derived(reading, sentence, refs) if self.has_chart else None
                if derived is True:
                    continue
                if derived is False:
                    yield {"type": "numeric", "actual": reading.raw, "replacement": None,
                           "evidence": {"reason": "unverified_statistic", "found": reading.raw,
                                        "unit": reading.unit},
                           "suggestion": "核对统计量的计算对象、单位和公式，不能用单组数值代替汇总。"}
                    continue
                problem = self._check(reading)
                if problem:
                    yield problem

    def check_figure(self, figure, *, label=None):
        caption = str(figure.get("caption", ""))
        for issue in self.check_text(caption, figure=label):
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
