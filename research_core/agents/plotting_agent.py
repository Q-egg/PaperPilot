"""Reuse verified figures, render numeric charts and delegate scientific illustrations."""

import asyncio
import base64
import re
import shutil
from pathlib import Path

from research_core.common.hash_utils import checksum, digest
from research_core.mcp.mcp_client import MCPClient
from research_core.mcp.permissions import ANALYZE
from research_core.memory import ContextOverflow
from research_core.runtime.reliability import GatewayError, degrade

from .base_agent import BaseAgent, memory_for, recoverable


class PlottingAgent(BaseAgent):
    def __init__(self, ask, skills):
        super().__init__(ask)
        self.skills = skills

    async def run(self, ctx):
        async with MCPClient.for_node(ctx).session() as request:
            return await self._render(ctx, request)

    async def _render(self, ctx, request):
        plans = ctx.results["outline"].get("plotting_plan", [])
        if not plans:
            return {"figures": [], "_gaps": ["大纲未提供绘图计划，请补充图表或修订大纲。"]}
        previous = ctx.previous or {}
        saved = {f["plan_key"]: f for f in previous.get("figures", []) if "plan_key" in f}
        figures, gaps, seen = [], [], set()
        for i, plan in enumerate(plans):
            fid = plan.get("figure_id", "")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", fid) or fid in seen:
                raise ValueError("图表标识缺失或重复。")
            seen.add(fid)
            path = ctx.workdir / f"fig{i}.png"
            policy = self.skills.for_call(ctx, "plot", plot_type=plan.get("plot_type"))
            key = digest(
                [
                    plan,
                    ctx.inputs["goal"],
                    ctx.inputs["experimental_log"],
                    ctx.inputs["model"],
                    ctx.inputs["image_model"],
                    ctx.inputs["language"],
                    *([policy.version] if policy.skills else []),
                ]
            )
            try:
                old = saved.get(key)
                if (
                    old
                    and Path(old["path"]).is_file()
                    and checksum(Path(old["path"])) == old.get("sha256")
                ):
                    shutil.copyfile(old["path"], path)
                    figure = old
                elif plan.get("plot_type") == "plot":
                    from research_core.figures.chart_renderer import Chart, render_chart

                    response = await asyncio.to_thread(self.ask, ctx, "plot", {"plan": plan})
                    chart = Chart.model_validate(response["chart"]).model_dump()
                    summaries = [
                        await request(ANALYZE, values=s["values"]) for s in chart["series"]
                    ]
                    encoded = await asyncio.to_thread(
                        render_chart,
                        chart,
                        ctx.inputs["experimental_log"],
                        plan.get("aspect_ratio", "16:9"),
                    )
                    path.write_bytes(base64.b64decode(encoded, validate=True))
                    figure = {"caption": response["caption"], "chart": chart, "summaries": summaries}
                elif plan.get("plot_type") == "diagram":
                    from research_core.figures.diagram_generator import generate_diagram

                    result = await asyncio.to_thread(
                        generate_diagram,
                        plan,
                        ctx.inputs,
                        selection=policy,
                        usage=ctx.skill_usage,
                        count=memory_for(ctx).count if policy.skills else None,
                    )
                    path.write_bytes(base64.b64decode(result["base64_img"], validate=True))
                    figure = {"caption": result["caption"], "description": result["description"]}
                else:
                    raise ValueError("不支持的绘图类型。")
                figures.append(
                    {
                        **figure,
                        "plan_key": key,
                        "figure_id": fid,
                        "name": path.name,
                        "path": str(path),
                        "sha256": checksum(path),
                    }
                )
            except ContextOverflow:
                # Let the workflow pause for a budget edit rather than publishing a placeholder.
                raise
            except (GatewayError, RuntimeError, ValueError, KeyError, OSError) as exc:
                code = recoverable(exc)
                degrade(code, dependency="image", action="placeholder")
                message = "调用结果待人工核对" if code == "uncertain_write" else "待补图表"
                gaps.append(f"{message} · {fid}")
        return {"figures": figures, "_gaps": gaps, "_files": [f["path"] for f in figures]}
