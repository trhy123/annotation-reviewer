import copy
import pickle
import tempfile
import threading
import unittest
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history

from core.reviewer_core import V5AnnotationSession, EditCommand
from tracking.tracking_models import TrackingBuffer
from media.video_pts_index import VideoPtsIndex, request_video_pts_index
from media.video_timeline import (begin_video_timeline, reconcile_session, PictureMapper,
                            UnresolvedPicture, reconcile_staged_steps, capture_picture_refs)


class TimelineTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name)/'video.mkv'
        self.path.write_bytes(b'video')
        self.future = Future()
        self.book = begin_video_timeline(self.path, 25., self.future)
        pts = tuple(i/25 + (.76 if i >= 30 else 0) for i in range(60))
        self.index = VideoPtsIndex(str(self.path), pts, 25., True, pts, (1,))
        self.session = V5AnnotationSession()
        self.session.set_video_info(self.path, fps=25, total_frames=79, width=100, height=100)

    def tearDown(self):
        self.folder.cleanup()

    def point(self, frame=60, x=20):
        self.book.remember(frame, seconds=2.36)  # Actual picture 41.
        b = TrackingBuffer(self.session, 1, 'bee', 'Manual')
        b.put(frame, dict(x=x, y=20, w=5, h=5), 'manual_point')
        self.session.add_command(b.command())

    def test_edit_recovery_history_and_redo_follow_picture(self):
        self.point()
        recovered = pickle.loads(pickle.dumps(self.session))
        self.book.remember(60, seconds=2.4)  # Later navigation must not change this edit.
        reconcile_session(recovered, self.book, self.index)
        self.assertEqual(recovered.working_df.frame.tolist(), [41])
        recovered.undo()
        self.assertTrue(recovered.working_df.empty)
        recovered.redo()
        self.assertEqual(recovered.working_df.frame.tolist(), [41])

    def test_existing_csv_is_not_renumbered_and_range_edit_is_replayed(self):
        self.session.base_df = pd.DataFrame([dict(frame=f, track_id=2, x=10, y=10,
                                                w=4, h=4, **{'class':'bee'}) for f in (41, 60)])
        self.session.rebuild()
        self.book.remember(60, seconds=2.36)
        self.session.add_command(EditCommand('delete', dict(track_id=2, ranges=[(60, 60)])))
        reconcile_session(self.session, self.book, self.index)
        self.assertEqual(self.session.working_df.frame.tolist(), [60])
        self.session.undo()
        self.assertEqual(self.session.working_df.frame.tolist(), [41, 60])

    def test_new_manual_bundle_points_map_without_relabelling_imported_rows(self):
        from types import SimpleNamespace
        from media.video_timeline import stamp_manual_rows, remap_manual_bundle
        self.book.remember(60, seconds=2.36)
        rows = [dict(manual_frame_in_video=55, frame_reverse_abs=55, x_px=12)]
        stamp_manual_rows(rows, self.book, 5)
        original = dict(manual_frame_in_video=55, frame_reverse_abs=55, x_px=99)
        bundle = SimpleNamespace(tracks=[pd.DataFrame([original]+rows)])
        mapped = remap_manual_bundle(bundle, self.book.mapper(self.index))
        self.assertEqual(mapped.tracks[0].manual_frame_in_video.tolist(), [55,36])
        self.assertEqual(bundle.tracks[0].manual_frame_in_video.tolist(), [55,55])
        self.assertNotIn('_picture_manual', mapped.raw_df)

    def test_local_point_undo_survives_mapping(self):
        self.book.remember(60, seconds=2.36)
        b = TrackingBuffer(self.session, 1, 'bee', 'Manual')
        b.put(60, dict(x=20, y=20, w=5, h=5), 'manual_point')
        b.put(60, dict(x=30, y=20, w=5, h=5), 'manual_point')
        mapped = b.remapped(self.book, self.book.mapper(self.index))
        self.assertEqual(mapped.rows[41]['x'], 30)
        self.assertEqual(mapped.undo(), 41)
        self.assertEqual(mapped.rows[41]['x'], 20)
        mapped.undo(redo=True)
        self.assertEqual(mapped.rows[41]['x'], 30)

    def test_redo_only_commands_are_mapped(self):
        self.point()
        self.session.undo()
        reconcile_session(self.session, self.book, self.index)
        self.session.redo()
        self.assertEqual(self.session.working_df.frame.tolist(), [41])

    def test_ambiguous_identity_never_silently_selects_one_picture(self):
        duplicate = VideoPtsIndex('', (0., .04, .08), 25., True, (0., .04, .04), (1,))
        with self.assertRaises(UnresolvedPicture):
            PictureMapper(duplicate)({'seconds': .04})
        self.assertEqual(PictureMapper(duplicate)({'ordinal': 3}), 3)

    def test_failed_reconciliation_keeps_all_commands_and_coordinates(self):
        self.point()
        self.session.commands[0].params['_picture_refs'].append((['track_id'], {'unresolved': 90}))
        before = copy.deepcopy(self.session.commands[0].params)
        with self.assertRaises(UnresolvedPicture):
            reconcile_session(self.session, self.book, self.index)
        self.assertEqual(before, self.session.commands[0].params)
        self.assertEqual(self.session.working_df.frame.tolist(), [60])

    def test_simultaneous_readers_share_one_scan(self):
        entered, release = threading.Event(), threading.Event()
        def build(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(3))
            return self.index
        with patch('media.video_pts_index._load_or_build_video_pts_index', side_effect=build) as scan:
            a = request_video_pts_index(self.path, ffprobe_path='ffprobe', nominal_fps=25)
            self.assertTrue(entered.wait(2))
            b = request_video_pts_index(self.path, ffprobe_path='ffprobe', nominal_fps=25)
            self.assertIs(a, b)
            release.set()
            self.assertIs(a.result(3), self.index)
            self.assertEqual(scan.call_count, 1)

    def test_continuous_edit_rebuilds_the_correct_local_undo_rows(self):
        s = self.session
        s.base_df = pd.DataFrame([dict(frame=f, track_id=2, x=10, y=10, w=4, h=4,
                                       **{'class':'bee'}) for f in (41, 60)])
        s.rebuild()
        self.book.remember(60, seconds=2.36)
        command = EditCommand('update_box', dict(track_id=2, ranges=[(60,60)], box={'x':55}))
        capture_picture_refs(command.params, self.book)
        empty = {'rows':pd.DataFrame(), 'manual':[], 'dirty':False}
        steps = [dict(commands=[command], before=empty, after=empty, frame=60, manual=False)]
        result = reconcile_staged_steps(s, steps, self.book, self.book.mapper(self.index))
        self.assertEqual(result[0]['frame'], 41)
        self.assertEqual(result[0]['before']['rows'].frame.tolist(), [41])
        self.assertEqual(result[0]['before']['rows'].x.tolist(), [10])
        self.assertEqual(result[0]['after']['rows'].x.tolist(), [55])
        self.assertEqual(s.frame_rows(60).x.tolist(), [10])

    def test_csv_cannot_export_unresolved_picture_numbers(self):
        self.point()
        output = Path(self.folder.name)/'annotations.sqlite'
        with self.assertRaisesRegex(RuntimeError, 'verified'):
            self.session.save_edited_as(output)
        self.assertFalse(output.exists())
        reconcile_session(self.session, self.book, self.index)
        self.session.save_edited_as(output)
        saved = load_annotations(output)[0]
        self.assertEqual(saved.frame.tolist(), [41])
        self.assertNotIn('_picture_refs', saved.columns)
        self.assertNotIn('_picture_serial', saved.columns)


if __name__ == '__main__':
    unittest.main()
