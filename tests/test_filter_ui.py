import os
from concurrent.futures import Future
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest,QSignalSpy
from PySide6.QtWidgets import QApplication, QMessageBox
from core.annotation_filter import MOTION_FIELDS, STAT_FIELDS
from core.reviewer_core import EditCommand
from app.config import DEFAULT_COMMAND_PANEL_HEIGHT
from matching.manual_track_matching import ManualTrackBundle, ManualAlignment, manual_points_by_frame
import test_settings_roundtrip


class FilterGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        scope = test_settings_roundtrip.SettingsRoundtripTests.window(self,Path(folder.name)/'settings.ini')
        self.w = scope.__enter__()
        self.addCleanup(scope.__exit__,None,None,None)
        w = self.w
        w._recovery_enabled = False
        w.session.set_video_info('filter.mp4',fps=25,total_frames=100,width=200,height=100)
        rows = [dict(frame=f,track_id=tid,x=f*5,y=tid*20,w=5,h=5,
                source='drop_interp' if (tid,f) in ((1,2),(2,3)) else 'detected',
                custom_note='bad' if (tid,f)==(1,2) else 'ok', **{'class':'bee'})
                for tid in (1,2) for f in range(1,11)]
        rows.append(dict(rows[1],source='detected',custom_note='ok'))
        w.session.base_df = pd.DataFrame(rows)
        w.session.rebuild()
        w.current_frame = 2
        w.selected_track_ids = {1}
        w.active_track_id = 1
        w.refresh_filter_fields()

    def condition(self,field,op,value='',value2='',*,ids=False):
        editor = self.w.filter_ids_editor if ids else self.w.filter_rows_editor
        editor.tree.setCurrentItem(None)
        item = editor.add_condition()
        item.field.setCurrentIndex(item.field.findData(field))
        self.assertEqual(item.field.currentData(),field)
        item.operator.setCurrentText(op)
        item.value.setText(str(value))
        item.value2.setText(str(value2))
        return item

    def wait_result(self):
        end = time.monotonic()+5
        while time.monotonic()<end:
            self.app.processEvents()
            if self.w.filter_controller.result is not None:
                return self.w.filter_controller.result
            QTest.qWait(5)
        self.fail(self.w.filter_status.text())

    def apply(self):
        self.w.apply_filter_query()
        return self.wait_result()

    def manual(self):
        track = pd.DataFrame([dict(manual_track_name='M1',manual_frame_in_video=f,point_order=f-1,
            x_px=f*5,y_px=10,manual_detection_class='bee',manual_track_role='bee_manual',
            manual_input_interpolated=0,custom_note='bad' if f==2 else 'ok') for f in range(1,6)])
        w = self.w
        w.manual_bundle = ManualTrackBundle(Path('manual.trk'),track.copy(),[track],ManualAlignment(),
                                            pd.DataFrame(),pd.DataFrame(),{})
        w.manual_points_by_frame = manual_points_by_frame([track],w.current_manual_alignment())
        w.refresh_filter_fields()

    def test_tab_and_all_actual_columns_and_metrics_are_available(self):
        w = self.w
        labels = [w.command_mode_tabs.tabText(i) for i in range(w.command_mode_tabs.count())]
        self.assertEqual(labels[:6], ['Edit', 'Calibrate', 'Tracking', 'Inference', 'Match', 'Filter'])
        self.assertEqual(w.command_mode_tabs.maximumHeight(),DEFAULT_COMMAND_PANEL_HEIGHT)
        self.assertIn('custom_note',w.filter_rows_editor.fields)
        self.assertTrue(set(MOTION_FIELDS)<=set(w.filter_rows_editor.fields))
        self.assertTrue(set(STAT_FIELDS)<=set(w.filter_ids_editor.fields))

    def test_preview_original_tables_and_id_counts_distinct_frames(self):
        w = self.w
        self.condition('source','equals','drop_interp')
        result = self.apply()
        self.assertEqual(len(result.records),2)
        w.tabs.setCurrentWidget(w.current_frame_splitter)
        w.update_frame_table()
        self.assertEqual(w.frame_table.rowCount(),1)
        w.update_ids_table()
        table = w.ids_tables['bee']
        headers = [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
        self.assertIn('Frames',headers)
        for row in range(table.rowCount()):
            self.assertEqual(table.item(row,headers.index('Frames')).data(Qt.ItemDataRole.DisplayRole),1)
            self.assertEqual(table.item(row,headers.index('Interpolated frames')).data(Qt.ItemDataRole.DisplayRole),1)
        w.update_track_table()
        frames = [item.data(Qt.ItemDataRole.UserRole+2) for item in w.track_table.findItems('2',Qt.MatchFlag.MatchExactly)]
        self.assertIn(2,frames)
        w.clear_filter_query()
        w.update_frame_table()
        self.assertEqual(w.frame_table.rowCount(),3)

    def test_id_statistics_follow_row_query_and_cannot_mix_frames(self):
        self.condition('source','equals','drop_interp')
        self.condition('frame','equals',3)
        self.condition('@frames','>=',1,ids=True)
        result = self.apply()
        self.assertEqual(result.records['track_id'].tolist(),[2])

    def test_current_frame_and_selected_scope_are_frozen(self):
        w = self.w
        w.filter_scope.setCurrentText('Current frame')
        self.assertEqual(set(self.apply().records['frame']),{2})
        w.current_frame = 8
        self.assertEqual(w.filter_controller.query['frame'],2)
        w.filter_scope.setCurrentText('Selected IDs')
        self.assertEqual(set(self.apply().records.track_id),{1})
        w.selected_track_ids = {2}
        self.assertEqual(w.filter_controller.query['identities'],['ID 1'])

    def test_exact_delete_does_not_expand_id_times_range_or_duplicates(self):
        w = self.w
        self.condition('source','equals','drop_interp')
        result = self.apply()
        target = set(result.records['_filter_uid'])
        w.filter_use_btn.click()
        w.id_edit.setText('1,2')
        w.range_edit.setText('2-3')
        with patch('ui.operations.filter.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):
            w.command_delete()
        self.assertEqual(len(w.session.working_df),19)
        self.assertFalse(set(w.session.working_df['_review_uid']) & target)
        self.assertEqual(len(w.session.working_df[(w.session.working_df.track_id==1)&(w.session.working_df.frame==2)]),1)
        self.assertEqual(len(w.session.commands),1)
        w._undo_once()
        self.assertEqual(len(w.session.working_df),21)
        w._redo_once()
        self.assertEqual(len(w.session.working_df),19)

    def test_manual_custom_fields_and_mixed_edit_have_one_undo(self):
        self.manual()
        w = self.w
        self.condition('custom_note','equals','bad')
        self.assertEqual(len(self.apply().records),2)
        w.filter_use_btn.click()
        with patch('ui.operations.filter.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):
            w.apply_filter_edit('class',class_name='hornet')
        self.assertEqual(w.session.working_df.loc[w.session.working_df.custom_note.eq('bad'),'class'].tolist(),['hornet'])
        self.assertEqual(w.manual_bundle.tracks[0].loc[1,'manual_detection_class'],'hornet')
        w.update_history_table()
        self.assertEqual(w.history_table.rowCount(),1)
        w._undo_once()
        self.assertEqual(w.manual_bundle.tracks[0].loc[1,'manual_detection_class'],'bee')
        self.assertEqual(w.session.working_df.loc[w.session.working_df.custom_note.eq('bad'),'class'].tolist(),['bee'])
        w._redo_once()
        self.assertEqual(w.manual_bundle.tracks[0].loc[1,'manual_detection_class'],'hornet')

    def test_manual_preview_uses_stable_point_identity(self):
        self.manual()
        w = self.w
        w.filter_source.setCurrentText('Manual points')
        self.condition('custom_note','equals','bad')
        self.apply()
        w.update_frame_table()
        self.assertEqual(w.frame_table.rowCount(),0)
        self.assertEqual(w.manual_frame_table.rowCount(),1)

    def test_scope_release_and_unsupported_edits_cannot_broaden_targets(self):
        w = self.w
        self.condition('frame','equals',2)
        self.apply()
        w.filter_use_btn.click()
        self.assertFalse(w.prepare_for_annotation_edit())
        self.assertFalse(w.confirm_and_apply(EditCommand('merge',dict(source_id=1,target_id=2)),confirm=False))
        w.tracking_controller.curve_preview = object()
        try:
            self.assertFalse(w.tracking_controller.apply_curve())
        finally:
            w.tracking_controller.curve_preview = None
        self.assertEqual(len(w.session.commands),0)
        w.id_text_edited()
        self.assertIsNone(w.filter_edit_rows)
        w.filter_use_btn.click()
        w.select_filter_ids()
        self.assertIsNone(w.filter_edit_rows)
        self.assertEqual(w.selected_track_ids,{1,2})

    def test_metric_cache_reused_for_new_predicate_and_playback(self):
        w = self.w
        item = self.condition('@speed','>',0)
        self.apply()
        cached = w.filter_controller.worker.metrics
        item.value.setText('50')
        self.apply()
        self.assertIs(w.filter_controller.worker.metrics,cached)
        generation = w.filter_controller.generation
        for frame in range(3,9):
            w.current_frame = frame
            w.update_frame_table()
        self.assertEqual(w.filter_controller.generation,generation)
        self.assertIs(w.filter_controller.worker.metrics,cached)

    def test_frame_projection_uses_prebuilt_uid_and_metric_lookup(self):
        w = self.w
        self.condition('@speed','>',0)
        result = self.apply()
        records = result.records
        result.records = object()  # No per-frame scans of the complete query result.
        try:
            for frame in (4,5,6):
                rows = w.filter_rows_for_view(w.session.frame_rows(frame,drawable_only=False))
                self.assertEqual(len(rows),2)
                self.assertIn('@speed',rows)
        finally:
            result.records = records

    def test_old_generation_and_document_result_rejected(self):
        w = self.w
        result = self.apply()
        generation = w.filter_controller.generation
        w.clear_filter_query()
        w.filter_controller.accept(generation,result)
        self.assertIsNone(w.filter_controller.result)
        self.apply()
        w.filter_use_btn.click()
        w.filter_controller.reset_document()
        self.assertIsNone(w.filter_edit_rows)
        self.assertIsNone(w.filter_controller.query)

    def test_nested_condition_editor_enabled_state(self):
        w = self.w
        editor = w.filter_rows_editor
        group = editor.add_group()
        group.mode.setCurrentText('Any')
        item = editor.add_condition()
        item.field.setCurrentIndex(item.field.findData('frame'))
        item.value.setText('3')
        self.assertEqual(set(self.apply().records.frame),{3})
        group.setCheckState(0,Qt.CheckState.Unchecked)
        self.assertEqual(len(self.apply().records),21)

    def test_ids_count_cache_survives_selection_and_numeric_sort(self):
        w = self.w
        w.update_ids_table()
        cached = w._ids_summary_rows
        w.selected_track_ids = {2}
        with patch.object(w,'compact_values_text',side_effect=AssertionError('recomputed statistics')):
            w.update_ids_table()
        self.assertIs(w._ids_summary_rows,cached)
        rows = w.ids_tables['bee']
        headers = [rows.horizontalHeaderItem(c).text() for c in range(rows.columnCount())]
        self.assertEqual(rows.item(0,headers.index('Frames')).data(Qt.ItemDataRole.DisplayRole),10)
        self.assertEqual(rows.item(0,headers.index('Interpolated frames')).data(Qt.ItemDataRole.DisplayRole),1)

    def test_inplace_coordinates_invalidate_snapshot_without_navigation_rebuild(self):
        w = self.w
        self.condition('x','>',100)
        self.assertEqual(len(self.apply().records),0)
        navigation = w.session.navigation_revision
        w.session.working_df.loc[w.session.working_df.index[0],'x'] = 150
        self.assertEqual(w.session.navigation_revision,navigation)
        w.filter_controller.invalidate()
        self.assertEqual(len(self.wait_result().records),1)

    def test_no_video_fps_is_not_required_for_column_query(self):
        self.w.session.fps = np.float64('nan')
        self.condition('source','equals','drop_interp')
        self.assertEqual(len(self.apply().records),2)

    def test_camera_measurements_require_model_and_disable_invalidates_result(self):
        w = self.w
        w.camera_motion_enable_check.setChecked(True)
        w.filter_metric_options['coordinates'] = 'Camera'
        self.condition('@speed','>',0)
        w.apply_filter_query()
        self.assertIn('anchor observations',w.filter_status.text())
        self.assertIsNone(w.filter_controller.result)
        w.camera_motion_keyframes = {1:[(10,20)],10:[(10,20)]}
        with patch.object(w,'camera_motion_matrix_for_frame',return_value=np.eye(3)):
            self.apply()
        w.camera_motion_enable_check.setChecked(False)
        self.assertIsNone(w.filter_controller.result)

    def test_manual_only_edit_marks_dirty_and_restores_once(self):
        self.manual()
        w = self.w
        w.session.dirty = False
        w.filter_source.setCurrentText('Manual points')
        self.condition('custom_note','equals','bad')
        self.apply()
        w.filter_use_btn.click()
        with patch('ui.operations.filter.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):
            w.command_delete()
        self.assertTrue(w.session.dirty)
        self.assertEqual(len(w.manual_bundle.tracks[0]),4)
        self.assertEqual(len(w.session.commands),1)
        self.assertEqual(w.session.commands[0].params['target_uids'],[])
        w._undo_once()
        self.assertEqual(len(w.manual_bundle.tracks[0]),5)
        self.assertFalse(w.session.dirty)

    def test_overlay_completion_after_close_does_not_emit_to_window(self):
        w = self.w
        ready,failed = QSignalSpy(w.overlaySnapshotLayerReady),QSignalSpy(w.overlaySnapshotLayerFailed)
        for fail in (False,True):
            future = Future()
            with patch.object(w,'opengl_overlay_requested',return_value=True), \
                 patch.object(w.overlay_snapshot_executor,'submit',return_value=future):
                w.schedule_overlay_snapshot_rebuild('close-test',force=True,layers=['auto'])
            w._closing = True
            try:
                if fail:
                    future.set_exception(RuntimeError('late failure'))
                else:
                    future.set_result(object())
            finally:
                w._closing = False
        self.assertEqual(ready.count(),0)
        self.assertEqual(failed.count(),0)


if __name__ == '__main__':
    unittest.main()
