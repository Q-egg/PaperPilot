"""SQLite storage shared by project-local memory and evidence."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .hash_utils import scope_digest


class ProjectStore:
    def __init__(self, root, user, project):
        if any(not isinstance(x, str) or not x.strip() for x in (user, project)):
            raise ValueError("A user and project are both required.")
        self.scope = scope_digest(user, project)
        directory = Path(root) / "quality"
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = directory / (self.scope + ".sqlite")

    @contextmanager
    def connect(self, *, write=False):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
