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
                            UnresolvedPicture, reconcile_staged_steps, capture_picture_refs,
                            has_picture_refs, session_has_picture_refs, resolve_picture_refs)


class TimelineTests(unittest.TestCase):
    def test_elapsed_time_format_and_parse(self):
        from media.video_timeline import format_video_time,parse_video_time
        for seconds,text in [(0,'00:00.000'),(.04,'00:00.040'),(62.5,'01:02.500'),(3601.234,'1:00:01.234')]:
            self.assertEqual(format_video_time(seconds),text)
            self.assertAlmostEqual(parse_video_time(text),seconds)
        self.assertEqual(format_video_time(2,show_hours=True),'0:00:02.000')
        self.assertEqual(format_video_time(62.5,milliseconds=False),'01:02')
        for invalid in ('123','-1:01','1:60','1:60:00','00:nan','00:inf','word'):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):parse_video_time(invalid)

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

    def test_ruler_observation_and_placement_follow_the_same_picture(self):
        self.book.remember(60, seconds=2.36)
        observed = dict(source_px=[20, 30], frame=60, source_observation_frame=60,
                        source_observation_pts=2040000, timestamp_source='fps_derived')
        line = dict(placement_frame=60, created_frame=60, last_edited_frame=60,
                    reference_frame=1, created_timestamp_us=2040000, raw_observations=[observed])
        params = dict(scale_calibration=dict(lines=[line]))
        capture_picture_refs(params, self.book)
        revised = resolve_picture_refs(params, self.book.mapper(self.index))['scale_calibration']['lines'][0]
        self.assertEqual(revised['reference_frame'], 1)
        for field in ('placement_frame', 'last_edited_frame', 'created_frame'):
            self.assertEqual(revised[field], 41)
        self.assertEqual(revised['created_timestamp_us'], 2360000)
        self.assertEqual(revised['raw_observations'][0]['source_observation_pts'], 2360000)

    def test_note_preserves_saved_interval_and_new_event_follows_its_picture(self):
        original = dict(type='saved', start=60, end=63)
        self.session.info_events = [original]
        self.session.rebuild()
        self.book.remember(60, seconds=2.36)
        new = dict(type='new', start=60, end=60)
        self.session.add_command(EditCommand('set_info_events', dict(events=[new, original])))
        self.book.remember(60, seconds=2.4)
        revised = dict(original, note='ID 3')
        self.session.add_command(EditCommand('set_info_events', dict(events=[new, revised],
            _event_replacements=[(original, revised)])))
        reconcile_session(self.session, self.book, self.index)
        self.assertEqual(self.session.working_info_events, [dict(new, start=41, end=41), revised])

    def test_direction_pick_keeps_saved_origin_and_remaps_both_observation_fields(self):
        origin = dict(x=20, y=30, frame=60)
        self.session.working_info_points['markers'] = dict(origin=origin)
        self.book.remember(60, seconds=2.36)
        point = dict(origin, direction_px=[45, 50], direction_observation=dict(
            source_observation_frame=60, source_observation_pts=2320000, frame=60))
        command = EditCommand('set_info_points', dict(values=dict(markers=dict(origin=point))))
        self.session.add_command(command)
        reconcile_session(self.session, self.book, self.index)
        saved = self.session.working_info_points['markers']['origin']
        self.assertEqual(saved['frame'], 60)
        obs = saved['direction_observation']
        self.assertEqual((obs['frame'], obs['source_observation_frame'], obs['source_observation_pts']), (41, 41, 2360000))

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

    def test_empty_picture_reference_markers_do_not_count_as_pending(self):
        for empty in ('', ' '):
            self.assertFalse(has_picture_refs({'_picture_refs': empty}))
        self.assertFalse(has_picture_refs({'_picture_refs': []}))
        self.assertFalse(has_picture_refs({'_picture_refs': None}))
        self.assertFalse(has_picture_refs({'_picture_refs': float('nan')}))
        self.assertFalse(has_picture_refs({'commands': [{'params': {'_picture_refs': []}}]}))
        self.assertTrue(has_picture_refs({'_picture_refs': [], 'child': {
            '_picture_refs': [(['frame'], {'unresolved': 60})]}}))
        self.assertEqual(resolve_picture_refs({'row': {'frame': 10, '_picture_refs': float('nan')}},
                                              self.book.mapper(self.index)), {'row': {'frame': 10}})
        with self.assertRaises(UnresolvedPicture):
            has_picture_refs({'_picture_refs': 'invalid'})

    def test_capture_ignores_metadata_without_frames_and_recaptures_empty_markers(self):
        metadata = {'scale_px_per_cm': 5., '_picture_refs': []}
        capture_picture_refs(metadata, self.book)
        self.assertNotIn('_picture_refs', metadata)
        params = {'_picture_refs': [], 'row': {'frame': 60, '_picture_refs': []}}
        capture_picture_refs(params, self.book)
        self.assertEqual(params['_picture_refs'], [(['row', 'frame'], {'seconds': 2.36, 'boundary': True})])

    def test_metadata_only_command_and_legacy_empty_markers_can_save(self):
        command = EditCommand('set_scale', {'scale_px_per_cm': 5.})
        self.session.add_command(command)
        self.assertNotIn('_picture_refs', command.params)
        # Older recovery/History commands can retain an empty marker after the
        # same video index has already completed.
        command.params['_picture_refs'] = []
        self.book.activate()
        self.assertFalse(session_has_picture_refs(self.session))
        output = Path(self.folder.name)/'metadata.sqlite'
        self.session.save_edited_as(output)
        self.assertTrue(output.exists())

    def test_session_reference_check_includes_redo_and_row_only_references(self):
        self.point()
        self.assertTrue(session_has_picture_refs(self.session))
        self.session.undo()
        self.assertTrue(session_has_picture_refs(self.session))
        reconcile_session(self.session, self.book, self.index)
        self.assertFalse(session_has_picture_refs(self.session))
        self.session.redo()
        self.assertFalse(session_has_picture_refs(self.session))
        self.session.working_df['_picture_refs'] = pd.Series(
            [[(['frame'], {'unresolved': 60})]], dtype=object)
        self.assertTrue(session_has_picture_refs(self.session))
        self.session.working_df.at[self.session.working_df.index[0], '_picture_refs'] = []
        self.assertFalse(session_has_picture_refs(self.session))

    def test_completed_book_still_resolves_retained_command_copies(self):
        self.point()
        old_command = copy.deepcopy(self.session.commands[0])
        reconcile_session(self.session, self.book, self.index)
        self.book.activate()
        self.session.add_command(old_command)
        self.assertTrue(session_has_picture_refs(self.session))
        output = Path(self.folder.name)/'retained-command.sqlite'
        with self.assertRaisesRegex(RuntimeError, 'verified'):
            self.session.save_edited_as(output)
        reconcile_session(self.session, self.book, self.index)
        self.assertFalse(session_has_picture_refs(self.session))
        self.session.save_edited_as(output)
        self.assertEqual(load_annotations(output)[0].frame.tolist(), [41])

    def test_completed_book_does_not_bypass_genuinely_unresolved_references(self):
        self.point()
        self.session.commands[0].params['_picture_refs'].append((['track_id'], {'unresolved': 90}))
        self.book.activate()
        before = copy.deepcopy(self.session.commands[0].params)
        with self.assertRaises(UnresolvedPicture):
            reconcile_session(self.session, self.book, self.index)
        self.assertEqual(self.session.commands[0].params, before)
        output = Path(self.folder.name)/'unresolved.sqlite'
        with self.assertRaisesRegex(RuntimeError, 'verified'):
            self.session.save_edited_as(output)
        self.assertFalse(output.exists())

    def test_tracking_removed_original_rows_with_pandas_nan_reconcile(self):
        self.session.base_df = pd.DataFrame([dict(frame=f, track_id=2, x=10, y=10,
                                                w=4, h=4, **{'class':'bee'}) for f in (20, 41)])
        self.session.rebuild()
        self.point()  # Adds _picture_refs; existing raw rows receive pandas NaN.
        self.assertTrue(pd.isna(self.session.track_rows(2).iloc[0]['_picture_refs']))
        self.book.remember(20, ordinal=20)
        buffer = TrackingBuffer(self.session, 2, 'bee', 'Manual')
        buffer.put(20, dict(x=30, y=20, w=5, h=5), 'manual_point')
        command = buffer.command()
        self.assertTrue(pd.isna(command.params['removed_rows'][0]['_picture_refs']))
        # This is the former ordinary failure: a copied pandas missing-value
        # marker was treated as a pending list and iterated during reconciliation.
        with self.assertRaises(TypeError):
            iter(command.params['removed_rows'][0]['_picture_refs'])
        self.session.add_command(command)
        reconcile_session(self.session, self.book, self.index)
        self.assertFalse(session_has_picture_refs(self.session))
        self.assertEqual(self.session.track_rows(2).frame.tolist(), [20, 41])
        self.assertEqual(self.session.track_rows(2).x.tolist(), [30, 10])
        output = Path(self.folder.name)/'nan-original.sqlite'
        self.session.save_edited_as(output)
        self.assertEqual(len(load_annotations(output)[0]), 3)

    def test_row_only_picture_refs_do_not_discard_working_rows(self):
        self.point()
        orphan = self.session.working_df.iloc[0].to_dict()
        orphan.update(_review_uid='orphan', frame=20, track_id=2)
        orphan['_picture_refs'] = [(['frame'], {'ordinal': 20})]
        self.session.working_df = pd.concat([self.session.working_df, pd.DataFrame([orphan])],
                                           ignore_index=True)
        before_df = self.session.working_df
        before = before_df.copy(deep=True)
        commands = copy.deepcopy(self.session.commands[0].params)
        with self.assertRaisesRegex(UnresolvedPicture, 'no replayable edit'):
            reconcile_session(self.session, self.book, self.index)
        self.assertIs(self.session.working_df, before_df)
        pd.testing.assert_frame_equal(self.session.working_df, before)
        self.assertEqual(self.session.commands[0].params, commands)

    def test_row_only_tuple_picture_refs_cannot_be_saved(self):
        self.session.base_df = pd.DataFrame([dict(frame=20, track_id=2, x=10, y=10,
                                                w=4, h=4, **{'class':'bee'})])
        self.session.rebuild()
        self.session.working_df['_picture_refs'] = pd.Series(
            [((['frame'], {'ordinal': 20}),)], dtype=object)
        output = Path(self.folder.name)/'row-only.sqlite'
        with self.assertRaisesRegex(UnresolvedPicture, 'no replayable edit'):
            reconcile_session(self.session, self.book, self.index)
        with self.assertRaisesRegex(RuntimeError, 'not been mapped'):
            self.session.save_edited_as(output)
        with self.assertRaisesRegex(RuntimeError, 'verified before CSV export'):
            self.session.export_legacy_csv(Path(self.folder.name)/'row-only.csv')
        self.assertFalse(output.exists())
        self.assertEqual(self.session.working_df.frame.tolist(), [20])

    def test_binding_rows_and_nested_tracking_rows_remain_replayable(self):
        self.session.base_df = pd.DataFrame([dict(frame=10, track_id=3, x=10, y=10,
                                                w=4, h=4, **{'class':'bee'})])
        self.session.rebuild()
        self.book.remember(60, seconds=2.36)
        buffer = TrackingBuffer(self.session, 1, 'bee', 'Manual')
        buffer.put(60, dict(x=20, y=20, w=5, h=5), 'manual_point')
        child = buffer.command()
        self.session.add_command(EditCommand('batch_edit', {'commands': [
            {'op': child.op, 'params': child.params}]}))
        row = dict(frame=20, track_id=2, x=30, y=30, w=5, h=5,
                   _review_uid='binding:20', **{'class':'bee'})
        capture_picture_refs(row, self.book)
        self.session.add_command(EditCommand('binding_delta', {'add_rows': [row]}))
        reconcile_session(self.session, self.book, self.index)
        self.assertFalse(session_has_picture_refs(self.session))
        self.assertEqual(sorted(self.session.working_df.frame.tolist()), [10, 20, 41])


if __name__ == '__main__':
    unittest.main()
