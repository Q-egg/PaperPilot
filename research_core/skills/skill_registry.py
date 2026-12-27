"""Take an ordered snapshot once per project instance. Never execute skill files."""

from functools import lru_cache
from pathlib import Path
from threading import Lock

from .skill_loader import Skill, load_skill
from .skill_selector import MODEL_AGENTS

BUILTIN = Path(__file__).with_name("builtin")
_lock = Lock()


def _manifest():
    """Version only the trusted installation. Never share per-project selections."""
    if BUILTIN.is_symlink() or not BUILTIN.is_dir():
        raise ValueError("Expected a trusted local skill directory")
    files = []
    for pattern in ("*/SKILL.md", "*/references/*.md", "*/examples/*.md"):
        for path in sorted(BUILTIN.glob(pattern)):
            if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
                raise ValueError("Expected regular files inside the skill installation")
            stat = path.stat()
            files.append((path, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    return tuple(files)


@lru_cache(maxsize=2)
def _installed_skills(manifest):
    registry = SkillRegistry.discover(BUILTIN)
    if _manifest() != manifest:
        raise ValueError("Skill installation changed while loading. Retry with a fresh snapshot.")
    return registry.skills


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
    def installed(cls):
        with _lock:
            return cls(_installed_skills(_manifest()))

    @classmethod
    def discover(cls, directory=BUILTIN):
        root = Path(directory)
        if not root.is_dir() or root.is_symlink():
            raise ValueError("Expected a trusted local skill directory")
        return cls(load_skill(path) for path in sorted(root.glob("*/SKILL.md")))
