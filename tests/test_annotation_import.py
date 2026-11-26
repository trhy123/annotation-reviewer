import tempfile
import unittest
import json
from pathlib import Path

import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history

from core.annotation_import import csv_append_command, tag_loaded_sources, source_entries
from core.reviewer_core import V5AnnotationSession as AnnotationSession, EditCommand
from inference.raw_inference_cache import RawCacheWriter, preview_frame


class ImportTests(unittest.TestCase):
    def test_append_preserves_edits_remaps_conflicts_undo_redo_and_export(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            original = directory / "stick.csv"
            incoming = directory / "bees.csv"
            header = "frame,track_id,class,x,y,w,h,confidence,detected\n"
            original.write_text(header + "1,1,stick,10,20,10,10,100,1\n", encoding="utf-8")
            incoming.write_text(header + "1,1,bee,30,40,10,10,95,1\n2,2,hornet,40,50,20,20,90,1\n", encoding="utf-8")
            session = AnnotationSession()
            session.load_annotation(original)
            session.add_command(EditCommand("class", {"track_id": 1, "ranges": [(1, 1)], "class": "pole"}))
            tag_loaded_sources(session, original)
            before = session.working_df.copy()
            command, mapping = csv_append_command(incoming, before)
            self.assertEqual(mapping, {1: 3, 2: 2})
            session.add_command(command)
            self.assertEqual(set(session.working_df.track_id), {1, 2, 3})
            self.assertEqual(session.working_df.loc[session.working_df.track_id == 1, "class"].iloc[0], "pole")
            self.assertTrue(session.dirty)
            session.undo()
            pd.testing.assert_frame_equal(session.working_df[before.columns], before)
            session.redo()
            output = directory / "combined.sqlite"
            _, log_path, _ = session.save_edited_as(output)
            reopened = AnnotationSession()
            reopened.load_annotation(output)
            self.assertEqual(set(reopened.working_df.track_id), {1, 2, 3})
            self.assertNotIn("import_source_csv", reopened.working_df.columns)
            self.assertEqual(len(source_entries(session.working_df)), 2)
            self.assertIsNone(log_path)
            source_counts = project_metadata(output)['import_sources']
            self.assertEqual(source_counts[str(original.resolve())], 1)
            self.assertEqual(source_counts[str(incoming.resolve())], 2)
            self.assertIn("Append annotations: bees.csv", read_history(output)[-1]['details'])
            self.assertEqual(len(pd.read_csv(original)), 1)
            self.assertEqual(len(pd.read_csv(incoming)), 2)

    def test_append_to_unsaved_tracking_session(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bee.csv"
            path.write_text("frame,track_id,class,x,y,w,h,confidence,detected\n1,1,bee,20,20,10,10,90,1\n", encoding="utf-8")
            session = AnnotationSession()
            session.add_command(EditCommand("tracking_session", {"track_id": 1, "added_rows": [
                {"frame": frame, "track_id": 1, "class": "stick", "x": 1, "y": 2, "w": 4, "h": 5,
                 "detected": 1, "confidence": 100, "_review_uid": f"tracking:{frame}"} for frame in (1, 2)]}))
            command, _ = csv_append_command(path, session.working_df)
            session.add_command(command)
            self.assertEqual(len(session.working_df), 3)
            self.assertEqual(set(session.working_df.track_id), {1, 2})
            self.assertIsNone(session.annotation_path)
            session.undo()
            self.assertEqual(len(session.working_df), 2)
            session.redo()
            self.assertEqual(len(session.working_df), 3)

    def test_raw_preview_committed_empty_and_untracked_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raw.sqlite"
            writer = RawCacheWriter(path, {"class_names": {0: "bee"}}, commit_frames=32)
            writer.add_frame(1, {"xywh": [[20, 30, 10, 12]], "id": None, "cls": [0], "conf": [.9]})
            self.assertEqual(preview_frame(path, 1), [])
            writer.flush("paused")
            rows = preview_frame(path, 1)
            self.assertEqual(rows[0]["class"], "bee")
            self.assertEqual(rows[0]["x1"], 15)
            self.assertEqual(rows[0]["confidence"], 90)
            self.assertLess(rows[0]["track_id"], 0)
            self.assertEqual(preview_frame(path, 2), [])
            writer.close()
            self.assertEqual(preview_frame(path, 1), rows)


if __name__ == "__main__":
    unittest.main()
