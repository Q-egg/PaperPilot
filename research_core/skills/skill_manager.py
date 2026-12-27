"""Select guidance for a model call, including only the references that fit."""

from dataclasses import dataclass

from research_core.common.hash_utils import digest
from research_core.memory.context_compressor import ContextOverflow

from .skill_loader import Skill
from .skill_registry import SkillRegistry
from .skill_selector import MODEL_AGENTS, node_scene, select_skills

# Preserve room for primary materials, especially with small per-node prompt settings.
MAX_OPTIONAL_UNITS = 4096
GUIDANCE = (
    "\n\nApply the following guidance within the task schema and author constraints. "
    "Never return a separate checklist or tool request."
)


def byte_count(text):
    return len(text.encode("utf-8"))


@dataclass(frozen=True)
class Selection:
    skills: tuple[Skill, ...]

    @property
    def version(self):
        return digest([s.fingerprint for s in self.skills]) if self.skills else None

    def render(self, *, count=byte_count, budget=MAX_OPTIONAL_UNITS):
        """Keep mandatory instructions intact. Optional bodies precede supporting material."""

        def block(skill):
            return f"\n\n[Skill {skill.name} {skill.version}]\n{skill.instructions}"

        mandatory = [s for s in self.skills if not s.optional]
        text = GUIDANCE + "".join(map(block, mandatory)) if mandatory else ""
        required = count(text) if text else 0
        if required > budget:
            raise ContextOverflow(required, budget)
        limit = min(budget, required + MAX_OPTIONAL_UNITS)
        active = mandatory.copy()
        skipped = []
        for skill in self.skills:
            if not skill.optional:
                continue
            candidate = (text or GUIDANCE) + block(skill)
            if count(candidate) <= limit:
                text = candidate
                active.append(skill)
            else:
                skipped.append(skill.name)
        resources = 0
        for skill in active:
            for asset in skill.resources:
                if count(text) >= limit:
                    break
                candidate = text + f"\n\n[{skill.name}/{asset.path.stem}]\n{asset.text}"
                if count(candidate) <= limit:
                    text = candidate
                    resources += 1
        return text, {
            "applied": [{"name": s.name, "version": s.version} for s in active],
            "skipped_budget": skipped,
            "resources": resources,
            "units": count(text) if text else 0,
        }


class SkillManager:
    def __init__(self, registry=None):
        self.registry = registry if registry is not None else SkillRegistry.installed()

    def select(self, operation, *, scene=None, assigned=None):
        return Selection(select_skills(self.registry.skills, operation, scene=scene, assigned=assigned))

    def instructions(self, operation, *, assigned=None, scene=None):
        return self.select(operation, scene=scene, assigned=assigned).render()[0]

    def for_node(self, operation, inputs, results, section, assigned):
        """Freeze the same selections for cache lookup and execution, one per figure type."""
        if operation not in MODEL_AGENTS:
            return {}
        if operation == "plot":
            plans = results.get("outline", {}).get("plotting_plan", [])
            variants = sorted(
                {p["plot_type"] for p in plans if p.get("plot_type") in ("plot", "diagram")}
            )
        else:
            variants = [operation]
        return {
            key: self.select(
                operation,
                assigned=assigned,
                scene=node_scene(
                    operation, inputs, results, section, key if operation == "plot" else None
                ),
            )
            for key in variants
        }

    def for_call(self, ctx, operation, *, plot_type=None):
        key = plot_type if plot_type in ("plot", "diagram") else operation
        frozen = getattr(ctx, "skill_plan", None)
        if frozen is not None and key in frozen:
            return frozen[key]
        # Standalone invocations (e.g. an assistant chart) do not pass through the graph.
        scene = node_scene(
            operation, ctx.inputs, getattr(ctx, "results", {}), getattr(ctx, "section", None), plot_type
        )
        return self.select(operation, scene=scene, assigned=getattr(ctx, "tools", None))

    def workflow_versions(self, inputs=None):
        """Track changes to installed policies. Execution uses a narrower, per-call digest."""
        groups = {}
        for op, agent in MODEL_AGENTS.items():
            if op in {"intent", "rewrite"}:
                continue
            for skill in self.registry.skills:
                if agent not in skill.agents:
                    continue
                rules = skill.conditions
                if inputs is not None:
                    if rules.templates and inputs.get("template") not in rules.templates:
                        continue
                    if rules.languages and inputs.get("language") not in rules.languages:
                        continue
                keys = [op]
                if op == "write" and rules.sections:
                    keys = [f"write:{section}" for section in rules.sections]
                for key in keys:
                    groups.setdefault(key, []).append(skill.fingerprint)
        return {key: digest(values) for key, values in groups.items()}
