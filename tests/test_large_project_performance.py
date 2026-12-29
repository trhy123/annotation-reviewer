"""Prevent full-project work from returning to navigation and selection paths."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from PySide6.QtCore import Qt

from core.annotation_store import ResultStore, annotation_file_summary, load_annotations
from core.reviewer_core import EditCommand, V5AnnotationSession
from rendering.trail_overlay_store import TrailOverlayStore, _catmull_rom
from ui.tables import apply_configured_table_sort
import test_edit_interaction_followup as fixtures


def rows():
    return pd.DataFrame([
        dict(frame=f, track_id=tid, **{'class': cls}, detected=1, confidence=90,
             x=f, y=20, w=5, h=6, _review_uid=f'{tid}:{f}:{i}')
        for i, (f, tid, cls) in enumerate(((1, 1, 'bee'), (2, 1, 'bee'), (2, 2, 'hornet')))
    ])


class LargeProjectCoreTests(unittest.TestCase):

    def test_interpolation_creates_shared_anchor_once(self):
        s = V5AnnotationSession()
        s.base_df = rows()
        s.rebuild()
        anchors = [dict(frame=f, x=float(f), y=20., w=5., h=6.) for f in (2, 4, 6)]
        s.add_command(EditCommand('interpolate', dict(track_id=1, anchors=anchors,
            include_anchor_frames=True, gap_ranges=[(3, 5)])))
        frames = s.working_df.loc[s.working_df.track_id == 1, 'frame']
        self.assertEqual(sorted(frames), [1, 2, 3, 4, 5])

    def test_interpolation_restores_deleted_gap_without_reviving_duplicates(self):
        s=V5AnnotationSession()
        s.base_df=pd.DataFrame([dict(frame=f,track_id=212,x=float(f),y=20.,w=10.,h=12.,analysis_keep=keep,**{'class':'bee'})
                               for f,keep in ((739,1),(740,0),(740,0),(741,1))])
        s.rebuild()
        command=EditCommand('interpolate',dict(track_id=212,anchors=[
            dict(frame=739,x=10.,y=20.,w=10.,h=12.),dict(frame=741,x=14.,y=24.,w=14.,h=16.)],
            gap_ranges=[(740,740)],override_existing=False))
        s.add_command(command)
        row=s.frame_rows(740,drawable_only=True)
        self.assertEqual(len(row),1);self.assertEqual(row.iloc[0].x,12.)
        self.assertEqual(len(s.working_df),4)
        s.undo();self.assertTrue(s.frame_rows(740,drawable_only=True).empty)
        s.redo();self.assertEqual(len(s.frame_rows(740,drawable_only=True)),1)
        s.add_command(command);self.assertEqual(len(s.frame_rows(740,drawable_only=True)),1)

    def test_actual_ranges_bound_huge_and_disjoint_requests_without_expansion(self):
        from core.reviewer_core import actual_frame_ranges
        self.assertEqual(actual_frame_ranges([(10002,10**40)],[10002,10004,10354]),([(10002,10354)],3))
        self.assertEqual(actual_frame_ranges([(1,5),(4,8),(20,10**30)],[2,5,8,24]),([(2,8),(24,24)],4))
        self.assertEqual(actual_frame_ranges([(99999,10**30)],[1,10]),([],0))
        s=V5AnnotationSession();s.base_df=rows();s.rebuild()
        self.assertEqual(s._frames_from_ranges([(99999,10**30)]),set())

    def test_geometry_history_replay_matches_original_on_local_tracks(self):
        from core.reviewer_core import AnnotationSession
        data=pd.DataFrame([dict(frame=f,track_id=tid,x=f*10.,y=20.,w=5.,h=6.,
            _review_uid=f'{tid}:{f}',source='interpolated' if f in (2,3,4) else 'detected',
            **{'class':'bee'}) for tid in range(1,21) for f in range(1,6)])
        fast=V5AnnotationSession();fast.base_df=data;fast.rebuild()
        slow=AnnotationSession();slow.base_df=data;slow.rebuild()
        cmd=EditCommand('change_position',dict(commands=[
            dict(op='update_box',params=dict(track_id=1,ranges=[(3,3)],box=dict(x=80.,y=30.))),
            dict(op='update_box',params=dict(track_id=1,ranges=[(4,4)],box=dict(x=85.,y=35.)))]))
        expected=slow._apply_command(slow.working_df,cmd)
        sizes=[];original=AnnotationSession._affected_mask
        def checked(session,frame,command):
            sizes.append(len(frame));return original(session,frame,command)
        with patch.object(AnnotationSession,'_affected_mask',new=checked):
            actual=fast._apply_command(fast.working_df,cmd)
        pd.testing.assert_frame_equal(actual,expected)
        self.assertEqual(sizes,[5,5])

    def test_structural_history_batches_match_original_rows_order_and_metadata(self):
        from core.reviewer_core import AnnotationSession
        data=pd.DataFrame([dict(frame=f,track_id=tid,x=f*10.,y=20.,w=5.,h=6.,
            _review_uid=f'{tid}:{f}',source='detected',_bind_derived=tid==2,
            _bind_source_uid=f'bound:{tid}',raw_track_id=tid,
            **{'class':'bee' if tid%2 else 'hornet'})
            for tid in range(1,11) for f in range(1,6)])
        anchor=lambda f:dict(frame=f,x=f*11.,y=30.,w=5.,h=6.)
        batches=[
            [dict(op='add',params=dict(track_id=2,ranges=[(6,6)],box=dict(x=60.,y=30.,w=5.,h=6.))),
             dict(op='update_box',params=dict(track_id=2,ranges=[(6,6)],box=dict(x=65.))),
             dict(op='add',params=dict(track_id=99,ranges=[(7,8)],box=dict(x=70.,y=30.,w=5.,h=6.)))],
            [dict(op='delete',params=dict(track_id=3,ranges=[(1,2)])),
             dict(op='merge',params=dict(source_id=3,target_id=2,ranges=[(3,5)])),
             dict(op='interpolate',params=dict(track_id=2,anchors=[anchor(4),anchor(7)],
                 override_existing=True,include_anchor_frames=True))],
            [dict(op='delete',params=dict(track_id=1,ranges=[(1,5)])),
             dict(op='add',params=dict(track_id=99,ranges=[(7,7)],box=dict(x=70.,y=30.,w=5.,h=6.)))],
        ]
        for children in batches:
            with self.subTest(operations=[c['op'] for c in children]):
                fast=V5AnnotationSession();fast.base_df=data;fast.rebuild()
                slow=AnnotationSession();slow.base_df=data;slow.rebuild()
                cmd=EditCommand('batch_edit',dict(commands=children))
                expected=slow._apply_command(slow.working_df,cmd)
                actual=fast._apply_command(fast.working_df,cmd)
                pd.testing.assert_frame_equal(actual,expected)

    def test_metadata_stays_in_session_and_save_not_dataframe_views(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'source.sqlite'
            config = {'many_parameters': [{'value': list(range(100))}] * 100}
            with ResultStore(path) as store:
                store.save(rows(), metadata_values={'postprocess_config': config})
            data, meta = load_annotations(path)
            self.assertEqual(meta['postprocess_config'], config)
            self.assertEqual(data.attrs['annotation_metadata'], {'raw_source_id': None})
            self.assertNotIn('postprocess_config', data.iloc[:1].attrs['annotation_metadata'])
            session = V5AnnotationSession()
            with patch.object(session, 'rebuild_indexes', wraps=session.rebuild_indexes) as indexes:
                session.load_annotation(path)
            self.assertEqual(indexes.call_count, 1)
            self.assertEqual(session.metadata['postprocess_config'], config)
            saved = Path(folder)/'saved.sqlite'
            session.save_edited_as(saved)
            self.assertEqual(load_annotations(saved)[1]['postprocess_config'], config)

    def test_long_id_edit_undo_reuses_row_indexes_and_only_stores_changed_columns(self):
        session = V5AnnotationSession()
        total = 2300
        data = pd.DataFrame(dict(frame=range(1, total + 1), track_id=12,
                                 x=10., y=20., w=5., h=6., bee_count=1,
                                 is_first_frame=0, is_last_frame=0, **{'class': 'bee'}))
        session.base_df = data.assign(**{f'aux_{i}': i for i in range(50)})
        session.rebuild()
        before = session.working_df.copy()
        old_indexes = (session.frame_index, session.uid_index)
        with patch.object(session, 'rebuild', side_effect=AssertionError('History replay')), \
             patch.object(session, 'rebuild_indexes', side_effect=AssertionError('Whole-table index rebuild')), \
             patch.object(session, '_recompute_frame_counts', side_effect=AssertionError('Class count recomputed')):
            session.add_command(EditCommand('set_id', {'track_id': 12, 'new_id': 555, 'ranges': [(100, total)]}))
            self.assertEqual(len(session.track_index[555]), total - 99)
            self.assertEqual(session.track_rows(12).iloc[-1]['is_last_frame'], 1)
            session.undo()
            pd.testing.assert_frame_equal(session.working_df, before)
            session.redo()
        self.assertIs(session.frame_index, old_indexes[0])
        self.assertIs(session.uid_index, old_indexes[1])
        self.assertEqual(session.track_frames(555), list(range(100, total + 1)))

    def test_tracking_append_recomputes_locally_without_replaying_history(self):
        from tracking.tracking_models import TrackingBuffer

        session = V5AnnotationSession()
        session.base_df = rows().assign(bee_count=0, hornet_count=0, is_last_frame=0)
        session.rebuild()
        buffer = TrackingBuffer(session, 1, 'bee', 'Auto')
        box = dict(x=30., y=40., w=5., h=6.)
        command = buffer.command({2: buffer.position_row(2, box, 'auto'),
                                  3: buffer.position_row(3, box, 'auto')})
        with patch.object(session, 'rebuild', side_effect=AssertionError('History replay')):
            session.add_command(command)
        self.assertEqual(session.track_frames(1), [1, 2, 3])
        tracked = session.track_rows(1)
        self.assertEqual(tracked['x'].tolist(), [1., 30., 30.])
        self.assertEqual(tracked['bee_count'].tolist(), [1, 1, 1])
        self.assertEqual(tracked['is_last_frame'].tolist(), [0, 0, 1])
        session.undo()
        self.assertEqual(session.track_frames(1), [1, 2])
        session.redo()
        self.assertEqual(session.track_frames(1), [1, 2, 3])

    def test_index_arrays_preserve_sparse_labels_rounding_and_uid_rules(self):
        session = V5AnnotationSession()
        session.working_df = pd.DataFrame(dict(
            frame=[2, 1.6, np.nan, 4, 4], track_id=[10, 10.2, 20, np.nan, 20],
            _review_uid=['a', '', 'dup', None, 'dup']), index=[4, 9, 13, 20, 31])
        session.rebuild_indexes()
        self.assertEqual(session.frame_index[2].tolist(), [4, 9])
        self.assertEqual(session.frame_index[4].tolist(), [20, 31])
        # Frame positions round, but a fractional identity must not alias ID 10.
        self.assertEqual(session.track_index[10].tolist(), [4])
        self.assertEqual(set(session.track_index), {10, 20})
        self.assertEqual(session.track_index[20].tolist(), [13, 31])
        self.assertEqual(session.uid_index, {'a': 4, 'dup': 31})
        self.assertEqual(session.max_numeric_track_id, 20)

    def test_confirmation_preview_does_not_copy_or_mutate_project(self):
        session = V5AnnotationSession()
        session.base_df = rows()
        session.rebuild()
        before = session.working_df.copy()
        with patch.object(session.working_df, 'copy', side_effect=AssertionError('whole table copied')):
            text = session.preview_command(EditCommand('delete', {'track_id': 1, 'ranges': [(1, 2)]}))
        self.assertIn('2 row(s)', text)
        pd.testing.assert_frame_equal(session.working_df, before)

    def test_file_summary_reads_saved_rows_and_matches_csv(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'source.sqlite'
            data = rows()
            data.loc[1, 'analysis_keep'] = 0
            with ResultStore(path) as store:
                store.save(data)
            csv = path.with_suffix('.csv')
            data.to_csv(csv, index=False)
            expected = dict(frames=2, rows=3, ids=2, bee_ids=1, hornet_ids=1)
            with patch('core.annotation_store.load_annotations', side_effect=AssertionError('full load')):
                self.assertEqual(annotation_file_summary(path), expected)
                self.assertEqual(annotation_file_summary(csv), expected)

    def test_empty_event_table_is_consistent_with_compact_metadata(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'source.sqlite'
            with ResultStore(path) as store:
                store.save(rows())
            data, meta = load_annotations(path)
            self.assertNotIn('info_events', meta)
            self.assertNotIn('info_events', data)
            with ResultStore(path) as store:
                store.save(rows(), metadata_values={'info_events': []})
            data, meta = load_annotations(path)
            self.assertEqual(meta['info_events'], [])
            self.assertEqual(data.info_events.iloc[0], '[]')


class LargeProjectUiTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def test_ids_selection_reuses_items_and_respects_current_sort(self):
        w = self.w
        w.update_ids_table()
        table = w.ids_bee_table
        table._review_sort_section = 1
        table._review_sort_order = Qt.SortOrder.DescendingOrder
        apply_configured_table_sort(table)
        selected = table._ids_items_by_track[2]
        w.selected_track_ids = {2}
        with patch.object(w, 'populate_ids_section', side_effect=AssertionError('table rebuilt')):
            w.update_ids_table()
        self.assertIs(table._ids_items_by_track[2], selected)
        self.assertEqual([i.row() for i in table.selectionModel().selectedRows()], [selected.row()])

    def test_ids_summary_counts_unique_frames_and_interpolations(self):
        w = self.w
        data = rows()
        data.loc[1, 'source'] = 'interpolated'
        duplicate = data.iloc[[1]].copy()
        duplicate['_review_uid'] = 'duplicate'
        data = pd.concat([data, duplicate], ignore_index=True)
        data['raw_track_id'] = [9, 9, 12, 9]
        data['manual_track_name'] = ['bee-a', 'bee-a', '', 'bee-a']
        w.session.base_df = data
        w.session.rebuild()
        w.update_ids_table()
        row = next(r for r in w._ids_summary_rows['bee'] if r['_track_id'] == 1)
        self.assertEqual((row['Frames'], row['Interpolated frames']), (2, 1))
        self.assertEqual((row['frame'], row['raw_track_id'], row['manual_track_name']), ('1-2', '9', 'bee-a'))
        self.assertEqual(w._ids_summary_bucket_counts['bee'], 3)

    def test_ids_edit_and_filter_changes_invalidate_and_preview_can_replace_items(self):
        w = self.w
        w.update_ids_table()
        w.session.add_command(EditCommand('class', {'track_id': 1, 'ranges': [(1, 10)], 'class': 'hornet'}))
        w.update_ids_table()
        self.assertIn(1, w.ids_hornet_table._ids_items_by_track)
        w._filter_revision = getattr(w, '_filter_revision', 0) + 1
        with patch.object(w, 'populate_ids_section', wraps=w.populate_ids_section) as populate:
            w.update_ids_table()
        self.assertEqual(populate.call_count, 3)
        lab = SimpleNamespace(active=lambda: True)
        with patch.object(w.inference_ui, 'lab', lab), \
             patch('ui.preview_tables.update_ids', side_effect=lambda *_: w.ids_hornet_table.setRowCount(0)):
            w.update_ids_table()
        w.update_ids_table()
        self.assertIn(1, w.ids_hornet_table._ids_items_by_track)
        w.selected_track_ids = {1}
        w.update_ids_table()

    def test_info_reuses_small_selection_detail_and_bounds_large_selection_work(self):
        w = self.w
        w.selected_track_ids = {1, 2}
        with patch.object(w.session, 'track_summary', wraps=w.session.track_summary) as summary:
            w.update_selected_info()
            first = w.id_info.toPlainText()
            for frame in (6, 7, 8):
                w.current_frame = frame
                w.update_selected_info()
            self.assertEqual(summary.call_count, 2)
        self.assertIn('ID: 001', first)
        self.assertIn('ID: 002', first)
        w.selected_track_ids = set(range(1, 1001))
        with patch.object(w.session, 'track_summary', side_effect=AssertionError('large selection summarized per ID')):
            w.update_selected_info()
        self.assertIn('Selected IDs: 1000', w.id_info.toPlainText())
        w.selected_track_ids = {1}
        w.update_selected_info()
        self.assertIn('ID: 001', w.id_info.toPlainText())

    def test_bulk_selection_frames_match_per_id_queries_with_duplicates_missing_and_keep(self):
        w = self.w
        records = [dict(frame=f, track_id=tid, **{'class': 'bee'}, x=f, y=10, w=5, h=5,
                        analysis_keep=int(f != 3 or tid % 2 == 0))
                   for tid in range(1,31) for f in (1,2,2,3,4+tid%2)]
        w.session.base_df = pd.DataFrame(records)
        w.session.rebuild()
        for ids in (set(range(1,31)), set(range(1,32))):
            w.selected_track_ids = ids
            for kept_only in (True,False):
                sets = [set(w.session.track_frames(tid,kept_only=kept_only)) for tid in ids]
                expected = (frozenset(set.union(*sets)),frozenset(set.intersection(*sets)))
                with patch.object(w.session,'track_frames',side_effect=AssertionError('per-ID query')):
                    result = w._selected_auto_frame_data(kept_only=kept_only)
                    self.assertEqual(result,expected)
                    self.assertIs(w._selected_auto_frame_data(kept_only=kept_only),result)
        w.session.working_df = pd.DataFrame()
        self.assertEqual(w._selected_auto_frame_data(kept_only=False),(frozenset(),frozenset()))

    def test_large_selection_resolves_current_object_once_instead_of_per_missing_id(self):
        w = self.w
        w.session.base_df = pd.DataFrame([
            dict(frame=5,track_id=tid,x=tid,y=20,w=5,h=5,**{'class':'bee'})
            for tid in (1000,1001)])
        w.session.rebuild()
        w.selected_track_ids = set(range(1,1002))
        w.active_track_id = 1
        w.active_uid = None
        with patch.object(w,'row_for_track_frame',wraps=w.row_for_track_frame) as lookup:
            row = w.current_active_row()
        self.assertEqual(row.track_id,1000)
        self.assertEqual(lookup.call_count,1)
        w.active_track_id = 1
        w.active_uid = None
        with patch.object(w,'row_for_track_frame',wraps=w.row_for_track_frame) as lookup:
            self.assertEqual(w.selection_indicator_target_for_frame(5),(1000.,20.))
        self.assertEqual(lookup.call_count,1)

    def test_selected_frame_uids_use_column_arrays_without_building_each_row(self):
        w = self.w
        data = pd.DataFrame(dict(track_id=['2', 3.2, None, 4], _review_uid=['a', 'b', 'missing', 'c']))
        w.selected_track_ids = {2, 3}
        with patch.object(w.session, 'frame_rows', return_value=data), \
                patch.object(data, 'iterrows', side_effect=AssertionError('row-by-row selection')):
            self.assertEqual(w.selected_uids_for_frame(5), {'a', 'b'})

    def test_mixed_color_button_stops_at_first_different_color(self):
        w = self.w
        w.selected_track_ids = set(range(1,1001))
        w.id_color_overrides.clear()
        with patch('ui.data.display.track_color',side_effect=lambda tid:(0,0,tid%256)) as color:
            w.update_id_color_button()
        self.assertEqual(color.call_count,2)
        self.assertEqual(w.change_id_color_btn.text(),'1000 ID colors')

    def test_raster_renderer_does_not_compile_unused_retained_layers(self):
        w = self.w
        with patch.object(w,'opengl_overlay_requested',return_value=False), \
             patch.object(w,'trail_overlay_requested',return_value=False), \
             patch.object(w.overlay_snapshot_executor,'submit') as submit:
            w.schedule_overlay_snapshot_rebuild('raster test',force=True)
        submit.assert_not_called()
        with patch.object(w,'opengl_overlay_requested',return_value=False), \
             patch.object(w,'trail_overlay_requested',return_value=True), \
             patch.object(w.overlay_snapshot_executor,'submit') as submit:
            w.schedule_overlay_snapshot_rebuild('raster trails',force=True,layers=['trail'])
            submit.assert_called_once()
        with patch.object(w,'opengl_overlay_requested',return_value=True), \
             patch.object(w.overlay_snapshot_executor,'submit') as submit:
            w.schedule_overlay_snapshot_rebuild('OpenGL test',force=True,layers=['auto'])
        self.assertTrue(submit.called)

    def test_file_panel_is_lazy_and_counts_saved_file_not_pending_edits(self):
        w = self.w
        path = Path(w.settings.fileName()).parent/'source.sqlite'
        with ResultStore(path) as store:
            store.save(rows())
        w.session.annotation_path = path
        w.session.working_df['import_source_csv'] = str(path)
        with patch('core.annotation_import.source_entries', side_effect=AssertionError('hidden panel scanned')):
            w.update_file_panel()
        w.command_mode_tabs.setCurrentWidget(w.file_tab_widget)
        from PySide6.QtTest import QTest
        import time
        def wait_for_summary():
            deadline = time.monotonic() + 5
            while getattr(w, '_file_annotation_summary_job', None) is not None and time.monotonic() < deadline:
                QTest.qWait(10)
            self.assertIsNone(getattr(w, '_file_annotation_summary_job', None))
        wait_for_summary()
        self.assertIn('3 rows', w.file_annotation_info_label.text())
        w.session.add_command(EditCommand('delete', {'track_id': 2, 'ranges': [(1, 10)]}))
        with patch('core.annotation_store.annotation_file_summary', side_effect=AssertionError('unchanged file reread')):
            w.update_file_panel()
        self.assertIn('3 rows', w.file_annotation_info_label.text())
        with ResultStore(path) as store:
            store.save(rows().iloc[:1])
        w.update_file_panel()
        wait_for_summary()
        self.assertIn('1 rows', w.file_annotation_info_label.text())

    def test_gui_load_does_not_rebuild_for_an_empty_event_table(self):
        w = self.w
        path = Path(w.settings.fileName()).parent/'source.sqlite'
        with ResultStore(path) as store:
            store.save(rows())
        w.session.dirty = False
        rebuild=type(w.session).rebuild_indexes
        with patch.object(w, 'schedule_overlay_snapshot_rebuild'), \
             patch.object(w, 'read_video_frame', return_value=None), \
             patch.object(w, 'configured_boutlist_path', return_value=None), \
             patch.object(w, 'find_bout_metadata_for_annotation', return_value={}), \
             patch.object(type(w.session),'rebuild_indexes',autospec=True,side_effect=rebuild) as indexes:
            w.load_annotation(path, auto_open_video=False)
        self.assertEqual(indexes.call_count, 1)

    def test_paused_box_layer_is_reused_and_invalidates_on_view_or_overlay_changes(self):
        from PySide6.QtGui import QImage, QPainter
        canvas = self.w.canvas
        canvas.resize(720, 420)
        canvas.set_frame_bgr(np.zeros((100, 200, 3), np.uint8))
        items = [dict(x=60, y=30, w=20, h=20, track_id=2, _review_uid='box', **{'class': 'bee'})]
        canvas.set_overlay(items, selected_uids={'box'})
        def render(*, cached=True, dpr=1):
            image = QImage(canvas.width()*dpr, canvas.height()*dpr, QImage.Format.Format_ARGB32_Premultiplied)
            image.setDevicePixelRatio(dpr)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            try:
                canvas._update_rects()
                if cached:
                    canvas.draw_vector_annotations(painter)
                else:
                    canvas.draw_vector_boxes(painter)
            finally:
                painter.end()
            return image
        with patch.object(canvas, 'draw_vector_boxes', wraps=canvas.draw_vector_boxes) as boxes, \
                patch.object(canvas, 'draw_vector_trails') as trails, \
                patch.object(canvas, 'draw_manual_points'):
            first = render()
            canvas.set_pending_box(dict(x=100, y=60, w=20, h=20))
            self.assertEqual(render(), first)
            self.assertEqual(boxes.call_count, 1)
            self.assertEqual(trails.call_count, 2)
            for dpr in (1, 2):
                with self.subTest(dpr=dpr):
                    self.assertEqual(render(dpr=dpr), render(cached=False, dpr=dpr))
            before = boxes.call_count
            canvas.zoom = 1.5
            render()
            self.assertEqual(boxes.call_count, before+1)
            canvas.set_overlay([dict(items[0], x=100)], selected_uids={'box'})
            changed = render()
            self.assertEqual(boxes.call_count, before+2)
            self.assertNotEqual(changed, first)
            self.assertEqual(changed, render(cached=False))
            canvas.set_overlay([])
            self.assertIsNone(canvas._vector_box_cache)

    def test_camera_reads_first_motion_row_and_first_keyframe_row_separately(self):
        w = self.w
        data = rows()
        data['camera_motion_dx'] = [1, 2, 90]
        data['camera_motion_dy'] = [3, 4, 90]
        data['camera_motion_keyframe'] = [0, 0, 1]
        data['camera_anchor1_x'] = [np.nan, np.nan, 10]
        data['camera_anchor1_y'] = [np.nan, np.nan, 20]
        w.session.working_df = data
        with patch.object(w, 'recompute_camera_motion_from_keyframes'):
            w.load_camera_motion_from_working_df()
        self.assertEqual(w.camera_motion_by_frame[2]['dx'], 2)
        self.assertEqual(w.camera_motion_by_frame[2]['dy'], 4)
        self.assertEqual(w.camera_motion_keyframes[2][0], (10, 20))


class BatchedTrailCurveTests(unittest.TestCase):
    @staticmethod
    def reference(group):
        if len(group) < 3:
            return group.copy()
        chunks = []
        for index in range(len(group)-1):
            p0, p1, p2, p3 = group[[max(0,index-1), index, index+1, min(len(group)-1,index+2)]]
            steps = max(3, min(10, int(abs(float(p2[0]-p1[0])))))
            t = np.arange(steps,dtype=np.float32)/float(steps)
            t2, t3 = t*t, t*t*t
            xy = [0.5*(2*p1[c]+(-p0[c]+p2[c])*t+(2*p0[c]-5*p1[c]+4*p2[c]-p3[c])*t2
                       +(-p0[c]+3*p1[c]-3*p2[c]+p3[c])*t3) for c in (1,2)]
            chunks.append(np.column_stack((p1[0]+(p2[0]-p1[0])*t,*xy)))
        return np.concatenate([*chunks,group[-1:]])

    def test_batched_curve_preserves_samples_variable_gaps_and_chunk_boundaries(self):
        rng = np.random.default_rng(42)
        for count in (2, 3, 43, 16400):
            frames = np.cumsum(rng.choice([1,2,3,7,14],size=count)).astype(np.float32)
            group = np.column_stack((frames,rng.normal(100,20,(count,2)))).astype(np.float32)
            with self.subTest(count=count):
                result = _catmull_rom(group)
                np.testing.assert_allclose(result,self.reference(group),rtol=1e-6,atol=1e-5)
                self.assertTrue(result.flags.c_contiguous)

    def test_group_array_compilation_preserves_duplicates_keep_and_gaps(self):
        data = rows()
        data.loc[1,'analysis_keep'] = 0
        data['analysis_keep'] = data['analysis_keep'].fillna(1)
        extra = rows().iloc[[0]].copy()
        extra['x'] = 100
        extra['analysis_keep'] = 1
        data = pd.concat([data,extra],ignore_index=True)
        snapshot = TrailOverlayStore.compile_sources(data, {}, revision=4)
        self.assertEqual(set(snapshot.automatic),{1,2})
        self.assertEqual(snapshot.automatic[1].first_frame,1)
        self.assertEqual(snapshot.automatic[1].last_frame,1)
        self.assertEqual(snapshot.automatic[1].raw_segments.shape,(0,4))
        self.assertEqual(snapshot.revision,4)


if __name__ == '__main__':
    unittest.main()
