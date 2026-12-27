"""Prune expired lookup entries and abandoned scratch space, never published artifacts."""
import json
import logging
import os
from pathlib import Path
import re
import shutil
import time

from research_core.common.file_utils import try_lock


RETENTION_SECONDS = 7 * 86400
SWEEP_INTERVAL = 3600
_KEY = re.compile("[0-9a-f]{64}")
_ATTEMPT = re.compile("[0-9a-f]{32}")
log = logging.getLogger(__name__)


def _expired_entries(cache, now):
    for path in cache.glob("*.json"):
        if not _KEY.fullmatch(path.stem) or path.is_symlink():
            continue
        try:
            if json.loads(path.read_bytes())["expires"] > now:
                continue
            # The same lock covers lookup, copying files and replacing this entry.
            guard = try_lock(path.with_suffix(".lock"))
            if guard is not None:
                with guard:
                    if not path.is_symlink() and json.loads(path.read_bytes())["expires"] <= now:
                        path.unlink()
        except (OSError, ValueError, TypeError, KeyError):
            # A corrupt manifest is not permission to delete its source files.
            continue


def _abandoned_attempts(project, now):
    for task in project.iterdir():
        if not _KEY.fullmatch(task.name) or task.is_symlink() or not task.is_dir():
            continue
        artifacts = task / "artifacts"
        if not artifacts.is_dir() or artifacts.is_symlink():
            continue
        lease = try_lock(task / "runner.lock")
        if lease is None:
            continue
        with lease:
            for key in artifacts.iterdir():
                if key.is_symlink() or not key.is_dir() or not _KEY.fullmatch(key.name):
                    continue
                for attempt in key.iterdir():
                    if attempt.is_symlink() or not attempt.is_dir() or not _ATTEMPT.fullmatch(attempt.name):
                        continue
                    marker = attempt / ".unpublished"
                    if not marker.is_file() or marker.is_symlink():
                        continue
                    if now - marker.stat().st_mtime < RETENTION_SECONDS:
                        continue
                    # A result manifest is written before any checkpoint or cache can refer
                    # to an attempt. Keep legacy directories and partial deliveries as well.
                    if any((attempt / name).exists() for name in
                           ("result.json", "sources", "sources.zip", "draft.tex")):
                        continue
                    shutil.rmtree(attempt)


def sweep_project(project: Path, *, now=None):
    cache = project / "cache"
    if project.is_symlink() or cache.is_symlink() or not cache.is_dir():
        return
    try:
        now = time.time() if now is None else now
        stamp = cache / ".maintenance"
        if stamp.is_symlink() or (stamp.exists() and now - stamp.stat().st_mtime < SWEEP_INTERVAL):
            return
        guard = try_lock(cache / ".maintenance.lock")
        if guard is not None:
            with guard:
                _expired_entries(cache, now)
                _abandoned_attempts(project, now)
                stamp.touch(mode=0o600)
                os.utime(stamp, (now, now))
    except OSError as exc:
        log.warning("Cache maintenance deferred (%s)", type(exc).__name__)


def sweep_projects(root):
    area = Path(root) / "workflow"
    if area.is_dir() and not area.is_symlink():
        for project in area.iterdir():
            if _KEY.fullmatch(project.name):
                sweep_project(project)
