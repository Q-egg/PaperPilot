"""Resolve the same assets from local entry points and from /app in the service image."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = PROJECT_ROOT / ".orchestra"
TEMPLATES = PROJECT_ROOT / "templates"
