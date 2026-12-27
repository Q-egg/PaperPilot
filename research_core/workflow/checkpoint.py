"""Crash-safe, per-project checkpoints, versioned artifacts and local worker slots.

The graph may lose a whole superstep when a process dies. Commit each branch
independently so a finished search survives interruption of the drawing branch.
"""
from __future__ import annotations

import asyncio
import fcntl
import json
import shutil
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path
from uuid import uuid4

from research_core.common.file_utils import atomic_json, first_free
from research_core.common.hash_utils import checksum, digest, encode


class Checkpoint:
    def __init__(self, root: Path, user: str, project: str, task_id: str):
        if any(not isinstance(x, str) or not x.strip() for x in (user, project, task_id)):
            raise ValueError("user, project, task_id 必须为非空字符串")
        self.user, self.project, self.task_id = user, project, task_id
        self.root = root.resolve()
        area = self.root / "workflow"
        self.base = area / digest([user, project])
        self.directory = self.base / digest(task_id)
        self.state = self.directory / "checkpoint.json"
        self._epoch_stamp = None
        self.runner = self.directory / "runner.lock"
        self.cache = self.base / "cache"
        self.slots = area / "slots"
        for folder in (self.directory, self.cache, self.slots):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)

    def exists(self) -> bool:
        return self.state.exists()

    def read(self) -> dict:
        return json.loads(self.state.read_bytes())

    def read_epoch(self) -> int:
        # atomic_json publishes a new inode. Avoid parsing unchanged manuscripts on each poll.
        stat = self.state.stat()
        stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
        if self._epoch_stamp != stamp:
            self._epoch_value = self.read()["epoch"]
            self._epoch_stamp = stamp
        return self._epoch_value

    @contextmanager
    def transaction(self):
        with (self.directory / "state.lock").open("a+b") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            state = self.read() if self.state.exists() else {}
            yield state
            atomic_json(self.state, state)

    async def reserve(self, total: int, personal: int) -> ExitStack:
        """Never wait for a global slot while consuming the user's quota."""
        while True:
            with ExitStack() as stack:
                user_slot = first_free(self.slots, digest(self.user), personal)
                if user_slot is not None:
                    stack.enter_context(user_slot)
                    shared_slot = first_free(self.slots, "global", total)
                    if shared_slot is not None:
                        stack.enter_context(shared_slot)
                        return stack.pop_all()
            await asyncio.sleep(0.02)

    def attempt(self, key: str) -> Path:
        path = self.directory / "artifacts" / key / uuid4().hex
        path.mkdir(parents=True, mode=0o700)
        (path / ".unpublished").touch(mode=0o600)
        return path

    @staticmethod
    def publish(directory: Path, output: dict) -> dict:
        """Manifest goes into the checkpoint only after bytes and declared files validate."""
        paths = output.get("_files", [])
        if not isinstance(paths, list) or not all(
            isinstance(p, str) and Path(p).is_absolute() for p in paths
        ):
            raise ValueError("_files 必须包含绝对路径")
        hashes = {p: checksum(Path(p)) for p in paths}
        path = directory / "result.json"
        atomic_json(path, output)
        if json.loads(path.read_bytes()) != output:
            raise ValueError("返回值必须可无损序列化为 JSON")
        (directory / ".unpublished").unlink(missing_ok=True)
        return {"artifact": str(path), "sha256": checksum(path), "files": hashes}

    @staticmethod
    def restore(record: dict) -> dict | None:
        try:
            path = Path(record["artifact"])
            if checksum(path) != record["sha256"]:
                return None
            if any(checksum(Path(p)) != h for p, h in record["files"].items()):
                return None
            return json.loads(path.read_bytes())
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @staticmethod
    def surviving_figures(record: dict) -> dict | None:
        """Recover healthy siblings only from a trusted, intact plot manifest."""
        try:
            path = Path(record["artifact"])
            if checksum(path) != record["sha256"]:
                return None
            data = json.loads(path.read_bytes())
            retained = []
            for item in data["figures"]:
                try:
                    name = item["path"]
                    if checksum(Path(name)) == record["files"][name]:
                        retained.append(item)
                except (KeyError, TypeError, ValueError, OSError):
                    continue
            if retained:
                return {"figures": retained, "_files": [item["path"] for item in retained]}
        except (KeyError, TypeError, ValueError, OSError):
            pass
        return None

    def cache_write(self, key: str, record: dict, ttl: float) -> None:
        folder = Path(record["artifact"]).parent
        # Never serve undeclared external assets from another task's output.
        if any(not Path(p).resolve().is_relative_to(folder) for p in record["files"]):
            return
        now = time.time()
        atomic_json(self.cache / f"{key}.json",
                    {"created": now, "expires": now + ttl, "record": record})

    def cache_read(self, key: str, new_dir: Path, ttl: float, *, metadata=None) -> dict | None:
        try:
            entry = json.loads((self.cache / f"{key}.json").read_bytes())
            if time.time() >= min(entry["expires"], entry["created"] + ttl):
                return None
            record = entry["record"]
            value = self.restore(record)
            if value is None:
                return None
            old_dir = Path(record["artifact"]).parent
            for path in record["files"]:
                target = new_dir / Path(path).resolve().relative_to(old_dir)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
                if checksum(target) != record["files"][path]:
                    return None
            # Replace nested absolute paths without mutating the original task.
            restored = json.loads(encode(value).replace(encode(str(old_dir))[1:-1],
                                                      encode(str(new_dir))[1:-1]))
            if metadata is not None and record.get("skills"):
                metadata["skills"] = record["skills"]
            return restored
        except (OSError, ValueError, KeyError, TypeError):
            return None
