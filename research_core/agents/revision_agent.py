"""Apply bounded paragraph corrections and recheck against the original sources."""

from research_core.manuscript import validate_fragment

from .base_agent import BaseAgent, context_sources, library_for, section_texts
from .fact_check_agent import FactCheckAgent


class RevisionAgent(BaseAgent):
    def run(self, ctx):
        sections = section_texts(ctx)
        citations = ctx.results["search"]["citations"]
        problems = [i for i in ctx.results["review"]["issues"] if i["section"] == ctx.section]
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
            }
            fixed = self.ask(ctx, "revise", data)["text"]
            validate_fragment(fixed)
            return fixed

        result = checker.revise(
            sections,
            ctx.inputs["experimental_log"],
            citations=citations,
            figures=ctx.results["plot"]["figures"],
            issues=problems,
            round_no=ctx.results["write"][ctx.section].get("revisions", 0),
            rewrite=rewrite,
        )
        return {
            "text": result["sections"][ctx.section],
            "previous": sections[ctx.section],
            "rechecked": result["status"],
            "revisions": result["round"],
        }
