"""Exercise maintenance with real file locks and isolated temporary projects."""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from research_core.common.file_utils import atomic_json, atomic_write_bytes, try_lock
from research_core.workflow.checkpoint import Checkpoint
from research_core.workflow.retention import RETENTION_SECONDS, SWEEP_INTERVAL, sweep_project


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cp = Checkpoint(self.root, "owner", "project", "test")
        self.now = time()

    def test_epoch_probe_reloads_only_after_replacement(self):
        atomic_json(self.cp.state, {"epoch": 1})
        with patch.object(self.cp, "read", wraps=self.cp.read) as read:
            for _ in range(20):
                self.assertEqual(self.cp.read_epoch(), 1)
            read.assert_called_once()
            atomic_json(self.cp.state, {"epoch": 2})
            self.assertEqual(self.cp.read_epoch(), 2)
            self.assertEqual(read.call_count, 2)

    def test_cache_expiry_respects_busy_key_and_keeps_original_artifact(self):
        cp = self.cp
        key = "a" * 64
        directory = cp.attempt(key)
        result = {"text": "published"}
        record = cp.publish(directory, result)
        cp.cache_write(key, record, 1)
        cp.cache_write("b"*64, record, 86400)
        path = cp.cache / f"{key}.json"
        with try_lock(cp.cache / f"{key}.lock"):
            sweep_project(cp.base, now=self.now + 5)
            self.assertTrue(path.exists())
        sweep_project(cp.base, now=self.now + SWEEP_INTERVAL + 10)
        self.assertFalse(path.exists())
        self.assertTrue((cp.cache / ("b"*64 + ".json")).exists())
        self.assertEqual(cp.restore(record), result)

    def test_only_old_unpublished_scratch_can_be_removed(self):
        cp = self.cp
        stale, fresh, legacy, draft, output = [cp.attempt(k*64) for k in "abcde"]
        old = self.now - RETENTION_SECONDS - 100
        for path in (stale, draft, output):
            os.utime(path / ".unpublished", (old, old))
        (draft / "draft.tex").touch()
        (output / "sources.zip").touch()
        (legacy / ".unpublished").unlink()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / ".unpublished").touch()
        os.utime(outside / ".unpublished", (old, old))
        (stale.parent / ("f"*32)).symlink_to(outside, target_is_directory=True)
        with try_lock(cp.runner):
            sweep_project(cp.base, now=self.now)
            self.assertTrue(stale.exists())
        sweep_project(cp.base, now=self.now + SWEEP_INTERVAL + 1)
        self.assertFalse(stale.exists())
        for path in (fresh, legacy, draft, output, outside):
            self.assertTrue(path.exists())

    def test_atomic_write_failure_preserves_target_and_removes_temporary_file(self):
        dest = self.root / "reports" / "report.md"
        atomic_write_bytes(dest, b"before")
        with patch("research_core.common.file_utils.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                atomic_write_bytes(dest, b"after")
        self.assertEqual(dest.read_bytes(), b"before")
        self.assertEqual(list(dest.parent.iterdir()), [dest])
