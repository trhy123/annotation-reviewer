import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from detection.raw_detection_cache import RawCacheReader, RawCacheWriter, read_metadata


def payload(ids=None):
    return {"xywh": [[11.125, 22.25, 8.5, 9.75]], "cls": [0], "conf": [0.125], "id": ids}


class RawCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "raw.sqlite"

    def test_preserves_empty_frames_order_optional_ids_and_precision(self):
        writer = RawCacheWriter(self.path, {"total_frames": 3}, commit_frames=8)
        writer.add_frame(1, payload([2 ** 35]))
        writer.add_frame(2, {"xywh": [], "id": None, "cls": [], "conf": []})
        writer.add_frame(3, payload())
        writer.finish()
        writer.close()
        reader = RawCacheReader(self.path)
        try:
            frames = list(reader.frames())
            self.assertEqual([f for f, _ in frames], [1, 2, 3])
            self.assertEqual(frames[0][1], payload([2 ** 35]))
            self.assertEqual(frames[1][1]["xywh"], [])
            self.assertIsNone(frames[2][1]["id"])
            self.assertTrue(reader.metadata["complete"])
        finally:
            reader.close()

    def test_pause_flush_and_concurrent_reader_snapshot(self):
        writer = RawCacheWriter(self.path, commit_frames=100)
        self.addCleanup(writer.close)
        writer.add_frame(1, payload([7]))
        self.assertEqual(read_metadata(self.path)["last_frame"], 0)
        writer.flush("paused")
        reader = RawCacheReader(self.path)
        try:
            self.assertEqual(reader.metadata["state"], "paused")
            writer.add_frame(2, payload([8]))
            writer.flush("running")
            self.assertEqual(len(list(reader.frames())), 1)
            self.assertEqual(read_metadata(self.path)["last_frame"], 2)
        finally:
            reader.close()
        writer.finish("interrupted")
        self.assertFalse(read_metadata(self.path)["complete"])

    def test_hard_crash_preserves_only_whole_committed_batch(self):
        script = "\n".join([
            "import os, sys",
            "from detection.raw_detection_cache import RawCacheWriter",
            "w=RawCacheWriter(sys.argv[1], commit_frames=2)",
            "p={'xywh':[[1,2,3,4]],'cls':[0],'conf':[.9],'id':[4]}",
            "w.add_frame(1,p)", "w.add_frame(2,p)", "w.add_frame(3,p)",
            "os._exit(0)",
        ])
        subprocess.run([sys.executable, "-c", script, str(self.path)], check=True,
                       cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(read_metadata(self.path)["last_frame"], 2)
        reader = RawCacheReader(self.path)
        try:
            self.assertEqual([frame for frame, _ in reader.frames()], [1, 2])
        finally:
            reader.close()
        connection = sqlite3.connect(self.path)
        try:
            self.assertEqual(connection.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            connection.close()

    def test_never_overwrites_existing_cache(self):
        writer = RawCacheWriter(self.path)
        writer.close()
        before = self.path.read_bytes()
        with self.assertRaises(FileExistsError):
            RawCacheWriter(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_partial_finish_not_marked_complete_and_close_flushes(self):
        writer = RawCacheWriter(self.path, {"total_frames": 100})
        writer.add_frame(1, payload([1]))
        writer.finish()
        writer.close()
        self.assertEqual(read_metadata(self.path)["state"], "incomplete")
        self.assertFalse(read_metadata(self.path)["complete"])

    def test_incomplete_frame_arrays_do_not_create_half_frame(self):
        writer = RawCacheWriter(self.path)
        bad = payload([1])
        bad["conf"] = []
        with self.assertRaises(ValueError):
            writer.add_frame(1, bad)
        writer.close()
        self.assertEqual(read_metadata(self.path)["frame_count"], 0)

    def test_cache_with_hole_is_not_silently_replayed(self):
        writer = RawCacheWriter(self.path)
        writer.add_frame(1, payload([1]))
        writer.add_frame(3, payload([1]))
        writer.close()
        reader = RawCacheReader(self.path)
        try:
            with self.assertRaisesRegex(ValueError, "missing frame 2"):
                list(reader.frames())
        finally:
            reader.close()


if __name__ == "__main__":
    unittest.main()
