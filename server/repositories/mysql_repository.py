"""Small per-process pool. A transaction never spans a model request."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
from queue import Empty, Full, LifoQueue

import pymysql
from pymysql.cursors import DictCursor

from server.config import settings

_pool = LifoQueue(maxsize=12)


def dumps(value):
    # Preserve section order. MySQL native JSON canonicalization can reorder object keys.
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _connect():
    cfg = settings()
    return pymysql.connect(host=cfg.mysql_host, port=cfg.mysql_port, user=cfg.mysql_user,
                           password=cfg.mysql_password, database="paper", charset="utf8mb4",
                           cursorclass=DictCursor, autocommit=False, connect_timeout=4,
                           read_timeout=20, write_timeout=20)


@contextmanager
def transaction():
    pid = os.getpid()
    try:
        owner, connection = _pool.get_nowait()
        if owner != pid:
            connection = _connect()
        else:
            try:
                connection.ping(reconnect=False)
            except pymysql.Error:
                connection = _connect()
    except Empty:
        connection = _connect()
    try:
        connection.begin()
        with connection.cursor() as db:
            yield db
        connection.commit()
    except BaseException:
        try:
            connection.rollback()
        finally:
            connection.close()
        raise
    else:
        try:
            _pool.put_nowait((pid, connection))
        except Full:
            connection.close()


def migrate():
    with transaction() as db:
        for sql in Path(__file__).with_name("schema.sql").read_text().split(";"):
            if sql.strip():
                db.execute(sql)
        # Derive the small polling field for existing and new rows, including recovery writes.
        db.execute("SHOW COLUMNS FROM paper_tasks LIKE 'run_epoch'")
        if not db.fetchone():
            try:
                db.execute("""ALTER TABLE paper_tasks ADD COLUMN run_epoch BIGINT
                              GENERATED ALWAYS AS (JSON_EXTRACT(state_json, '$.epoch')) STORED""")
            except pymysql.Error as exc:
                if exc.args[0] != 1060:  # Another API process may have just added the column.
                    raise


def one(query, params=()):
    with transaction() as db:
        db.execute(query, params)
        return db.fetchone()


def many(query, params=()):
    with transaction() as db:
        db.execute(query, params)
        return db.fetchall()


def scoped_lock(db, scope):
    db.execute("SELECT scope FROM paper_scopes WHERE scope=%s FOR UPDATE", (scope,))
    if not db.fetchone():
        raise RuntimeError("Unregistered scope")
