"""Per-manuscript language policy for prompts, copied templates and the TeX engine."""
import re
import shutil
from pathlib import Path

from research_core.config.constants import TEMPLATES

DEFAULT_PAPER_LANGUAGE = "zh"
PAPER_LANGUAGES = {"zh": "中文", "en": "英文"}
ENGINES = {"zh": "xelatex", "en": "pdflatex"}
ZH_INPUT = r"\input{paper_zh.tex}"
ZH_STYLE = TEMPLATES / "paper_zh.tex"
HEADINGS = {
    "Introduction": "引言", "Related Work": "相关工作", "Methodology": "研究方法",
    "Experiments": "实验", "Conclusion": "结论", "Appendix": "附录",
    "Discussion": "讨论", "Limitations": "局限性", "References": "参考文献",
}


def language_instruction(language, *, manuscript=False):
    """Keep machine-readable keys and literature records independent of the output language."""
    if language not in PAPER_LANGUAGES:
        raise ValueError(f"Unsupported paper language: {language}")
    target = "Simplified Chinese (简体中文)" if language == "zh" else "English"
    rule = (
        f"\n\nRequired output language: {target}. Write all natural-language content in {target} "
        "regardless of input language, examples or template language. Translate the prose of "
        "headings, paragraphs, tables, captions and labels. Retain proper names and abbreviations. "
        "Preserve original references, citation keys, numbers, math, file paths and LaTeX commands. "
        "Keep JSON keys, required enum values and protocol literals unchanged."
    )
    if manuscript:
        rule += (
            " Apply this to the entire manuscript including the title, abstract and appendices. "
            "Keep section labels stable. Do not invent author details."
        )
        if language == "zh":
            rule += (
                r" This is a Chinese reading draft, not an English submission. Keep \input{paper_zh.tex} "
                r"before \begin{document}. XeLaTeX and fonts are already configured. Do not add ctex, "
                "xeCJK, font or encoding settings. Introduction and Related Work correspond to 引言 and 相关工作."
            )
        else:
            rule += " Use pdflatex-compatible English, including translations of supplied captions."
    return rule


def check_language_setup(language):
    if language not in ENGINES:
        raise ValueError(f"Unsupported paper language: {language}")
    for binary in (ENGINES[language], "bibtex"):
        if not shutil.which(binary):
            raise RuntimeError(f"生成{PAPER_LANGUAGES[language]}论文需要 {binary}，请检查 TeX 安装和 PATH。")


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
    """Change only the work copy. The style file travels with the LaTeX source ZIP."""
    directory = Path(directory)
    if language == "en":
        return
    path = directory / "template.tex"
    tex = localize_tex(path.read_text(encoding="utf-8"), language)
    tex = tex.replace(r"\title{My Title}", r"\title{待填写的论文标题}")
    tex = re.sub(r"\\author\{Ambitious AI Researcher.*?\n\}", lambda _: r"\author{匿名作者}",
                 tex, count=1, flags=re.S)
    path.write_text(tex, encoding="utf-8")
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
