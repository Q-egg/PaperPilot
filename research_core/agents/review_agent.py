"""Combine model review and deterministic citation, measurement and figure checks."""

import asyncio

from research_core.common.hash_utils import digest
from research_core.manuscript import compose
from research_core.mcp.mcp_client import MCPClient
from research_core.mcp.permissions import LOOKUP

from .base_agent import BaseAgent, context_sources, library_for, section_texts
from .fact_check_agent import FactCheckAgent


class ReviewAgent(BaseAgent):
    async def run(self, ctx):
        draft = ctx.workdir / "draft.tex"
        draft.write_text(compose(ctx.results, ctx.inputs, draft=True))
        sections = section_texts(ctx)
        search, plot = ctx.results["search"], ctx.results["plot"]
        citations, figures = search["citations"], plot["figures"]
        approvals = ctx.inputs.get("evidence_approvals", [])
        library = library_for(ctx)
        audit = library.audit(sections, citations, approvals=approvals)
        bad = [item for item in audit if not item["supported"]]
        output = {"audit": audit, "draft": str(draft), "_files": [str(draft)]}
        checked_keys = []
        if (search.get("catalog_id") or search.get("catalog")) and audit:
            db = MCPClient.for_node(ctx, library=library)
            async with db.session() as request:
                for key in sorted({item["cite_key"] for item in audit if item["cite_key"] in citations}):
                    row = await request(LOOKUP, cite_key=key)
                    if not row["paper"] or row["paper"]["version"] != citations[key].get("version"):
                        return {**output, "action": "pause", "reason": "引用目录有变更，请核对版本。"}
                    checked_keys.append(key)
        machine = await asyncio.to_thread(
            self.ask,
            ctx,
            "review",
            {
                "sections": sections,
                "evidence": context_sources(citations),
                "catalog_version_checked": checked_keys,
                "captions": [f.get("caption") for f in figures],
                "charts": [
                    {"chart": f["chart"], "summaries": f.get("summaries", [])}
                    for f in figures if f.get("chart")
                ],
            },
        )
        if not isinstance(machine.get("issues"), list):
            raise ValueError("审稿未返回结构化问题。")
        version = ctx.inputs.get("library_version")
        if version is not None and digest(library.documents()) != version:
            return {**output, "audit": [], "pending_recheck": True, "action": "pause",
                    "reason": "审稿期间论文库发生变化，请续跑后重新核验。"}
        checker = FactCheckAgent(library, approvals=approvals)
        issues = checker.review(
            sections, ctx.inputs["experimental_log"], citations=citations, figures=figures,
            review=machine, audit=audit,
        )
        output["issues"] = issues
        if search.get("_gaps") or plot.get("_gaps"):
            # The engine records a draft, never a publication, when any prerequisite is degraded.
            return {**output, "action": "accept", "reason": "缺失的证据或图片待补。"}
        affected = sorted({item["section"] for item in bad})
        if bad and not search.get("supplemented"):
            return {
                **output,
                "action": "supplement",
                "sections": affected,
                "reason": "检索原文并重新核验。",
            }
        if not audit:
            return {**output, "action": "pause", "reason": "尚无可核查的正文引用，请补充引用。"}
        if any(item["section"] == "@figures" for item in issues):
            return {
                **output,
                "action": "pause",
                "reason": "图表与实验记录不符，请核对审稿问题并补正图表。",
            }
        if any(item["type"] == "citation" and not item.get("replacement") for item in issues):
            return {
                **output,
                "action": "pause",
                "sections": affected,
                "reason": "需补充原文或人工核对论点与片段。",
            }
        if bad or issues:
            targets = sorted(set(affected) | {issue.get("section", "") for issue in issues})
            if any(sec not in sections or sec in ctx.inputs.get("manual", {}) for sec in targets) or any(
                not item.get("paragraph") for item in issues
            ):
                return {**output, "action": "pause", "reason": "问题涉及手工内容或无法定位，请人工处理。"}
            return {**output, "action": "revise", "sections": targets, "reason": "仅修订有问题的段落。"}
        return {**output, "action": "accept"}
