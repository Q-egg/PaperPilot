"""Assemble trusted CVPR/ICLR templates and validate a fresh compilation in an isolated directory."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import zipfile

from utils.llm_backend_utils import validate_citations
from utils.paper_language import ENGINES, manuscript_tex, prepare_template

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
FIELDS = {
    "abstract": "Abstract here.", "introduction": "Introduction here.",
    "related": "Related work here.", "method": "Methodology here.",
    "experiments": "Experimental setup, results, and analysis here.",
    "conclusion": "Conclusion here.",
}


def template(name):
    if name not in ("cvpr2025", "iclr2025"):
        raise ValueError("请选择 cvpr2025 或 iclr2025 模板。")
    return TEMPLATES / name


def plain(text):
    symbols = {"\\": r"\textbackslash{}", "^": r"\textasciicircum{}", "~": r"\textasciitilde{}"}
    return "".join(symbols.get(c, "\\" + c if c in "#$%&_{}" else c) for c in " ".join(str(text).split()))


def bibliography(citations):
    entries = []
    for key, paper in sorted(citations.items()):
        if not re.fullmatch("[a-zA-Z0-9_.:+-]{1,160}", key):
            raise ValueError("引用键包含不支持的字符")
        fields = {"title": paper["title"], "author": " and ".join(paper.get("authors") or []),
                  "year": paper.get("year"), "howpublished": paper.get("venue"), "doi": paper.get("doi")}
        body = ",\n".join("  %s={%s}" % (k, plain(v)) for k, v in fields.items() if v)
        entries.append("@misc{%s,\n%s\n}" % (key, body))
    return "\n\n".join(entries) + "\n"


# The writing and revision agents supply fragments, never a preamble, file inputs or executable commands.
_ALLOWED = frozenset("""
cite citep citet citealt citealp citeauthor citeyear citeyearpar ref eqref cref Cref autoref label
emph textbf textit texttt textsc textrm textsf textnormal textsuperscript underline small scriptsize
footnotesize footnote paragraph subparagraph subsection subsubsection noindent par newline ldots
begin end item centering multicolumn multirow hline cline top rule toprule midrule cmidrule bottomrule
caption tabcolsep arraystretch linewidth columnwidth textwidth
frac dfrac tfrac overline underbrace overset underset sqrt text mathbf mathcal mathrm mathbb mathit
mathsf mathnormal boldsymbol operatorname left right cdot times div pm mp sum prod int lim min max
exp log ln sin cos tan det arg sup inf approx sim simeq equiv neq le leq ge geq gt lt in notin ni
subset subseteq supset cap cup setminus emptyset forall exists partial nabla to mapsto rightarrow
leftarrow Rightarrow Leftrightarrow quad qquad space dots cdots vdots ddots ldots ell infty
alpha beta gamma delta epsilon varepsilon zeta eta theta iota kappa lambda mu nu xi pi rho sigma tau
upsilon phi varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Phi Psi Omega
langle rangle lvert rvert lVert rVert vert Vert hat bar tilde vec dot ddot mathop mathbin
big Big Bigg bigg bigl bigr Bigl Bigr limits nonumber notag ensuremath LaTeX TeX ie eg etal
""".split())
_ENVIRONMENTS = frozenset("""
itemize enumerate description quote center equation equation* align align* aligned gather gather*
tabular table table* array cases matrix pmatrix bmatrix small
""".split())


def validate_fragment(text):
    if not isinstance(text, str) or not text.strip() or "^^" in text or "\0" in text:
        raise ValueError("请检查段落内容。")
    for command in re.findall(r"\\([a-zA-Z@]+)", text):
        if command not in _ALLOWED:
            raise ValueError(f"稿件含未授权的 LaTeX 指令 {command}")
    for env in re.findall(r"\\(?:begin|end)\s*\{([^{}]*)\}", text):
        if env not in _ENVIRONMENTS:
            raise ValueError("请检查 LaTeX 环境。")


def compose(results, inputs, *, draft=False):
    # A raw percentage from a model can otherwise comment out the rest of a
    # paragraph in TeX. Keep hand-written TeX and already escaped numbers intact.
    sections = {key: re.sub(r"(?<=\d)%", r"\\%", item["text"])
                for key, item in results["write"].items()}
    lang = inputs["language"]
    source = (template(inputs["template"]) / "template.tex").read_text()
    title = results["outline"].get("title") or inputs["goal"].splitlines()[0].lstrip("# ")[:120]
    source = source.replace(r"\title{My Title}", r"\title{" + plain(title) + "}")
    author = "匿名作者" if lang == "zh" else "Anonymous"
    source = re.sub(r"\\author\{Ambitious AI Researcher.*?\n\}", lambda _: r"\author{" + author + "}",
                    source, count=1, flags=re.S)
    if not draft:
        for text in sections.values():
            validate_fragment(text)
    blocks = []
    for i, figure in enumerate(results["plot"]["figures"]):
        suffix = Path(figure["path"]).suffix.lower()
        if suffix not in {".png", ".jpeg", ".jpg", ".pdf"}:
            raise ValueError("不支持此图片类型。")
        blocks.append("\n".join([r"\begin{figure}[ht]", r"\centering",
            rf"\includegraphics[width=\linewidth]{{figures/fig{i}{suffix}}}",
            r"\caption{" + plain(figure.get("caption") or figure.get("title") or "") + "}",
            rf"\label{{fig:auto{i}}}", r"\end{figure}"]))
    if draft:
        gaps = [g for n in ("search", "plot") for g in results[n].get("_gaps", [])]
        if gaps:
            sections["abstract"] = r"\textbf{" + plain(" / ".join(gaps)) + "}\n\n" + sections.get("abstract", "")
    sections["experiments"] = sections.get("experiments", "") + "\n\n" + "\n\n".join(blocks)
    extra = "\n".join(r"\section{" + plain(k) + "}\n" + v for k, v in sections.items() if k not in FIELDS)
    sections["conclusion"] = sections.get("conclusion", "") + "\n" + extra
    # A single pass prevents a section containing another template's placeholder from being changed.
    placeholders = {v: sections.get(k, "") for k, v in FIELDS.items()}
    source = re.sub("|".join(map(re.escape, placeholders)), lambda m: placeholders[m[0]], source)
    if draft:
        from utils.paper_language import localize_tex
        return localize_tex(source, lang)
    validate_citations(source, results["search"]["citations"], require_citation=True)
    return manuscript_tex(source, lang)


def _run(args, folder, log, ctx):
    environment = {k: os.environ[k] for k in ("PATH", "LANG", "HOME", "TMPDIR", "FONTCONFIG_FILE")
                   if k in os.environ}
    environment.update(openin_any="p", openout_any="p", shell_escape="f")
    with subprocess.Popen(args, cwd=folder, env=environment, stdin=subprocess.DEVNULL,
                          stdout=log, stderr=subprocess.STDOUT) as process:
        try:
            while process.poll() is None:
                if ctx.cancelled() or time.monotonic() >= ctx.deadline:
                    raise TimeoutError()
                try:
                    process.wait(timeout=.15)
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                raise ValueError("编译器返回非零状态。")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def compile_paper(ctx):
    from .reliability import degrade
    language = ctx.inputs["language"]
    folder = ctx.workdir / "sources"
    shutil.copytree(template(ctx.inputs["template"]), folder)
    prepare_template(folder, language)
    (folder / "template.tex").unlink()
    (folder / "figures").mkdir()
    for i, figure in enumerate(ctx.results["plot"]["figures"]):
        path = Path(figure["path"])
        shutil.copyfile(path, folder / "figures" / f"fig{i}{path.suffix.lower()}")
    main = folder / "main.tex"
    bib = folder / "references.bib"
    main.write_text(compose(ctx.results, ctx.inputs, draft=True), encoding="utf-8")
    bib.write_text(bibliography(ctx.results["search"]["citations"]), encoding="utf-8")
    files = [p for p in folder.rglob("*") if p.is_file()]
    log = ctx.workdir / "compile.log"
    pdf = folder / "main.pdf"
    output = {"tex": str(main), "bib": str(bib), "log": str(log)}
    try:
        main.write_text(compose(ctx.results, ctx.inputs), encoding="utf-8")
        engine = [ENGINES[language], "-no-shell-escape", "-halt-on-error", "-interaction=nonstopmode", "main.tex"]
        with log.open("wb") as stream:
            for cmd in (engine, ["bibtex", "main"], engine, engine):
                _run(cmd, folder, stream, ctx)
        final_log = (folder / "main.log").read_text(errors="replace")
        if (not pdf.read_bytes().startswith(b"%PDF-") or "undefined references" in final_log
                or "undefined citations" in final_log or "Missing character:" in final_log
                or not (folder / "main.bbl").stat().st_size):
            raise ValueError("请检查引用、字体和编译日志。")
        output["pdf"] = str(pdf)
    except (ValueError, OSError, TimeoutError) as exc:
        degrade("compile_failed", dependency="latex", action="draft")
        output["_gaps"] = ["PDF 编译失败，已保存稿件、图片和日志。"]
        with log.open("a", encoding="utf-8") as stream:
            stream.write(f"\n{type(exc).__name__} {exc}\n")
    archive = ctx.workdir / "sources.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted(files):
            z.write(path, path.relative_to(folder))
    output.update(archive=str(archive), _files=[str(p) for p in [*files, log, archive] if p.stat().st_size])
    if "pdf" in output:
        output["_files"].append(str(pdf))
    return output
