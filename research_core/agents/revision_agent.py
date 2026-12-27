"""Apply bounded paragraph corrections and recheck against the original sources."""

from collections import Counter

from research_core.figures.chart_validator import _NUMBER, _number, _unit, scoped_measurements
from research_core.manuscript import validate_fragment
from research_core.manuscript.figure_refs import figure_context, resolve_figure_refs
from research_core.manuscript.quality import section_limits
from research_core.manuscript.text import CITE, GRAPHIC, LABEL, REF, active, normalize_quoted_citations
from research_core.rag.citation_verifier import _canonical

from .base_agent import BaseAgent, context_sources, library_for, section_texts
from .fact_check_agent import FactCheckAgent


def _anchors(text):
    visible = active(text)
    keys = Counter(k.strip() for group in CITE.findall(visible) for k in group.split(","))
    tags = [Counter(pattern.findall(visible)) for pattern in (LABEL, REF, GRAPHIC)]
    body = CITE.sub("", REF.sub("", LABEL.sub("", visible)))
    numbers = Counter((_number(m[0]), _unit(body[m.end():])) for m in _NUMBER.finditer(body))
    return [keys, *tags], numbers


def _duplicates(audit, section):
    """Only an identical quote already supported in Related Work may be relocated."""
    def quote(row):
        return _canonical(row.get("quoted_text") or row["claim"])

    approved = {(row["cite_key"], quote(row)) for row in audit
                if row["section"] == "related" and row["supported"]
                and row["reason"] in {"text_match", "attributed_quote"}}
    return [(row["cite_key"], quote(row)) for row in audit
            if row["section"] == section and row["reason"] in
            {"text_match", "attributed_quote", "context_review_required"}
            and (row["cite_key"], quote(row)) in approved]


def _preserves_section(original, candidate, experiments, qualitative, duplicates):
    """Moving a repeated measurement is allowed only if experiments already contain it."""
    before, numbers = _anchors(original)
    after, remaining = _anchors(candidate)
    for key, quote in duplicates:
        if quote not in _canonical(candidate):
            before[0][key] -= 1
    if qualitative:
        reported = set(scoped_measurements(active(experiments)))
        numbers -= Counter(k for k in scoped_measurements(active(original)) if k in reported)
    return (bool(active(candidate).strip()) and numbers <= remaining
            and all(old <= new for old, new in zip(before, after)))


class RevisionAgent(BaseAgent):
    def run(self, ctx):
        sections = section_texts(ctx)
        figures = ctx.results["plot"]["figures"]
        citations = ctx.results["search"]["citations"]
        problems = [i for i in ctx.results["review"]["issues"] if i["section"] == ctx.section]
        whole = any(i.get("scope") == "section" for i in problems)
        duplicates = (_duplicates(ctx.results["review"].get("audit", []), ctx.section)
                      if any(i["type"] == "citation_scope" and i.get("scope") == "section"
                             for i in problems) else [])
        checker = FactCheckAgent(
            library_for(ctx),
            max_revisions=ctx.inputs["revision_limit"],
            approvals=ctx.inputs.get("evidence_approvals", []),
        )

        def rewrite(section, paragraph, text, issues):
            data = {
                "section": section,
                "paragraph": paragraph,
                "original": text,
                "issues": issues,
                "citations": context_sources(citations),
                "figures": figure_context(figures),
                "edit_scope": "section" if whole else "paragraph",
                "duplicates_already_cited_in_related": duplicates,
                "section_limits": section_limits(ctx.inputs, section),
                "verified_derivations": ctx.results["review"].get("derivations", []),
            }
            fixed = self.ask(ctx, "revise", data)["text"]
            validate_fragment(fixed)
            return resolve_figure_refs(normalize_quoted_citations(fixed), figures)

        result = checker.revise(
            sections,
            ctx.inputs["experimental_log"],
            citations=citations,
            figures=ctx.results["plot"]["figures"],
            issues=problems,
            round_no=ctx.results["write"][ctx.section].get("revisions", 0),
            rewrite=None if whole else rewrite,
        )
        text = result["sections"][ctx.section]
        if whole:
            candidate = rewrite(ctx.section, 1, text, problems)
            qualitative = any(i["type"] == "measurement_scope" for i in problems)
            if _preserves_section(text, candidate, sections.get("experiments", ""), qualitative, duplicates):
                text = candidate
                result["status"] = "pending_review"
            else:
                result["status"] = "invalid_revision"
        return {
            "text": text,
            "previous": sections[ctx.section],
            "rechecked": result["status"],
            "revisions": result["round"],
        }
