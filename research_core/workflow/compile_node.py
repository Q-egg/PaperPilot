"""Guard publication against concurrent library and memory changes."""

from research_core.agents.base_agent import library_for, memory_for
from research_core.common.hash_utils import digest
from research_core.manuscript import compile_paper


def compile_node(ctx):
    # Local evidence can be re-indexed concurrently, including during PDF compilation.
    def current():
        return digest(library_for(ctx).documents()) == ctx.inputs["library_version"]

    if "memory_version" in ctx.inputs:
        memory = memory_for(ctx)
        if digest(memory.list()) != ctx.inputs["memory_version"]:
            return {"_gaps": ["执行期间项目记忆已变化，请按最新版本续跑。"]}
    drift = {"_gaps": ["论文库在核验后发生变化，请续跑以重新检查原文。"]}
    if not current():
        return drift
    result = compile_paper(ctx)
    if not current():
        result.pop("pdf", None)
        result.setdefault("_gaps", []).extend(drift["_gaps"])
    return result
