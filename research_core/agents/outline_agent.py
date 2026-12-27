"""Plan the six template sections, public search terms and figures."""

from research_core.manuscript import FIELDS
from research_core.manuscript.quality import grounded_title
from research_core.mcp.permissions import public_queries

from .base_agent import BaseAgent

DEPENDENCIES = {
    "introduction": ["search"],
    "related": ["search"],
    "experiments": ["plot"],
    "abstract": [],
    "method": [],
    "conclusion": [],
}


class OutlineAgent(BaseAgent):
    def run(self, ctx):
        data = self.ask(ctx, "outline", {"template": ctx.inputs["template"]})
        sections = data.get("sections", {})
        if not isinstance(sections, dict) or any(
            not isinstance(sections.get(k), str) or not sections[k].strip() for k in FIELDS
        ):
            raise ValueError("大纲必须涵盖模板中的六个章节。")
        if (
            not isinstance(data.get("queries"), list)
            or not isinstance(data.get("plotting_plan"), list)
            or not all(isinstance(fig, dict) for fig in data["plotting_plan"])
        ):
            raise ValueError("缺少检索词或绘图计划。")
        # Only accept model-owned fields, never internal workflow flags, paths or usage data.
        return {
            "title": grounded_title(str(data.get("title") or ""), ctx.inputs),
            "sections": {k: sections[k] for k in FIELDS},
            "dependencies": DEPENDENCIES,
            "queries": public_queries(data),
            "plotting_plan": data["plotting_plan"][:8],
        }
