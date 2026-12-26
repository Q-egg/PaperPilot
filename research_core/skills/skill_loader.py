"""Bounded, declarative skill files from a trusted installation directory."""

import re
from dataclasses import asdict, dataclass
from functools import cached_property, lru_cache
from hashlib import sha256
from pathlib import Path

import yaml

from research_core.common.hash_utils import digest

MAX_BYTES = 64 * 1024
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_RESOURCE = re.compile(r"(?:references|examples)/[a-zA-Z0-9_-]{1,64}\.md")


def _names(value, field):
    if not isinstance(value, list) or not all(isinstance(v, str) and _NAME.fullmatch(v) for v in value):
        raise ValueError(f"Invalid skill {field}")
    if len(set(value)) != len(value):
        raise ValueError(f"Duplicate skill {field}")
    return tuple(value)


@dataclass(frozen=True)
class Conditions:
    """All specified dimensions must match. Values within a dimension are alternatives."""

    sections: tuple[str, ...] = ()
    plot_types: tuple[str, ...] = ()
    languages: tuple[str, ...] = ()
    templates: tuple[str, ...] = ()
    intents: tuple[str, ...] = ()
    requires_evidence: bool | None = None
    requires_figures: bool | None = None
    has_history: bool | None = None

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict):
            raise ValueError("Expected a mapping of skill conditions")
        lists = {"sections", "plot_types", "languages", "templates", "intents"}
        flags = {"requires_evidence", "requires_figures", "has_history"}
        if set(data) - lists - flags:
            raise ValueError("Unknown skill condition")
        if any(type(data[k]) is not bool for k in flags & data.keys()):
            raise ValueError("Skill conditions require boolean values")
        values = {k: _names(data[k], k) for k in lists & data.keys()}
        if any(not v for v in values.values()):
            raise ValueError("Skill conditions cannot have empty lists")
        if set(values.get("plot_types", ())) - {"plot", "diagram"}:
            raise ValueError("Unknown plot type")
        return cls(**{**data, **values})


def _read(path):
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise ValueError(f"Invalid skill file: {path.name}")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"Skill file exceeds {MAX_BYTES} bytes")
    return data


@dataclass(frozen=True)
class Resource:
    """Index supporting Markdown by digest. Resolve its text only for a selected skill."""

    path: Path
    checksum: str

    @cached_property
    def text(self):
        if self.path.parent.parent.is_symlink():
            raise ValueError("Invalid skill directory")
        data = _read(self.path)
        if sha256(data).hexdigest() != self.checksum:
            raise ValueError("Skill resource changed. Reload the project.")
        return data.decode("utf-8").strip()


@dataclass(frozen=True)
class Skill:
    name: str
    version: str
    description: str
    agents: tuple[str, ...]
    required_tools: tuple[str, ...]
    instructions: str
    conditions: Conditions = Conditions()
    priority: int = 50
    optional: bool = False
    resources: tuple[Resource, ...] = ()

    @cached_property
    def fingerprint(self):
        return digest(
            [
                self.name,
                self.version,
                self.agents,
                self.required_tools,
                self.instructions,
                asdict(self.conditions),
                self.priority,
                self.optional,
                [(asset.path.name, asset.checksum) for asset in self.resources],
            ]
        )


# Project construction is also used for read-only status requests. Cache the small
# trusted headers by value, never by file name, and never cache uploaded content.
@lru_cache(maxsize=256)
def _metadata(header):
    return yaml.safe_load(header)


def load_skill(path: Path) -> Skill:
    text = _read(path).decode("utf-8").replace("\r\n", "\n")
    header, separator, body = text.removeprefix("---\n").partition("\n---\n")
    if not text.startswith("---\n") or not separator or not body.strip():
        raise ValueError(f"Missing skill metadata or instructions: {path.parent.name}")
    try:
        meta = _metadata(header)
    except yaml.YAMLError as exc:
        raise ValueError(f"Malformed skill metadata: {path.parent.name}") from exc
    fields = {
        "name",
        "description",
        "version",
        "agents",
        "required_tools",
        "conditions",
        "priority",
        "optional",
        "resources",
    }
    if not isinstance(meta, dict) or set(meta) - fields:
        raise ValueError("Invalid skill metadata fields")
    for key in ("name", "description", "version"):
        if not isinstance(meta.get(key), str) or not meta[key].strip():
            raise ValueError(f"Missing skill field: {key}")
    if not _NAME.fullmatch(meta["name"]) or meta["name"] != path.parent.name:
        raise ValueError("Skill name must match its directory")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", meta["version"]):
        raise ValueError("Invalid skill version")
    agents = _names(meta.get("agents"), "agents")
    if not agents:
        raise ValueError("A skill must target at least one agent")
    priority = meta.get("priority", 50)
    optional = meta.get("optional", False)
    if type(priority) is not int or not 0 <= priority <= 100 or type(optional) is not bool:
        raise ValueError("Expected priority 0..100 and a boolean optional flag")
    names = meta.get("resources", [])
    if (
        not isinstance(names, list)
        or len(names) > 8
        or not all(isinstance(n, str) and _RESOURCE.fullmatch(n) for n in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("Expected distinct local references/*.md or examples/*.md")
    resources = []
    for name in names:
        file = path.parent / name
        resources.append(Resource(file, sha256(_read(file)).hexdigest()))
    return Skill(
        meta["name"],
        meta["version"],
        meta["description"],
        agents,
        _names(meta.get("required_tools", []), "required_tools"),
        body.strip(),
        Conditions.parse(meta.get("conditions", {})),
        priority,
        optional,
        tuple(resources),
    )
