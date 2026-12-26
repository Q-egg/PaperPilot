"""Compose trusted instructions and scope their cache versions to model operations."""

from research_core.common.hash_utils import digest

from .skill_registry import SkillRegistry
from .skill_selector import MODEL_AGENTS, select_skills


class SkillManager:
    def __init__(self, registry=None):
        registry = registry if registry is not None else SkillRegistry.discover()
        self._selected = {op: select_skills(registry.skills, op) for op in MODEL_AGENTS}

    def instructions(self, operation, *, assigned=None):
        selected = self._selected.get(operation, ())
        if assigned is not None:
            selected = tuple(skill for skill in selected if set(skill.required_tools).issubset(assigned))
        if not selected:
            return ""
        return "\n\n" + "\n\n".join(f"[Skill {s.name} {s.version}]\n{s.instructions}" for s in selected)

    def workflow_versions(self):
        return {
            op: digest([s.fingerprint for s in skills])
            for op, skills in self._selected.items()
            if skills and op not in {"intent", "rewrite"}
        }
