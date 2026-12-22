import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import movies_playback as playback


class PlaybackHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.a = "local-" + "a" * 32
        self.b = "local-" + "b" * 32

    def test_persist_and_resume(self):
        self.assertIsNone(playback.get(self.root, self.a))
        item = playback.record(self.root, self.a, 65.5, 3600)
        self.assertEqual(item["resumePosition"], 65.5)
        self.assertFalse(item["completed"])
        self.assertEqual(playback.get(self.root, self.a), item)
        self.assertEqual(playback.recent(self.root), [item])
        path = self.root / "playback-history.sqlite3"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_update_and_completed_then_replay(self):
        playback.record(self.root, self.a, 60, 100)
        finished = playback.record(self.root, self.a, 97, 100)
        self.assertTrue(finished["completed"])
        self.assertEqual(finished["resumePosition"], 0)
        self.assertEqual(finished["position"], 97)
        replayed = playback.record(self.root, self.a, 5, 100)
        self.assertFalse(replayed["completed"])
        self.assertEqual(replayed["resumePosition"], 5)
        self.assertEqual(len(playback.recent(self.root)), 1)

    def test_sort_limit_and_cap(self):
        with patch.object(playback.time, "time", side_effect=[1, 2, 3]), patch.object(playback, "MAX_HISTORY", 2):
            playback.record(self.root, self.a, 10, 100)
            playback.record(self.root, self.b, 20, 100)
            c = "local-" + "c" * 32
            playback.record(self.root, c, 30, 100)
        self.assertIsNone(playback.get(self.root, self.a))
        self.assertEqual([r["id"] for r in playback.recent(self.root)], [c, self.b])
        self.assertEqual([r["id"] for r in playback.recent(self.root, 1)], [c])
        for limit in (0, 101, True, "3"):
            with self.assertRaises(ValueError):
                playback.recent(self.root, limit)

    def test_validation(self):
        for identity in ("../local-" + "a" * 32, self.a + "\n", "local-" + "A" * 32, "movie:42", None):
            with self.assertRaises(ValueError):
                playback.record(self.root, identity, 1, 10)
            with self.assertRaises(ValueError):
                playback.get(self.root, identity)
        for position, duration in ((True, 10), (float("nan"), 10), (1, float("inf")),
                (1, 0), (11, 10), (-1, 10), ("1", 10), (1, playback.MAX_DURATION + 1)):
            with self.assertRaises(ValueError):
                playback.record(self.root, self.a, position, duration)
        self.assertEqual(playback.recent(self.root), [])

    def test_reject_symlink_and_insecure_storage(self):
        path = self.root / "playback-history.sqlite3"
        other = self.root / "not-a-database"
        other.write_text("preserve")
        path.symlink_to(other)
        with self.assertRaises(OSError):
            playback.record(self.root, self.a, 1, 10)
        self.assertEqual(other.read_text(), "preserve")
        path.unlink()
        path.touch(mode=0o644)
        with self.assertRaises(RuntimeError):
            playback.recent(self.root)

    def test_reject_nonregular_storage(self):
        os.mkfifo(self.root / "playback-history.sqlite3", 0o600)
        with self.assertRaises(RuntimeError):
            playback.recent(self.root)


if __name__ == "__main__":
    unittest.main()
