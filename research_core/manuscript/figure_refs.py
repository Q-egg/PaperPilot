"""One mapping from figure plans to the labels actually emitted by LaTeX."""
import re
from collections import Counter

from .text import REF, active


def figure_label(index):
    return f"fig:auto{index}"


def figure_aliases(figures):
    """Accept only unambiguous aliases and never shadow a reserved positional label."""
    pairs = []
    for i, item in enumerate(figures):
        aliases = {item.get("label") or ""}
        if item.get("figure_id"):
            aliases.add("fig:" + item["figure_id"])
        for alias in aliases:
            if re.fullmatch(r"fig:[A-Za-z0-9_-]+", alias) and not re.fullmatch(r"fig:auto\d+", alias):
                pairs.append((alias, figure_label(i)))
    counts = Counter(key for key, _ in pairs)
    return {key: value for key, value in pairs if counts[key] == 1}


def resolve_figure_refs(text, figures):
    aliases = figure_aliases(figures)
    if not aliases:
        return text
    for match in reversed(list(REF.finditer(active(text)))):
        keys = [part.strip() for part in match[1].split(",")]
        if any(key in aliases for key in keys):
            labels = ",".join(aliases.get(key, key) for key in keys)
            text = text[:match.start(1)] + labels + text[match.end(1):]
    return text


def figure_context(figures):
    """Do not pass paths, image bytes or filesystem metadata to model prompts."""
    return [
        {"label": figure_label(i), **{k: f[k] for k in ("figure_id", "caption", "chart", "summaries") if k in f}}
        for i, f in enumerate(figures)
    ]
