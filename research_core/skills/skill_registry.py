"""Take an ordered snapshot once per project instance. Never execute skill files."""

from pathlib import Path

from .skill_loader import Skill, load_skill
from .skill_selector import MODEL_AGENTS

BUILTIN = Path(__file__).with_name("builtin")


class SkillRegistry:
    def __init__(self, skills=()):
        entries: dict[str, Skill] = {}
        for skill in skills:
            if skill.name in entries:
                raise ValueError(f"Duplicate skill: {skill.name}")
            if set(skill.agents) - set(MODEL_AGENTS.values()):
                raise ValueError(f"Unknown model agent for skill: {skill.name}")
            entries[skill.name] = skill
        self.skills = tuple(entries[name] for name in sorted(entries))

    @classmethod
    def discover(cls, directory=BUILTIN):
        root = Path(directory)
        if not root.is_dir() or root.is_symlink():
            raise ValueError("Expected a trusted local skill directory")
        return cls(load_skill(path) for path in sorted(root.glob("*/SKILL.md")))
