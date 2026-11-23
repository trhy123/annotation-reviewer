from __future__ import annotations

import copy
import pickle
from pathlib import Path
import tempfile
import unittest
import weakref
from unittest.mock import patch

import pandas as pd

from core.annotation_store import ResultStore
from core.reviewer_core import AnnotationSession, EditCommand, V5AnnotationSession


def source_rows():
    return pd.DataFrame([
        dict(frame=frame, track_id=track, **{"class": name}, detected=1,
             confidence=95., x=float(frame), y=20., w=6., h=8.,
             analysis_keep=keep, _review_uid=f"row:{frame}:{track}")
        for frame, track, name, keep in ((1, 1, "bee", 1), (2, 1, "bee", 0),
                                        (4, 1, "bee", 1), (3, 2, "hornet", 1))
    ])


class SessionNavigationCacheTests(unittest.TestCase):
    def setUp(self):
        self.session = V5AnnotationSession()
        self.session.base_df = source_rows()
        self.session.rebuild()

    def test_cached_queries_preserve_values_and_return_independent_containers(self):
        session = self.session
        self.assertEqual(session.track_frames("001"), [1, 4])
        self.assertEqual(session.track_frames(1, kept_only=False), [1, 2, 4])
        summary = session.track_summary(1)
        self.assertEqual(summary["ranges"], [(1, 1), (4, 4)])
        self.assertEqual(summary["ranges_text"], "1, 4")
        self.assertEqual(summary["classes"], "bee")
        self.assertEqual(summary["frame_count"], 2)
        self.assertTrue(summary["has_gap"])
        session.track_frames(1).append(100)
        summary["ranges"].append((50, 60))
        summary["classes"] = "changed by caller"
        self.assertEqual(session.track_frames(1), [1, 4])
        self.assertEqual(session.track_summary(1)["ranges"], [(1, 1), (4, 4)])
        self.assertEqual(session.track_summary(1)["classes"], "bee")

    def test_repeated_queries_skip_dataframe_conversion_and_sorting(self):
        session = self.session
        expected = session.track_summary(1)
        session.track_frames(1, kept_only=False)
        with patch("core.reviewer_core.pd.to_numeric", side_effect=AssertionError("repeated conversion")), \
             patch.object(pd.DataFrame, "sort_values", side_effect=AssertionError("repeated sort")):
            for _ in range(3):
                self.assertEqual(session.track_frames(1), [1, 4])
                self.assertEqual(session.track_frames(1, kept_only=False), [1, 2, 4])
                self.assertEqual(session.track_summary(1), expected)

    def test_frame_bounds_keep_original_empty_invalid_and_rounding_semantics(self):
        session = self.session
        for values in ([], [None, "invalid"], [1.49, 2.5, 3.51],
                       [0., -3.2], [float("nan"), "2.5", "4.6"],
                       [float("inf"), float("-inf"), 4.]):
            with self.subTest(values=values):
                session.working_df = pd.DataFrame({"frame": values})
                expected = (AnnotationSession.min_frame.fget(session),
                            AnnotationSession.max_frame.fget(session))
                self.assertEqual((session.min_frame, session.max_frame), expected)
                self.assertEqual((session.min_frame, session.max_frame), expected)

    def test_repeated_frame_bounds_skip_full_column_conversion(self):
        session = self.session
        self.assertEqual((session.min_frame, session.max_frame), (1, 4))
        with patch("core.reviewer_core.pd.to_numeric", side_effect=AssertionError("rescanned frame bounds")):
            for _ in range(3):
                self.assertEqual((session.min_frame, session.max_frame), (1, 4))

    def test_replaced_dataframe_identity_does_not_reuse_a_released_object_id(self):
        session = self.session
        # Force id collisions deterministically; the real allocator may reuse
        # the cached empty frame's address after an intervening assignment.
        with patch("core.reviewer_core.id", return_value=17, create=True):
            session.working_df = pd.DataFrame({"frame": [1]})
            previous_frame = weakref.ref(session.working_df)
            revision = session.navigation_revision
            self.assertEqual((session.min_frame, session.max_frame), (1, 1))
            session.working_df = pd.DataFrame({"frame": [999]})
            self.assertIsNone(previous_frame())  # The cache must not retain the old table.
            session.working_df = pd.DataFrame({"frame": [3, 20]})
            self.assertNotEqual(session.navigation_revision, revision)
            self.assertEqual((session.min_frame, session.max_frame), (3, 20))
            for start in range(30, 40):
                revision = session.navigation_revision
                session.working_df = pd.DataFrame({"frame": [start, start+5]})
                self.assertNotEqual(session.navigation_revision, revision)
                self.assertEqual((session.min_frame, session.max_frame), (start, start+5))

    def test_frame_bounds_keep_video_count_capture_and_verified_priority_live(self):
        session = self.session
        self.assertEqual((session.min_frame, session.max_frame), (1, 4))
        revision = session.navigation_revision
        with patch("core.reviewer_core.pd.to_numeric", side_effect=AssertionError("rescanned frame bounds")):
            session.total_frames = 10
            self.assertEqual(session.max_frame, 10)
            session.working_capture_frame = 12
            self.assertEqual(session.max_frame, 12)
            session.video_frame_count_verified = True
            self.assertEqual(session.max_frame, 10)
            session.total_frames = 3
            self.assertEqual(session.max_frame, 3)
            session.total_frames = 0
            self.assertEqual(session.max_frame, 12)
            session.video_frame_count_verified = False
            session.working_capture_frame = None
            self.assertEqual(session.max_frame, 4)
            self.assertEqual(session.min_frame, 1)
        self.assertEqual(session.navigation_revision, revision)

    def test_verified_video_count_does_not_require_dataframe_frame_column(self):
        session = self.session
        session.working_df = pd.DataFrame({"other": [1]})
        session.video_frame_count_verified = True
        session.total_frames = 7
        self.assertEqual(session.max_frame, 7)

    def test_frame_bounds_follow_add_delete_undo_rebuild_and_external_remap(self):
        session = self.session
        self.assertEqual((session.min_frame, session.max_frame), (1, 4))
        session.add_command(EditCommand("add", {"track_id": 1, "ranges": [(8, 8)],
                            "box": dict(x=8., y=20., w=6., h=8.), "class": "bee"}))
        self.assertEqual((session.min_frame, session.max_frame), (1, 8))
        session.add_command(EditCommand("delete", {"track_id": 1, "ranges": [(1, 1)]}))
        self.assertEqual((session.min_frame, session.max_frame), (2, 8))
        session.undo()
        self.assertEqual((session.min_frame, session.max_frame), (1, 8))
        session.undo()
        self.assertEqual((session.min_frame, session.max_frame), (1, 4))
        session.working_df.loc[:, "frame"] += 10
        session.rebuild_indexes()
        self.assertEqual((session.min_frame, session.max_frame), (11, 14))
        session.rebuild()
        self.assertEqual((session.min_frame, session.max_frame), (1, 4))

    def test_frame_bounds_follow_picture_identity_reconciliation(self):
        from concurrent.futures import Future
        from media.video_pts_index import VideoPtsIndex
        from media.video_timeline import begin_video_timeline, reconcile_session
        from tracking.tracking_models import TrackingBuffer

        session = self.session
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"video.mkv"
            path.write_bytes(b"video")
            timeline = begin_video_timeline(path, 25., Future())
            session.set_video_info(path, fps=25., total_frames=0, width=100, height=100)
            timeline.remember(60, seconds=2.36)
            buffer = TrackingBuffer(session, 1, "bee", "Manual")
            buffer.put(60, dict(x=20., y=20., w=5., h=5.), "manual_point")
            session.add_command(buffer.command())
            self.assertEqual((session.min_frame, session.max_frame), (1, 60))
            pts = tuple(i/25 + (.76 if i >= 30 else 0) for i in range(60))
            index = VideoPtsIndex(str(path), pts, 25., True, pts, (1,))
            reconcile_session(session, timeline, index)
            self.assertEqual((session.min_frame, session.max_frame), (1, 41))

    def test_rebuild_and_external_index_refresh_invalidate_frame_and_class_queries(self):
        session = self.session
        session.track_summary(1)
        revision = session.navigation_revision
        session.working_df.loc[session.working_df["_review_uid"].eq("row:4:1"), "frame"] = 5
        session.working_df.loc[session.working_df["track_id"].eq(1), "class"] = "hornet"
        session.rebuild_indexes()
        self.assertNotEqual(session.navigation_revision, revision)
        self.assertEqual(session.track_frames(1), [1, 5])
        self.assertEqual(session.track_summary(1)["classes"], "hornet")
        session.rebuild()
        self.assertEqual(session.track_frames(1), [1, 4])
        self.assertEqual(session.track_summary(1)["classes"], "bee")

    def test_keep_change_invalidated_through_existing_external_mutation_hook(self):
        session = self.session
        session.track_summary(1)
        session.working_df.loc[session.working_df["_review_uid"].eq("row:2:1"), "analysis_keep"] = 1
        session.invalidate_incremental_save()
        self.assertEqual(session.track_frames(1), [1, 2, 4])
        self.assertEqual(session.track_summary(1)["frame_count"], 3)

    def test_class_command_undo_and_redo_refresh_summary(self):
        session = self.session
        session.track_summary(1)
        session.add_command(EditCommand("class", {"track_id": 1, "ranges": [(1, 4)], "class": "hornet"}))
        self.assertEqual(session.track_summary(1)["classes"], "hornet")
        session.undo()
        self.assertEqual(session.track_summary(1)["classes"], "bee")
        session.redo()
        self.assertEqual(session.track_summary(1)["classes"], "hornet")

    def test_add_delete_and_identity_edit_refresh_frames(self):
        session = self.session
        session.track_frames(1)
        session.add_command(EditCommand("add", {"track_id": 1, "ranges": [(5, 5)],
                            "box": dict(x=5., y=20., w=6., h=8.), "class": "bee"}))
        self.assertEqual(session.track_frames(1), [1, 4, 5])
        session.add_command(EditCommand("delete", {"track_id": 1, "ranges": [(4, 4)]}))
        self.assertEqual(session.track_frames(1), [1, 5])
        session.add_command(EditCommand("set_id", {"track_id": 1, "new_id": 7, "ranges": [(5, 5)]}))
        self.assertEqual(session.track_frames(1), [1])
        self.assertEqual(session.track_frames(7), [5])
        session.undo()
        self.assertEqual(session.track_frames(1), [1, 5])
        self.assertEqual(session.track_frames(7), [])
        session.redo()
        self.assertEqual(session.track_frames(7), [5])

    def test_binding_delta_replaces_same_uid_and_refreshes_queries(self):
        session = self.session
        session.track_summary(1)
        before = session.row_by_uid("row:4:1").to_dict()
        changed = dict(before, frame=8, **{"class": "hornet"})
        session.add_command(EditCommand("binding_delta", {"remove_uids": ["row:4:1"], "add_rows": [changed]}))
        self.assertEqual(session.track_frames(1), [1, 8])
        self.assertEqual(session.track_summary(1)["classes"], "bee, hornet")

    def test_analysis_window_and_capture_are_never_hidden_by_cached_summary(self):
        session = self.session
        self.assertFalse(session.track_summary(1)["crosses_analysis_window"])
        session.add_command(EditCommand("set_window", {"start_frame": 2, "end_frame": 4}))
        self.assertTrue(session.track_summary(1)["crosses_analysis_window"])
        session.undo()
        self.assertFalse(session.track_summary(1)["crosses_analysis_window"])
        session.working_capture_frame = 2  # Metadata loading also assigns these properties directly.
        self.assertTrue(session.track_summary(1)["crosses_analysis_window"])
        session.working_analysis_end_frame = 5
        self.assertFalse(session.track_summary(1)["crosses_analysis_window"])

    def test_continuous_coordinates_stay_live_through_staging_commit_and_undo(self):
        session = self.session
        session.track_summary(1)
        revision = session.navigation_revision
        command = EditCommand("update_box", {"track_id": 1, "ranges": [(1, 1)], "box": {"x": 90.}})
        self.assertTrue(session.stage_position_command(command))
        self.assertNotEqual(session.navigation_revision, revision)
        self.assertEqual(float(session.track_rows(1).iloc[0]["x"]), 90.)
        self.assertEqual(float(session.frame_rows(1).iloc[0]["x"]), 90.)
        self.assertEqual(session.track_frames(1), [1, 4])
        session.finalize_staged_position_commands([command])
        session.commit_materialized_command(EditCommand("change_position", {
            "commands": [{"op": command.op, "params": command.params}]}))
        session.undo()
        self.assertEqual(float(session.track_rows(1).iloc[0]["x"]), 1.)
        session.redo()
        self.assertEqual(float(session.track_rows(1).iloc[0]["x"]), 90.)
        session.working_df.loc[session.uid_index["row:1:1"], "x"] = 1.  # Lightweight step undo restores coordinates in place.
        self.assertEqual(float(session.track_rows(1).iloc[0]["x"]), 1.)
        self.assertEqual(float(session.row_by_uid("row:1:1")["x"]), 1.)

    def test_continuous_precomputed_index_updates_revision_and_live_rows(self):
        session = self.session
        session.track_summary(1)
        revision = session.navigation_revision
        index = pd.Index([session.uid_index["row:4:1"]])
        self.assertTrue(session.stage_position_index(index, {"x": 40.}))
        self.assertNotEqual(session.navigation_revision, revision)
        self.assertEqual(float(session.track_rows(1).iloc[-1]["x"]), 40.)

    def test_load_cannot_reuse_previous_document_cache(self):
        session = self.session
        session.track_summary(1)
        revision = session.navigation_revision
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"other.sqlite"
            frame = source_rows().iloc[:1].copy()
            frame["frame"] = 20
            frame["class"] = "hornet"
            with ResultStore(path) as store:
                store.save(frame)
            session.load_annotation(path)
        self.assertNotEqual(session.navigation_revision, revision)
        self.assertEqual(session.track_frames(1), [20])
        self.assertEqual(session.track_summary(1)["classes"], "hornet")
        self.assertEqual((session.min_frame, session.max_frame), (20, 20))

    def test_cache_is_bounded_and_shallow_session_copy_does_not_poison_original(self):
        session = self.session
        for track in range(500):
            session.track_summary(track)
        self.assertLessEqual(len(session._navigation_queries), 128)
        expected = session.track_summary(1)
        shadow = copy.copy(session)
        shadow.working_df = session.working_df.iloc[:1].copy()
        shadow.rebuild_indexes()
        self.assertEqual(shadow.track_frames(1), [1])
        self.assertEqual(session.track_summary(1), expected)
        self.assertIsNot(session._navigation_queries, shadow._navigation_queries)

    def test_empty_and_invalid_queries_keep_the_existing_public_shape(self):
        for track in (None, "invalid", 999):
            self.assertEqual(self.session.track_frames(track), [])
            self.assertEqual(self.session.track_summary(track)["ranges"], [])
        self.session.base_df = pd.DataFrame()
        self.session.rebuild()
        self.assertEqual(self.session.track_frames(1), [])
        self.assertEqual(self.session.track_summary(1)["frame_count"], 0)

    def test_recovered_session_without_transient_cache_fields_initializes_lazily(self):
        session = self.session
        for name in ("_navigation_index_revision", "_navigation_cache_revision", "_navigation_queries"):
            delattr(session, name)
        self.assertEqual(session.track_frames(1), [1, 4])
        session.rebuild_indexes()
        self.assertEqual(session.track_summary(1)["frame_count"], 2)

    def test_navigation_cache_does_not_change_recovery_pickle_or_survive_copy(self):
        session = self.session
        before = pickle.dumps(session)
        session.track_summary(1)
        session.track_summary(2)
        self.assertEqual(pickle.dumps(session), before)
        restored = pickle.loads(before)
        self.assertNotIn("_navigation_queries", restored.__dict__)
        self.assertNotIn("_navigation_dataframe_ref", restored.__dict__)
        self.assertNotIn("_navigation_dataframe_token", restored.__dict__)
        self.assertEqual(restored.track_frames(1), [1, 4])
        copied = copy.deepcopy(session)
        self.assertNotIn("_navigation_queries", copied.__dict__)
        self.assertEqual(copied.track_summary(1), session.track_summary(1))


if __name__ == "__main__":
    unittest.main()
