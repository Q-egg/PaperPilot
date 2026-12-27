"""Shared, injectable model boundary for agents that consume a workflow context."""

from collections.abc import Callable

from research_core.llm.llm_client import call_llm_with_text_prompt
from research_core.manuscript.language import language_instruction
from research_core.memory import ContextOverflow, MemoryStore
from research_core.prompts.system_prompt import INPUT_POLICY, INSTRUCTIONS, PROMPT_LIMITS
from research_core.rag.evidence_library import EvidenceLibrary
from research_core.runtime.reliability import GatewayError


class BaseAgent:
    def __init__(self, ask: Callable):
        self.ask = ask


def section_texts(ctx):
    return {key: data["text"] for key, data in ctx.results["write"].items()}


def _shared(context, operation):
    shared = {
        "goal": context.inputs["goal"],
        "experimental_log": context.inputs["experimental_log"],
        "constraints": context.inputs.get("constraints", []),
    }
    if operation in {"review", "revise"}:
        shared["approvals"] = context.inputs.get("evidence_approvals", [])
    return shared


def ask_model(ctx, operation, private, *, skills):
    memory = memory_for(ctx)
    kind = private.get("plan", {}).get("plot_type") if operation == "plot" else None
    selection = skills.for_call(ctx, operation, plot_type=kind)
    budget = ctx.inputs.get("prompt_limits", {}).get(operation, PROMPT_LIMITS[operation])

    # Keep the protected portion of author input and actual evidence ahead of optional guidance.
    def assemble(reserved):
        if reserved >= budget:
            raise ContextOverflow(reserved + 1, budget)
        return memory.context(
            operation,
            shared=_shared(ctx, operation),
            private=private,
            history=ctx.inputs.get("history", ()),
            budget=budget - reserved,
        )

    message = assemble(0)
    minimum = message["protected_units"]
    try:
        extra, usage = selection.render(count=memory.count, budget=budget - minimum)
    except ContextOverflow as exc:
        raise ContextOverflow(minimum + exc.required, budget) from exc
    if usage["units"] + message["tokens"] > budget:
        message = assemble(usage["units"])
    if selection.skills and hasattr(ctx, "skill_usage"):
        ctx.skill_usage.append({"operation": kind or operation, **usage})
    system = (
        INSTRUCTIONS[operation]
        + extra
        + "\n"
        + INPUT_POLICY
        + language_instruction(ctx.inputs["language"])
    )
    reply = call_llm_with_text_prompt(
        message["text"],
        model_name=ctx.inputs["model"],
        generation_configs={"system_instruction": system, "temperature": 0.1},
    )["parsed_response"]
    if not isinstance(reply, dict):
        raise ValueError("模型未返回有效的 JSON 对象。")
    return reply


def library_for(ctx):
    if getattr(ctx, "stores", None):
        return ctx.stores.library
    return EvidenceLibrary(ctx.root, ctx.user, ctx.project)


def memory_for(ctx):
    if getattr(ctx, "stores", None):
        return ctx.stores.memory
    return MemoryStore(ctx.root, ctx.user, ctx.project)


def context_sources(citations):
    return {
        key: {
            "title": item["title"],
            "evidence": [
                {k: hit[k] for k in ("evidence_id", "page", "text")}
                for hit in item.get("evidence", [])[:2]
                if item.get("verification") != "metadata_only"
            ],
            "metadata_only": item.get("verification") == "metadata_only" or not item.get("evidence"),
        }
        for key, item in citations.items()
    }


def recoverable(exc):
    if isinstance(exc, GatewayError) and exc.code in {
        "deadline",
        "budget",
        "authentication",
        "cancelled",
        "forbidden",
        "invalid_request",
    }:
        raise exc
    return exc.code if isinstance(exc, GatewayError) else "invalid_response"
