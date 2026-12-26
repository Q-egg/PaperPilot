"""Writer-side idempotency. Never replay a write with an unknown outcome."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from research_core.common.file_utils import atomic_json
from research_core.runtime.admission import GatewayError
from research_core.runtime.runtime_store import Scope, append, clear_abandoned, database, digest


def key(scope, target, write_key):
    return digest(scope.trace, scope.node, scope.version, target.key, write_key)


def _path(scope, receipt, ticket):
    return Path(scope.root) / ".service" / "receipts" / scope.trace / f"{receipt}-{ticket}.json"


def commit(scope, receipt, ticket, result):
    """Private, atomic artifact before marker. A late result cannot overwrite a new attempt."""
    checksum = digest(result)
    path = _path(scope, receipt, ticket)
    atomic_json(path, {"checksum": checksum, "result": result})
    with database(scope.root) as db:
        db.execute(
            """UPDATE writes SET state='committed',checksum=?,updated=?
               WHERE receipt=? AND owner_attempt=?""",
            (checksum, time.time(), receipt, ticket),
        )


def failed(scope, receipt, ticket, *, definite):
    with database(scope.root) as db:
        if definite:
            db.execute("DELETE FROM writes WHERE receipt=? AND owner_attempt=? AND state!='committed'",
                       (receipt, ticket))
        else:
            db.execute("""UPDATE writes SET state='uncertain',updated=?
                          WHERE receipt=? AND owner_attempt=? AND state!='committed'""",
                       (time.time(), receipt, ticket))


def _local(scope, row):
    try:
        data = json.loads(_path(scope, row["receipt"], row["owner_attempt"]).read_bytes())
        if (digest(data["result"]) == data["checksum"]
                and row["checksum"] in (None, data["checksum"])):
            return True, data["result"]
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return False, None


def recover_local_writes(root, task_id, user_id, project_id):
    """Repair the narrow crash window after atomic output but before DB commit.

    Validate private artifacts outside the transaction. Fence the marker with
    the receipt owner and recheck liveness before touching any active attempt.
    """
    scope = Scope(Path(root), task_id, user_id, project_id, "workflow")
    with database(root, write=False) as db:
        rows = db.execute(
            "SELECT * FROM writes WHERE trace=? AND state!='committed'", (scope.trace,)
        ).fetchall()
    verified = []
    for row in rows:
        found, result = _local(scope, row)
        if found:
            verified.append((digest(result), row["receipt"], row["owner_attempt"]))
    restored = 0
    if verified:
        with database(root) as db:
            clear_abandoned(db, time.time())
            for checksum, receipt, ticket in verified:
                changed = db.execute(
                    """UPDATE writes SET state='committed',checksum=?,updated=?
                       WHERE trace=? AND receipt=? AND owner_attempt=? AND state!='committed'
                       AND NOT EXISTS(SELECT 1 FROM events WHERE id=? AND running=1)""",
                    (checksum, time.time(), scope.trace, receipt, ticket, ticket),
                ).rowcount
                if changed:
                    append(db, scope, "receipt", "recovered")
                    restored += 1
    return restored


def recover(scope, receipt, lookup=None):
    """Check the durable local result, then an optional provider status API."""
    with database(scope.root, write=False) as db:
        row = db.execute("SELECT * FROM writes WHERE receipt=? AND trace=?",
                         (receipt, scope.trace)).fetchone()
    if row is None:
        return False, None
    ticket = row["owner_attempt"]
    found, result = _local(scope, row)
    if found:
        if row["state"] != "committed":
            commit(scope, receipt, ticket, result)
        return True, result
    if lookup is not None:
        try:
            found = lookup()
        except Exception:
            found = None
        if found is not None:
            commit(scope, receipt, ticket, found)
            return True, found
    with database(scope.root) as db:
        db.execute(
            """UPDATE writes SET state='uncertain',updated=?
               WHERE receipt=? AND owner_attempt=? AND updated=?""",
            (time.time(), receipt, ticket, row["updated"]),
        )
    raise GatewayError("uncertain_write")


def resolve_write(root, task_id, user_id, project_id, receipt, *, not_executed=False, result=None):
    """Explicit operator reconciliation after the provider confirms an outcome."""
    if bool(not_executed) == (result is not None) or not re.fullmatch("[a-f0-9]{64}", receipt):
        raise GatewayError("invalid_request")
    recover_local_writes(root, task_id, user_id, project_id)
    scope = Scope(Path(root), task_id, user_id, project_id, "workflow")
    with database(scope.root) as db:
        clear_abandoned(db, time.time())
        row = db.execute(
            """SELECT owner_attempt FROM writes WHERE trace=? AND receipt=? AND state!='committed'
               AND NOT EXISTS(SELECT 1 FROM events WHERE id=owner_attempt AND running=1)""",
            (scope.trace, receipt),
        ).fetchone()
        if not row:
            raise GatewayError("forbidden")
        if not_executed:
            db.execute("DELETE FROM writes WHERE receipt=?", (receipt,))
            append(db, scope, "reconcile", "not_executed")
            return
        # Replace the worker's ticket so no late response can overwrite a manual result.
        ticket = append(db, scope, "reconcile", "confirmed")
        db.execute("UPDATE writes SET owner_attempt=? WHERE receipt=?", (ticket, receipt))
    commit(scope, receipt, ticket, result)
