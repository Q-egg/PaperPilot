"""Publish only the citation columns needed for version checks."""

import sqlite3
from contextlib import closing
from pathlib import Path


def write_catalog(path: Path, citations: dict):
    """Materialize only approved columns, never the checkpoint, memory or telemetry DB."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE papers(cite_key TEXT PRIMARY KEY,title TEXT,doc_id TEXT,version TEXT)")
        db.executemany(
            "INSERT INTO papers VALUES(?,?,?,?)",
            [
                (key, item["title"], item.get("doc_id", item.get("paper_id")), item.get("version"))
                for key, item in citations.items()
            ],
        )


def stage_catalog(ctx, library, citations):
    if hasattr(library, "stage_sources"):
        return {"catalog_id": library.stage_sources(citations)}
    path = ctx.workdir / "papers.sqlite"
    write_catalog(path, citations)
    return {"catalog": str(path), "_files": [str(path)]}
