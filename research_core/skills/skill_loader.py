"""Read a bounded, declarative SKILL.md from a trusted skill directory."""

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from research_core.common.hash_utils import digest

MAX_BYTES = 64 * 1024
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")


@dataclass(frozen=True)
class Skill:
    name: str
    version: str
    description: str
    agents: tuple[str, ...]
    required_tools: tuple[str, ...]
    instructions: str

    @property
    def fingerprint(self):
        return digest([self.name, self.version, self.agents, self.required_tools, self.instructions])


def _names(value, field):
    if not isinstance(value, list) or not all(isinstance(v, str) and _NAME.fullmatch(v) for v in value):
        raise ValueError(f"Invalid skill {field}")
    if len(set(value)) != len(value):
        raise ValueError(f"Duplicate skill {field}")
    return tuple(value)


def load_skill(path: Path) -> Skill:
    if path.is_symlink() or path.parent.is_symlink() or path.stat().st_size > MAX_BYTES:
        raise ValueError(f"Invalid skill file: {path.parent.name}")
    text = path.read_text(encoding="utf-8")
    header, separator, body = text.removeprefix("---\n").partition("\n---\n")
    if not text.startswith("---\n") or not separator or not body.strip():
        raise ValueError(f"Missing skill metadata or instructions: {path.parent.name}")
    try:
        meta = yaml.safe_load(header)
    except yaml.YAMLError as exc:
        raise ValueError(f"Malformed skill metadata: {path.parent.name}") from exc
    fields = {"name", "description", "version", "agents", "required_tools"}
    if not isinstance(meta, dict) or set(meta) - fields:
        raise ValueError("Invalid skill metadata fields")
    for key in ("name", "description", "version"):
        if not isinstance(meta.get(key), str) or not meta[key].strip():
            raise ValueError(f"Missing skill field: {key}")
    if not _NAME.fullmatch(meta["name"]) or meta["name"] != path.parent.name:
        raise ValueError("Skill name must match its directory")
    agents = _names(meta.get("agents"), "agents")
    if not agents:
        raise ValueError("A skill must target at least one agent")
    return Skill(
        meta["name"],
        meta["version"],
        meta["description"],
        agents,
        _names(meta.get("required_tools", []), "required_tools"),
        body.strip(),
    )
