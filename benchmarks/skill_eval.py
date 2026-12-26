"""Compare guidance overhead on identical offline tasks. No paid inference or quality claims."""

import argparse
import asyncio
import json
from collections import Counter
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from research_core.agents.agent_registry import AgentRegistry
from research_core.common.file_utils import atomic_json
from research_core.common.hash_utils import digest
from research_core.config.settings import Settings
from research_core.services import Project
from research_core.skills import Conditions, SkillManager, SkillRegistry

from .offline import DATA, MODEL, Offline, prepare


async def measure(root, registry):
    """One cold automatic-plot run. Count model inputs and tool attempts, never log prompt bodies."""
    project = Project(
        root / "state",
        settings=Settings(model=MODEL, cache_ttl=0),
        agents=AgentRegistry(skills=SkillManager(registry)),
    )
    prepare(root / "materials", "automatic")
    inputs = project.from_folder(root / "materials", language="en", online_search=True, cutoff="2025-10")
    with Offline("automatic", latency=0).providers() as provider:
        state = await project.run("skill-eval", inputs)
    if state["status"] != "completed":
        raise RuntimeError(state["reason"])
    tools = Counter(
        row["operation"]
        for row in project.trace("skill-eval")["events"]
        if row["kind"] == "tool" and row["event"] == "attempt"
    )
    calls = {node: record["skills"] for node, record in state["nodes"].items() if record.get("skills")}
    return {
        "model_calls": dict(Counter(op for op, _, _ in provider.counts)),
        "tool_attempts": dict(tools),
        "simulated_input_tokens": sum(used for _, used, _ in provider.counts),
        "skill_bytes": sum(call["units"] for items in calls.values() for call in items),
        "skills": calls,
    }


async def evaluate():
    installed = SkillRegistry.discover()
    # Deliberately switch off scene filters for this offline comparison only.
    role_only = SkillRegistry(replace(s, conditions=Conditions()) for s in installed.skills)
    runs = {}
    for name, registry in (("empty", SkillRegistry()), ("agent_only", role_only), ("dynamic", installed)):
        with TemporaryDirectory() as folder:
            runs[name] = await measure(Path(folder), registry)
    for key in ("model_calls", "tool_attempts"):
        if not runs["empty"][key] == runs["agent_only"][key] == runs["dynamic"][key]:
            raise AssertionError(f"Skill selection changed {key}")
    return {
        "fixture": DATA["version"],
        "fixture_digest": digest(DATA),
        "model": MODEL,
        "skill_count": len(installed.skills),
        "runs": runs,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = asyncio.run(evaluate())
    atomic_json(args.output, report)
    print(
        json.dumps(
            {key: {k: v for k, v in run.items() if k != "skills"} for key, run in report["runs"].items()},
            ensure_ascii=False,
        )
    )
