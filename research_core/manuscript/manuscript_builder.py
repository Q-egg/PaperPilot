"""Fill a conference template with the current approved figures and section texts."""

import re
from pathlib import Path

from research_core.config.constants import TEMPLATES

from .bibliography import plain, validate_citations
from .figure_refs import figure_label, resolve_figure_refs
from .language import localize_tex, manuscript_tex
from .latex_validator import validate_fragment
from .text import active

FIELDS = {
    "abstract": "Abstract here.",
    "introduction": "Introduction here.",
    "related": "Related work here.",
    "method": "Methodology here.",
    "experiments": "Experimental setup, results, and analysis here.",
    "conclusion": "Conclusion here.",
}


def template(name):
    if name not in ("cvpr2025", "iclr2025"):
        raise ValueError("请选择 cvpr2025 或 iclr2025 模板。")
    return TEMPLATES / name


def _typeset(text, figures, lang):
    """Apply TeX typography at export only, keeping audited manuscript offsets intact."""
    text = resolve_figure_refs(re.sub(r"(?<=\d)%", r"\\%", text), figures)
    if lang == "en":
        # A plain \ref prints only the number. Leave named references and \cref alone.
        bare = r"\b(?:in|see|from|by|of|as)[ \t~]+(\\ref\{fig:auto\d+\})"
        for match in reversed(list(re.finditer(bare, active(text), re.I))):
            text = text[:match.start(1)] + "Figure~" + text[match.start(1):]
        quoted = r'(?<!\S)"([^"\n]+)"(?=[ \t~]*\\cite[a-z]*\{)'
        for match in reversed(list(re.finditer(quoted, active(text)))):
            text = text[:match.start()] + "``" + text[match.start(1):match.end(1)] + "''" + text[match.end():]
    return text


def compose(results, inputs, *, draft=False):
    figures = results["plot"]["figures"]
    lang = inputs["language"]
    sections = {key: _typeset(item["text"], figures, lang) for key, item in results["write"].items()}
    source = (template(inputs["template"]) / "template.tex").read_text()
    title = results["outline"].get("title") or inputs["goal"].splitlines()[0].lstrip("# ")[:120]
    source = source.replace(r"\title{My Title}", r"\title{" + plain(title) + "}")
    author = "匿名作者" if lang == "zh" else "Anonymous"
    source = re.sub(
        r"\\author\{Ambitious AI Researcher.*?\n\}",
        lambda _: r"\author{" + author + "}",
        source,
        count=1,
        flags=re.S,
    )
    if not draft:
        for text in sections.values():
            validate_fragment(text)
    blocks = []
    for i, figure in enumerate(figures):
        suffix = Path(figure["path"]).suffix.lower()
        if suffix not in {".png", ".jpeg", ".jpg", ".pdf"}:
            raise ValueError("不支持此图片类型。")
        blocks.append(
            "\n".join(
                [
                    r"\begin{figure}[ht]",
                    r"\centering",
                    rf"\includegraphics[width=\linewidth]{{figures/fig{i}{suffix}}}",
                    r"\caption{" + plain(figure.get("caption") or figure.get("title") or "") + "}",
                    rf"\label{{{figure_label(i)}}}",
                    r"\end{figure}",
                ]
            )
        )
    if draft:
        gaps = [g for n in ("search", "plot") for g in results[n].get("_gaps", [])]
        if gaps:
            sections["abstract"] = (
                r"\textbf{" + plain(" / ".join(gaps)) + "}\n\n" + sections.get("abstract", "")
            )
    sections["experiments"] = sections.get("experiments", "") + "\n\n" + "\n\n".join(blocks)
    extra = "\n".join(r"\section{" + plain(k) + "}\n" + v for k, v in sections.items() if k not in FIELDS)
    sections["conclusion"] = sections.get("conclusion", "") + "\n" + extra
    # A single pass prevents a section containing another template's placeholder from being changed.
    placeholders = {v: sections.get(k, "") for k, v in FIELDS.items()}
    source = re.sub("|".join(map(re.escape, placeholders)), lambda m: placeholders[m[0]], source)
    if draft:
        return localize_tex(source, lang)
    validate_citations(source, results["search"]["citations"], require_citation=True)
    return manuscript_tex(source, lang)
