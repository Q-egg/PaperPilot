"""Canonical content hashes for checkpoints and project-scoped storage."""

import json
from hashlib import sha256
from pathlib import Path


def encode(value, *, canonical=False) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=canonical, separators=(",", ":")
    ).encode()


def digest(value) -> str:
    return sha256(encode(value, canonical=True)).hexdigest()


def checksum(path: Path) -> str:
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("产物缺失或为空")
    h = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def scope_digest(*parts):
    """Scope keys have always encoded the full sequence, including a single argument."""
    return digest(parts)
