"""Per-manuscript language policy for prompts, copied templates and the TeX engine."""
import re
import shutil
from pathlib import Path

from research_core.config.constants import TEMPLATES

PAPER_LANGUAGES = {"zh": "中文", "en": "英文"}
ENGINES = {"zh": "xelatex", "en": "pdflatex"}
ZH_INPUT = r"\input{paper_zh.tex}"
ZH_STYLE = TEMPLATES / "paper_zh.tex"
HEADINGS = {
    "Introduction": "引言", "Related Work": "相关工作", "Methodology": "研究方法",
    "Experiments": "实验", "Conclusion": "结论", "Appendix": "附录",
    "Discussion": "讨论", "Limitations": "局限性", "References": "参考文献",
}


def language_instruction(language):
    """Keep machine-readable keys and literature records independent of the output language."""
    if language not in PAPER_LANGUAGES:
        raise ValueError(f"Unsupported paper language: {language}")
    target = "Simplified Chinese (简体中文)" if language == "zh" else "English"
    return (
        f"\n\nRequired output language: {target}. Write all natural-language content in {target} "
        "regardless of input language, examples or template language. Translate the prose of "
        "headings, paragraphs, tables, captions and labels. Retain proper names and abbreviations. "
        "Preserve original references, citation keys, numbers, math, file paths and LaTeX commands. "
        "Keep JSON keys, required enum values and protocol literals unchanged."
    )


def localize_tex(tex, language):
    """Restore the Chinese preamble on every generated revision, even if the model drops it."""
    if language == "en":
        return tex
    if language != "zh":
        raise ValueError(f"Unsupported paper language: {language}")
    header, begin, body = tex.partition(r"\begin{document}")
    if not begin:
        raise ValueError("Missing LaTeX document body.")
    header = re.sub(r"(?m)^[ \t]*\\input\{paper_zh(?:\.tex)?\}[ \t]*\n?", "", header)
    for original, translated in HEADINGS.items():
        body = body.replace(r"\section{" + original + "}", r"\section{" + translated + "}")
    return header.rstrip() + "\n" + ZH_INPUT + "\n\n" + begin + body


def prepare_template(directory, language):
    """Prepare the style and guidelines included in the source archive."""
    directory = Path(directory)
    if language == "en":
        return
    if language != "zh":
        raise ValueError(f"Unsupported paper language: {language}")
    shutil.copyfile(ZH_STYLE, directory / ZH_STYLE.name)
    guidelines = directory / "guidelines.md"
    text = guidelines.read_text(encoding="utf-8").replace(
        "All manuscripts must be in English.", "This local reading draft must be in Simplified Chinese."
    ).replace("Ambitious AI Researcher", "匿名作者")
    guidelines.write_text(text, encoding="utf-8")


def manuscript_tex(tex, language):
    """Do not accept a completely wrong-language draft just because its headings match."""
    tex = localize_tex(tex, language)
    body = tex.partition(r"\begin{document}")[2].split(r"\bibliography{")[0]
    body = re.sub(r"(?<!\\)%[^\n]*", "", body)
    body = re.sub(r"\\(?:\w*section|label|ref|cite\w*|includegraphics)\*?(?:\[[^]]*\])?\{[^{}]*\}", "", body)
    has_han = bool(re.search(r"[\u3400-\u9fff]", body))
    if not body.strip() or has_han != (language == "zh"):
        raise ValueError(f"Paper language mismatch: expected {PAPER_LANGUAGES[language]}正文")
    return tex
