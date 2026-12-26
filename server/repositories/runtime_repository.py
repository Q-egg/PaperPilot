"""Adapt the engine's parameterized quota journal to InnoDB transactions."""
import os
import re
from contextlib import contextmanager
from decimal import Decimal
from secrets import randbits
from threading import Lock

from pymysql.cursors import Cursor

from research_core.common.file_utils import try_lock
from server.config import settings
from server.repositories.mysql_repository import transaction

_TABLE = re.compile(r"\b(FROM |JOIN |INTO |UPDATE |DELETE FROM )"
                    r"(events|detailed_events|breakers|waiting|cooldowns|attempts|writes)\b")
_lock = Lock()
_process_handle = None


def _process():
    # Container PIDs can collide. The execution volume has the same lock namespace
    # across containers, and the kernel releases a process lease on abrupt exit.
    global _process_handle
    with _lock:
        if _process_handle is None or _process_handle[0] != os.getpid():
            folder = settings().root / "process"
            folder.mkdir(exist_ok=True, parents=True)
            while True:
                pid = randbits(61) + 1
                lease = try_lock(folder / str(pid))
                if lease is not None:
                    _process_handle = (os.getpid(), pid, lease)
                    break
    return _process_handle[1]


class Row(tuple):
    def __new__(cls, names, values):
        result = tuple.__new__(cls, (int(v) if isinstance(v, Decimal) and v == int(v)
                                    else float(v) if isinstance(v, Decimal) else v for v in values))
        result.names = names
        return result

    def keys(self):
        return self.names

    def __getitem__(self, item):
        return super().__getitem__(self.names.index(item) if isinstance(item, str) else item)


class Result(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return self


class Journal:
    def __init__(self, cursor):
        self.cursor = cursor
        self.process_id = _process()

    @staticmethod
    def check_process(pid):
        path = settings().root / "process" / str(int(pid))
        if not path.exists():
            raise ProcessLookupError
        lock = try_lock(path)
        if lock:
            with lock:
                path.unlink(missing_ok=True)
            raise ProcessLookupError

    def execute(self, sql, args=()):
        # Only the engine's static journal statements come through here. Bind values
        # after adapting qmark parameters. Preserve the alias "AS attempts".
        sql = _TABLE.sub(r"\1rt_\2", sql)
        sql = re.sub(r"\b(events|writes|attempts)\.", r"rt_\1.", sql)
        sql = sql.replace("MAX(0,?-started)", "GREATEST(0,?-started)").replace("?", "%s")
        self.cursor.execute(sql, args)
        result = Result()
        result.rowcount = self.cursor.rowcount
        if self.cursor.description:
            names = tuple(field[0] for field in self.cursor.description)
            result.extend(Row(names, row) for row in self.cursor.fetchall())
        return result


@contextmanager
def journal(*, write=True):
    with transaction() as cur:
        # Serialize only the small check-and-reserve phase. No network/model work
        # runs inside a journal transaction. Mirrors BEGIN IMMEDIATE locally.
        if write:
            cur.execute("SELECT id FROM rt_gate WHERE id=1 FOR UPDATE")
            cur.fetchone()
        with cur.connection.cursor(Cursor) as raw:
            yield Journal(raw)
