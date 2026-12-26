"""Write a single chapter using only the evidence and figures it needs."""

from research_core.manuscript import validate_fragment

from .base_agent import BaseAgent, context_sources


class WritingAgent(BaseAgent):
    def run(self, ctx):
        deps = ctx.inputs.get("dependencies", {}).get(
            ctx.section,
            ctx.results["outline"].get("dependencies", {}).get(ctx.section, ["search", "plot"]),
        )
        data = {"section": ctx.section, "scope": ctx.scope, "title": ctx.results["outline"]["title"]}
        if "search" in deps:
            data["citations"] = context_sources(ctx.results["search"]["citations"])
        if "plot" in deps:
            data["figures"] = [
                {k: f[k] for k in ("caption", "chart") if k in f} for f in ctx.results["plot"]["figures"]
            ]
        text = self.ask(ctx, "write", data)["text"]
        validate_fragment(text)
        return {"text": text}
