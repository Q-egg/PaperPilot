"""Freeze project memory across async jobs and their worker threads."""

from contextlib import contextmanager
from contextvars import ContextVar

from research_core.common.hash_utils import digest

# Immutable, scoped to a single run (including asyncio.to_thread workers).
# Checkpoints only need the version, never an archive of deleted memories.
_READ_VIEW = ContextVar("paperpilot_memory_view", default=None)


@contextmanager
def snapshot(store):
    entries = store.list()
    version = digest(entries)
    token = _READ_VIEW.set((store.path.resolve(), tuple(tuple(row.items()) for row in entries)))
    try:
        yield version
    finally:
        _READ_VIEW.reset(token)


def read_view(store):
    view = _READ_VIEW.get()
    if view and view[0] == store.path.resolve():
        return [dict(row) for row in view[1]]
    return store.list()
