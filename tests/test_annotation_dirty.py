from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

from core.annotation_store import ResultStore, SaveRevisionConflict, load_annotations
from core.reviewer_core import EditCommand, V5AnnotationSession


class AnnotationDirtyTests(unittest.TestCase):
    def linear_track(self):
        rows=pd.DataFrame([dict(frame=f,track_id=1,x=float(f),y=20.,w=6.,h=6.,detected=1,
            confidence=95,**{'class':'bee'},_review_uid=f'linear:{f}') for f in (1,9)])
        with ResultStore(self.path) as store:store.save(rows)
        self.session=V5AnnotationSession();self.session.load_annotation(self.path)
        self.session.add_command(EditCommand('interpolate',dict(track_id=1,anchors=[
            dict(frame=1,x=1.,y=20.,w=6.,h=6.),dict(frame=9,x=9.,y=20.,w=6.,h=6.)])))

    def test_edit_splits_linear_span_and_survives_undo_redo_and_sparse_save(self):
        self.linear_track();self.edit(frame=5,x=25.)
        def geometry():return self.session.track_rows(1).sort_values('frame')['x'].tolist()
        expected=[1.,7.,13.,19.,25.,21.,17.,13.,9.]
        self.assertEqual(geometry(),expected)
        self.session.undo();self.assertEqual(geometry(),[float(f) for f in range(1,10)])
        self.session.redo();self.assertEqual(geometry(),expected)
        self.session.save_edited_as(self.path)
        self.session=V5AnnotationSession();self.session.load_annotation(self.path)
        self.edit(frame=3,x=21.);self.edit(frame=7,x=31.)
        self.assertEqual(geometry(),[1.,11.,21.,23.,25.,28.,31.,20.,9.])
        snapshot,_=self.session.prepare_save(self.path)
        self.assertEqual(snapshot.save_mode,'delta')
        self.assertEqual(set(snapshot.working_df.frame),{2,3,4,6,7,8})
        self.session.save_edited_as(self.path)
        saved,_=load_annotations(self.path)
        self.assertEqual(saved.sort_values('frame').x.tolist(),geometry())

    def test_staged_linear_edit_captures_neighbors_and_matches_replay(self):
        self.linear_track()
        command=EditCommand('update_box',dict(track_id=1,ranges=[(5,5)],box={'x':25.}))
        idx=self.session.affected_index(command)
        self.assertEqual(set(self.session.working_df.loc[self.session.linear_edit_index(idx),'frame']),set(range(2,9)))
        self.session.stage_position_index(idx,command.params['box'],command=command)
        self.session.finalize_staged_position_commands([command])
        self.session.commit_materialized_command(EditCommand('change_position',dict(commands=[
            dict(op=command.op,params=command.params,created_at=command.created_at)])))
        live=self.session.track_rows(1).sort_values('frame')[['x','y','w','h','review_edit_op']].reset_index(drop=True)
        self.session.rebuild()
        pd.testing.assert_frame_equal(live,self.session.track_rows(1).sort_values('frame')[live.columns].reset_index(drop=True))

    def test_manual_tracking_correction_updates_linear_neighbors_without_touching_raw_ids(self):
        from tracking.tracking_models import TrackingBuffer
        self.linear_track();self.session.set_video_info('test.mp4',fps=25,total_frames=9,width=100,height=100)
        buffer=TrackingBuffer(self.session,1,'bee','Manual')
        buffer.put(5,dict(x=25.,y=20.,w=6.,h=6.),'manual_point')
        self.session.add_command(buffer.command())
        self.assertEqual(self.session.track_rows(1).sort_values('frame').x.tolist(),[1.,7.,13.,19.,25.,21.,17.,13.,9.])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "annotations.sqlite"
        frame = pd.DataFrame([
            dict(frame=f, track_id=1, **{"class": "bee"}, detected=1,
                 confidence=95, x=10 + f, y=20, w=6, h=6,
                 bee_count=1, hornet_count=0, is_first_frame=int(f == 1),
                 is_last_frame=int(f == 3), _review_uid=f"row:{f}")
            for f in (1, 2, 3)
        ])
        with ResultStore(self.path) as store:
            store.save(frame)
        self.session = V5AnnotationSession()
        self.session.load_annotation(self.path)

    def edit(self, frame=2, x=50):
        self.session.add_command(EditCommand("update_box", {
            "track_id": 1, "ranges": [(frame, frame)], "box": {"x": x}
        }))

    def test_single_edit_freezes_only_one_row_and_uses_sparse_store(self):
        self.edit()
        snapshot, _ = self.session.prepare_save(self.path)
        self.assertEqual(snapshot.save_mode, "delta")
        self.assertEqual(snapshot.working_df["_review_uid"].tolist(), ["row:2"])
        with patch.object(ResultStore, "save", side_effect=AssertionError("full save")):
            self.session.save_edited_as(self.path)
        saved, _ = load_annotations(self.path)
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved.loc[saved._review_uid.eq("row:2"), "x"].iloc[0], 50)
        self.assertFalse(self.session.dirty)

    def test_save_completion_keeps_later_edit_dirty(self):
        self.edit(x=50)
        snapshot, token = self.session.prepare_save(self.path)
        self.edit(x=70)
        snapshot.save_edited_as(self.path, copy_working=False)
        self.session.mark_saved(token, snapshot.saved_store_revision, self.path)
        self.assertTrue(self.session.dirty)
        pending, _ = self.session.prepare_save(self.path)
        self.assertEqual(pending.working_df["x"].tolist(), [70])
        self.session.save_edited_as(self.path)
        saved, _ = load_annotations(self.path)
        self.assertEqual(saved.loc[saved._review_uid.eq("row:2"), "x"].iloc[0], 70)

    def test_delete_tracks_tombstone_and_new_track_edge(self):
        self.session.add_command(EditCommand("delete", {
            "track_id": 1, "ranges": [(1, 1)]
        }))
        snapshot, _ = self.session.prepare_save(self.path)
        self.assertEqual(snapshot.deleted_save_uids, ("row:1",))
        self.assertEqual(snapshot.working_df["_review_uid"].tolist(), ["row:2"])
        self.session.save_edited_as(self.path)
        saved, _ = load_annotations(self.path)
        self.assertEqual(saved["_review_uid"].tolist(), ["row:2", "row:3"])
        self.assertEqual(saved.loc[saved._review_uid.eq("row:2"), "is_first_frame"].iloc[0], 1)

    def test_metadata_edit_does_not_freeze_detection_rows(self):
        self.session.add_command(EditCommand("set_info_events", {
            "events": [{"type": "capture", "start": 2, "end": 2}]
        }))
        snapshot, _ = self.session.prepare_save(self.path)
        self.assertEqual(snapshot.save_mode, "delta")
        self.assertTrue(snapshot.working_df.empty)
        self.session.save_edited_as(self.path)
        saved, metadata = load_annotations(self.path)
        self.assertEqual(len(saved), 3)
        self.assertEqual(metadata["info_events"][0]["type"], "capture")

    def test_undo_after_save_persists_the_restored_row_and_redo(self):
        self.edit()
        self.session.save_edited_as(self.path)
        edited, _ = load_annotations(self.path)
        self.session.undo()
        self.assertTrue(self.session.dirty)
        self.session.save_edited_as(self.path)
        saved, _ = load_annotations(self.path)
        self.assertEqual(saved.loc[saved._review_uid.eq("row:2"), "x"].iloc[0], 12)
        self.session.redo()
        self.assertTrue(self.session.dirty)
        self.session.save_edited_as(self.path)
        redone, _ = load_annotations(self.path)
        pd.testing.assert_series_equal(redone.set_index("_review_uid").x, edited.set_index("_review_uid").x)

    def test_save_as_clones_sparse_changes_and_untracked_restore_uses_full_snapshot(self):
        self.edit()
        new_path = self.path.with_name("copy.sqlite")
        snapshot, _ = self.session.prepare_save(new_path)
        self.assertEqual(snapshot.save_mode, "delta")
        self.assertEqual(len(snapshot.working_df), 1)
        self.assertEqual(snapshot._save_clone_source,self.path)
        self.session.invalidate_incremental_save()
        snapshot, _ = self.session.prepare_save(self.path)
        self.assertEqual(snapshot.save_mode, "full")

    def test_staged_position_and_commit_remain_sparse(self):
        command = EditCommand("update_box", {
            "track_id": 1, "ranges": [(2, 2)], "box": {"x": 40}
        })
        self.session.stage_position_command(command)
        self.session.finalize_staged_position_commands([command])
        self.session.commit_materialized_command(EditCommand("change_position", {
            "commands": [{"op": "update_box", "params": command.params}],
        }))
        snapshot, _ = self.session.prepare_save(self.path)
        self.assertEqual(snapshot.save_mode, "delta")
        self.assertEqual(snapshot.working_df["_review_uid"].tolist(), ["row:2"])

    def test_frozen_mutable_extra_cells_are_independent(self):
        self.session.working_df["extra"] = pd.Series([{"a": []}, None, None], dtype=object)
        self.session.invalidate_incremental_save()
        snapshot, _ = self.session.prepare_save(self.path)
        self.session.working_df.at[0, "extra"]["a"].append(1)
        self.assertEqual(snapshot.working_df.at[0, "extra"], {"a": []})

    def test_generated_rows_do_not_inherit_raw_provenance(self):
        self.session.working_df["raw_track_id"] = 101
        self.session.working_df["raw_det_index"] = 7
        self.session.working_df["raw_frame"] = [1, 2, 3]
        self.session.working_df["association_route"] = "direct"
        self.session.add_command(EditCommand("add", {
            "track_id": 5, "ranges": [(4, 4)],
            "box": dict(x=30, y=40, w=6, h=6),
        }))
        added = self.session.working_df.loc[self.session.working_df.track_id.eq(5)].iloc[0]
        self.assertEqual(added.raw_det_index, -1)
        self.assertEqual(added.raw_frame, -1)
        self.assertEqual(added.raw_track_id, -1)
        self.assertEqual(added.association_route, "manual")
        self.session.add_command(EditCommand("interpolate", {
            "track_id": 6,
            "anchors": [dict(frame=1, x=1, y=1, w=6, h=6),
                        dict(frame=3, x=3, y=3, w=6, h=6)],
        }))
        interpolated = self.session.working_df.loc[self.session.working_df.track_id.eq(6)].iloc[0]
        self.assertEqual(interpolated.raw_det_index, -1)
        self.assertEqual(interpolated.raw_frame, -1)
        self.assertEqual(interpolated.raw_track_id, -1)
        self.assertEqual(interpolated.association_route, "interpolated")
        observed = self.session.working_df.loc[self.session.working_df._review_uid.eq("row:1")].iloc[0]
        self.assertEqual(observed.raw_det_index, 7)
        self.assertEqual(observed.association_route, "direct")

    def test_unchanged_commands_are_not_copied_or_reserialized(self):
        self.edit()
        self.session.save_edited_as(self.path)
        self.session.metadata["review_notes"] = "metadata only"
        self.session.mark_metadata_dirty()
        snapshot, _ = self.session.prepare_save(self.path)
        self.assertTrue(snapshot._skip_saved_commands)
        self.assertEqual(snapshot.commands, [])
        self.assertEqual(snapshot.persisted_commands, [])
        self.session.save_edited_as(self.path)
        from core.annotation_store import read_commands
        self.assertEqual(read_commands(self.path)[0]["op"], "update_box")

    def test_legacy_frozen_table_path_still_saves_untracked_edits(self):
        self.session.working_df.loc[self.session.working_df._review_uid.eq("row:2"), "x"] = 123
        self.session.save_edited_as(self.path, copy_working=False)
        saved, _ = load_annotations(self.path)
        self.assertEqual(saved.loc[saved._review_uid.eq("row:2"), "x"].iloc[0], 123)

    def test_load_revision_comes_from_the_annotation_read_snapshot(self):
        _, stored = load_annotations(self.path)
        with patch("core.annotation_store.read_save_revision", side_effect=AssertionError("separate revision read")):
            session = V5AnnotationSession()
            session.load_annotation(self.path)
        self.assertEqual(session._store_revision, stored["save_revision"])
        # A later writer must still be rejected even if it runs between the
        # annotation snapshot and completion of the session load.
        rows, old_metadata = load_annotations(self.path)
        with ResultStore(self.path) as store:
            changed = rows.copy()
            changed.loc[changed._review_uid.eq("row:2"), "x"] = 999
            store.save(changed)
        with patch("core.annotation_store.load_annotations", return_value=(rows, old_metadata)):
            session.load_annotation(self.path)
        session.add_command(EditCommand("update_box", {
            "track_id": 1, "ranges": [(2, 2)], "box": {"x": 45},
        }))
        with self.assertRaises(SaveRevisionConflict):
            session.save_edited_as(self.path)
        saved, _ = load_annotations(self.path)
        self.assertEqual(saved.loc[saved._review_uid.eq("row:2"), "x"].iloc[0], 999)

    def test_load_advances_document_generation(self):
        session = V5AnnotationSession()
        self.assertEqual(session._document_generation, 0)
        session.load_annotation(self.path)
        self.assertEqual(session._document_generation, 1)
        session.load_annotation(self.path)
        self.assertEqual(session._document_generation, 2)
        snapshot, _ = session.prepare_save(self.path)
        self.assertEqual(snapshot._document_generation, 2)

    def test_save_as_cannot_overwrite_another_existing_database(self):
        foreign = self.path.with_name("foreign.sqlite")
        frame, _ = load_annotations(self.path)
        frame.loc[:, "x"] = 777
        with ResultStore(foreign) as store:
            store.save(frame, metadata_values={"project_identity": "foreign"})
        before = foreign.read_bytes()
        self.edit()
        for copy_working in (True, False):
            with self.assertRaisesRegex(ValueError, "Choose a new filename"):
                self.session.save_edited_as(foreign, copy_working=copy_working)
        prepared, _ = self.session.prepare_save(foreign)
        with self.assertRaisesRegex(ValueError, "Choose a new filename"):
            prepared.save_edited_as(foreign, copy_working=False)
        self.assertEqual(foreign.read_bytes(), before)
        self.session.save_edited_as(self.path)
        saved, _ = load_annotations(self.path)
        self.assertEqual(saved.loc[saved._review_uid.eq("row:2"), "x"].iloc[0], 50)

    def test_csv_session_does_not_adopt_an_existing_foreign_target(self):
        annotation_path = self.path.with_suffix(".csv")
        frame, _ = load_annotations(self.path)
        frame.to_csv(annotation_path, index=False)
        session = V5AnnotationSession()
        session.load_annotation(annotation_path)
        self.assertIsNone(session.last_saved_path)
        with self.assertRaisesRegex(ValueError, "Choose a new filename"):
            session.save_edited_as(self.path)

    def test_binding_delta_removed_and_readded_uid_is_an_update(self):
        row = self.session.working_df.loc[self.session.working_df._review_uid.eq("row:2")].iloc[0].to_dict()
        row["x"] = 100
        self.session.add_command(EditCommand("binding_delta", {
            "remove_uids": ["row:2"], "add_rows": [row],
        }))
        snapshot, _ = self.session.prepare_save(self.path)
        self.assertNotIn("row:2", snapshot.deleted_save_uids)
        self.assertEqual(snapshot.working_df["_review_uid"].tolist(), ["row:2"])
        self.session.save_edited_as(self.path)
        saved, _ = load_annotations(self.path)
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved.loc[saved._review_uid.eq("row:2"), "x"].iloc[0], 100)


if __name__ == "__main__":
    unittest.main()
