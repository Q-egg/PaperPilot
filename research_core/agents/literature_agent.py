"""Coordinate independent local evidence and optional public metadata tools."""

import asyncio

from research_core.mcp.mcp_client import MCPClient
from research_core.mcp.permissions import LOCAL_SEARCH, PUBLIC_SEARCH, public_queries
from research_core.rag.citation_catalog import stage_catalog
from research_core.runtime.reliability import GatewayError, degrade

from .base_agent import library_for, recoverable


def _merge(target, fresh):
    for key, item in fresh.items():
        same = next(
            (
                k
                for k, old in target.items()
                if (
                    (old.get("doi") and old["doi"] == item.get("doi"))
                    or (old.get("paper_id") and old["paper_id"] == item.get("paper_id"))
                    or old.get("title", "").strip().casefold() == item["title"].strip().casefold()
                    and not (old.get("doi") and item.get("doi") and old["doi"] != item["doi"])
                )
            ),
            None,
        )
        key = same or key
        prior = target.get(key, {})
        # A deterministic external key may also be an author's chosen local citation key.
        if prior.get("evidence") and not item.get("evidence"):
            continue
        if prior.get("version") == item.get("version") and item.get("evidence"):
            unique = {e["evidence_id"]: e for e in item["evidence"] + prior.get("evidence", [])}
            item = {**item, "evidence": list(unique.values())}
        target[key] = {**item, "citation_key": key}


class LiteratureAgent:
    async def search(self, ctx):
        queries = public_queries(ctx.results["outline"])
        return await self._retrieve(ctx, queries, supplement=False)

    async def supplement(self, ctx):
        # Queries derived from private manuscript text always stay in the local project.
        library = library_for(ctx)
        queries = [
            library.rewrite(hit["claim"])[:500]
            for hit in ctx.results["review"]["audit"]
            if not hit["supported"] and hit["claim"]
        ][:4]
        return await self._retrieve(ctx, queries, supplement=True)

    async def _retrieve(self, ctx, queries, *, supplement):
        library = library_for(ctx)
        previous = ctx.results["search"] if supplement else {}
        citations = dict(previous.get("citations", {}))
        gaps, notices = [], list(previous.get("notices", []))
        queries = list(dict.fromkeys(filter(None, queries)))
        tools = MCPClient.for_node(ctx, library=library, timeout=120)
        async with tools.session() as request:
            for query in queries or [ctx.inputs["goal"][:500]]:
                try:
                    local = await request(LOCAL_SEARCH, query=query, limit=6, rounds=int(supplement))
                    found = local["citations"]
                except GatewayError as exc:
                    reason = recoverable(exc)
                    degrade(reason, dependency="search", action="draft")
                    notices.append("本地检索服务暂不可用，请检查论文库。")
                    found = {}

                _merge(citations, found)
                room = 6 - len(found)
                if room <= 0 or not tools.available(PUBLIC_SEARCH):
                    continue
                try:
                    online = await request(PUBLIC_SEARCH, query=query, limit=room)
                    candidates = online["citations"]
                    if not candidates:
                        degrade("no_online_match", dependency="search", action="local_library")
                        notices.append("线上未返回匹配文献，本轮使用本地原文。")
                    # Retain the existing per-query limit and prefer project evidence.
                    _merge(citations, dict(list(candidates.items())[:room]))
                except GatewayError as exc:
                    reason = recoverable(exc)
                    degrade(reason, dependency="search", action="local_library")
                    notices.append("在线检索不可用，本轮使用本地原文。")

        if not citations:
            gaps.append("缺少可引用文献，请导入论文 PDF 或恢复检索服务。")
            degrade("no_evidence", dependency="search", action="draft")
        catalog = await asyncio.to_thread(stage_catalog, ctx, library, citations)
        return {
            "citations": citations,
            "queries": queries,
            "supplemented": supplement,
            "notices": list(dict.fromkeys(notices)),
            "_gaps": gaps,
            **catalog,
        }
