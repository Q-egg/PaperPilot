"""Assemble trusted CVPR/ICLR templates and validate a fresh compilation in an isolated directory."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from research_core.runtime.reliability import degrade

from .bibliography import bibliography
from .language import ENGINES, prepare_template
from .manuscript_builder import compose, template


def _run(args, folder, log, ctx):
    environment = {
        k: os.environ[k] for k in ("PATH", "LANG", "HOME", "TMPDIR", "FONTCONFIG_FILE") if k in os.environ
    }
    environment.update(openin_any="p", openout_any="p", shell_escape="f")
    with subprocess.Popen(
        args, cwd=folder, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT
    ) as process:
        try:
            while process.poll() is None:
                if ctx.cancelled() or time.monotonic() >= ctx.deadline:
                    raise TimeoutError()
                try:
                    process.wait(timeout=0.15)
                except subprocess.TimeoutExpired:
                    continue
            if process.returncode:
                raise ValueError("编译器返回非零状态。")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def compile_paper(ctx):
    language = ctx.inputs["language"]
    folder = ctx.workdir / "sources"
    # compose() reads the original template and writes the localized main.tex.
    shutil.copytree(template(ctx.inputs["template"]), folder, ignore=shutil.ignore_patterns("template.tex"))
    prepare_template(folder, language)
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
        engine = [
            ENGINES[language],
            "-no-shell-escape",
            "-halt-on-error",
            "-interaction=nonstopmode",
            "main.tex",
        ]
        with log.open("wb") as stream:
            for cmd in (engine, ["bibtex", "main"], engine, engine):
                _run(cmd, folder, stream, ctx)
        final_log = (folder / "main.log").read_text(errors="replace")
        if (
            not pdf.read_bytes().startswith(b"%PDF-")
            or "undefined references" in final_log
            or "undefined citations" in final_log
            or "Missing character:" in final_log
            or not (folder / "main.bbl").stat().st_size
        ):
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
    output.update(
        archive=str(archive), _files=[str(p) for p in [*files, log, archive] if p.stat().st_size]
    )
    if "pdf" in output:
        output["_files"].append(str(pdf))
    return output
