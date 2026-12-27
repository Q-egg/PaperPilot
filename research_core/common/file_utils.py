# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Atomic file writes, file locks and MIME types used by local jobs."""

import asyncio
import fcntl
import os
import os.path as osp
import tempfile
from pathlib import Path

from .hash_utils import encode


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def atomic_json(path: Path, data) -> None:
    atomic_write_bytes(path, encode(data))


def try_lock(path: Path):
    """POSIX file locks release on normal exit, cancellation and SIGKILL."""
    file = path.open("a+b")
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return file
    except BlockingIOError:
        file.close()
        return None
    except BaseException:
        file.close()
        raise


async def acquire(path: Path):
    while True:
        lock = try_lock(path)
        if lock is not None:
            return lock
        await asyncio.sleep(0.02)


def first_free(path: Path, prefix: str, total: int):
    for i in range(total):
        lock = try_lock(path / f"{prefix}-{i}.lock")
        if lock is not None:
            return lock
    return None


# Map image file extensions to their MIME types.
_IMAGE_EXTENSION_MIME_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def get_image_mime_type(image_path: str, default: str = "image/png") -> str:
    """Returns the MIME type for an image based on its file extension, with a customizable default type."""
    extension = osp.splitext(image_path)[1].lower()
    return _IMAGE_EXTENSION_MIME_TYPES.get(extension, default)
