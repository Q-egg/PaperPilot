"""Read exactly one entry from the trusted citation catalog."""

import sqlite3
from contextlib import closing

from research_core.runtime.reliability import GatewayError, call, request_timeout


def _lookup(path, key):
    if path is None or not path.is_file():
        raise GatewayError("unavailable")
    with closing(
        sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro", uri=True, timeout=min(2, request_timeout(2))
        )
    ) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.row_factory = sqlite3.Row
        row = db.execute(
            "SELECT cite_key,title,doc_id,version FROM papers WHERE cite_key=?", (key,)
        ).fetchone()
        return {"paper": dict(row) if row else None}


def query_database(ctx, request):
    """Look up a citation key in the project's read-only publication catalog."""
    if ctx.citation_lookup is not None:
        return call(
            "database",
            "mysql",
            "paper_lookup",
            lambda: {"paper": ctx.citation_lookup(request.cite_key)},
            attempts=1,
        )
    return call(
        "database", "sqlite", "paper_lookup", lambda: _lookup(ctx.database, request.cite_key), attempts=1
    )
