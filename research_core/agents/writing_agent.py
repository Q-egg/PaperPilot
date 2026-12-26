"""Write a single chapter using only the evidence and figures it needs."""

from research_core.manuscript import validate_fragment
from research_core.skills.skill_selector import section_dependencies

from .base_agent import BaseAgent, context_sources


class WritingAgent(BaseAgent):
    def run(self, ctx):
        deps = section_dependencies(ctx.inputs, ctx.results["outline"], ctx.section)
        data = {"section": ctx.section, "scope": ctx.scope, "title": ctx.results["outline"]["title"]}
        if "search" in deps:
            data["citations"] = context_sources(ctx.results["search"]["citations"])
        if "plot" in deps:
            data["figures"] = [
                {k: f[k] for k in ("caption", "chart", "summaries") if k in f}
                for f in ctx.results["plot"]["figures"]
            ]
        text = self.ask(ctx, "write", data)["text"]
        validate_fragment(text)
        return {"text": text}
