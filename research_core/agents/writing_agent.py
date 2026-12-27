"""Write a single chapter using only the evidence and figures it needs."""

from research_core.manuscript import validate_fragment
from research_core.manuscript.figure_refs import figure_context, resolve_figure_refs
from research_core.manuscript.quality import author_limits, author_rules, section_limits
from research_core.manuscript.text import normalize_quoted_citations
from research_core.skills.skill_selector import section_dependencies

from .base_agent import BaseAgent, context_sources


class WritingAgent(BaseAgent):
    def run(self, ctx):
        deps = section_dependencies(ctx.inputs, ctx.results["outline"], ctx.section)
        data = {"section": ctx.section, "scope": ctx.scope, "title": ctx.results["outline"]["title"]}
        data["section_limits"] = section_limits(ctx.inputs, ctx.section)
        allow_citations = ctx.section == "related" or not author_limits(author_rules(ctx.inputs)).get("citations_only_in_related")
        if "search" in deps and allow_citations:
            data["citations"] = context_sources(ctx.results["search"]["citations"])
        figures = ctx.results["plot"]["figures"] if "plot" in deps else []
        if figures:
            data["figures"] = figure_context(figures)
        text = self.ask(ctx, "write", data)["text"]
        validate_fragment(text)
        return {"text": resolve_figure_refs(normalize_quoted_citations(text), figures)}
