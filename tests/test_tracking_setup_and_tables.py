"""Tracking setup/retention, row schema and Selected ID navigation regressions."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QApplication, QPushButton, QLineEdit

from core.annotation_store import ResultStore, load_annotations, metadata, reader, row_video_columns
from core.reviewer_core import EditCommand, normalize_core_columns
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_models import TrackingSettings
import test_annotation_store as store_fixtures
import test_edit_interaction_followup as fixtures


class RowSchemaTests(unittest.TestCase):
    def test_video_fields_are_not_saved_but_project_link_remains(self):
        data = store_fixtures.rows().assign(Video='sample.mp4', video_path='sample.mp4', video_name='sample')
        self.assertFalse(row_video_columns(normalize_core_columns(data).columns))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'result.sqlite'
            with ResultStore(path) as store:
                store.save(data, metadata_values={'video': 'sample.mp4'})
            result, meta = load_annotations(path)
            self.assertFalse(row_video_columns(result.columns))
            self.assertEqual(meta['video'], 'sample.mp4')
            with reader(path) as db:
                self.assertFalse(row_video_columns(r[1] for r in db.execute('PRAGMA table_info(reviewed_detections)')))

    def test_incremental_save_removes_existing_video_schema_without_spurious_edits(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'old.sqlite'
            data = store_fixtures.rows()
            with ResultStore(path) as store:
                store.save(data)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('ALTER TABLE reviewed_detections ADD COLUMN Video TEXT')
                db.execute("UPDATE reviewed_detections SET Video='sample.mp4',_row_hash='old hash'")
                columns = json.loads(db.execute("SELECT value FROM metadata WHERE key='columns'").fetchone()[0])
                db.execute("UPDATE metadata SET value=? WHERE key='columns'", (json.dumps(columns+['Video']),))
            result, _ = load_annotations(path)
            self.assertNotIn('Video', result)
            with ResultStore(path) as store:
                store.save_delta(data.iloc[:0])
                store.save(data)
            self.assertNotIn('Video', metadata(path)['columns'])
            with reader(path) as db:
                self.assertFalse(row_video_columns(r[1] for r in db.execute('PRAGMA table_info(reviewed_detections)')))
                self.assertEqual(db.execute('SELECT COUNT(*) FROM manual_edits').fetchone()[0], 0)
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')


class TrackingSetupTableTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def test_xy_precede_frame_and_video_is_absent_from_both_slices(self):
        w = self.w
        w.session.working_df['Video'] = 'sample.mp4'
        w.update_ids_table()
        headers = [w.ids_tables['bee'].horizontalHeaderItem(i).text() for i in range(w.ids_tables['bee'].columnCount())]
        self.assertEqual(headers[2:5], ['x', 'y', 'frame'])
        w.update_frame_table()
        w.update_track_table()
        for table in (w.frame_table, w.track_table):
            self.assertNotIn('Video', [table.horizontalHeaderItem(i).text() for i in range(table.columnCount())])

    def test_segment_buttons_reuse_ranges_and_invalidate_after_edit(self):
        w = self.w
        w._active_track_segments_cache = None
        with patch.object(w.session, 'track_summary', wraps=w.session.track_summary) as summary, \
             patch.object(w, 'sync_video_to_frame') as seek:
            for _ in range(5):
                w.seg_first_btn.click()
                w.seg_last_btn.click()
                w.next_gap_btn.click()
            self.assertEqual(summary.call_count, 1)
            self.assertTrue(seek.called)
            w.session.add_command(EditCommand('delete', dict(track_id=1, ranges=[(4, 6)])))
            self.assertTrue(any(s['kind'] == 'gap' for s in w.active_track_segments()))
            self.assertEqual(summary.call_count, 2)

    def test_setup_cancel_does_not_create_session_or_pause_playback(self):
        w = self.w
        w.tracking_controller.panel.track_id.setText('3')
        QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
        with patch.object(w, 'prepare_for_annotation_edit') as prepare, \
             patch.object(w, 'toggle_play') as pause:
            self.assertFalse(w.tracking_controller.begin('Manual'))
            QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
            with patch.object(w, 'playback_is_running', return_value=True):
                w.tracking_controller.start_auto()
            prepare.assert_not_called()
            pause.assert_not_called()
        self.assertIsNone(w.tracking_controller.buffer)
        self.assertTrue(w.tracking_controller.panel.track_id.isEnabled())

    def test_deselection_clears_selected_tracking_id_but_keeps_explicit_id(self):
        w=self.w;ctrl=w.tracking_controller
        w.sync_tracking_selection()
        self.assertEqual(ctrl.panel.track_id.text(),'1')
        with patch.object(w,'show_frame'):
            w.clear_selection()
        self.assertEqual(ctrl.panel.track_id.text(),'')
        seen=[]
        def cancel():
            dialog=QApplication.activeModalWidget()
            seen.append(dialog.findChild(QLineEdit).text());dialog.reject()
        QTimer.singleShot(0,cancel)
        self.assertFalse(w.prompt_tracking_setup())
        self.assertEqual(seen,[''])
        ctrl.panel.track_id.setText('123')
        ctrl.panel.track_id.textEdited.emit('123')
        w.sync_tracking_selection()
        self.assertEqual(ctrl.panel.track_id.text(),'123')

    def test_selected_id_in_a_gap_supplies_nearest_box_dimensions(self):
        w, ctrl = self.w, self.w.tracking_controller
        last = w.session.track_rows(1).iloc[-1]
        w.current_frame = int(last["frame"]) + 10
        w.active_track_id = 1
        ctrl.panel.track_id.clear()
        ctrl.panel.manual_width.setValue(3)
        ctrl.panel.manual_height.setValue(3)
        w.sync_tracking_selection()
        self.assertEqual(ctrl.panel.track_id.text(), "1")
        self.assertEqual((ctrl.panel.manual_width.value(), ctrl.panel.manual_height.value()),
                         (round(float(last["w"])), round(float(last["h"]))))

    def test_tracking_finish_cancels_auto_next_without_advancing(self):
        w=self.w;ctrl=w.tracking_controller
        ctrl.panel.auto_next.setChecked(True)
        with patch.object(w,'confirm_tracking_id',return_value=3):
            self.assertTrue(ctrl.begin('Manual'))
        ctrl.buffer.put(5,dict(x=30,y=30,w=9,h=9),'manual_point')
        current=w.current_frame
        with patch.object(ctrl,'request') as request,patch.object(w,'seek_frame') as seek:
            self.assertTrue(ctrl.finish())
        request.assert_not_called();seek.assert_not_called()
        self.assertEqual(w.current_frame,current)
        self.assertEqual(ctrl.completed_track_id,3)
        w.active_track_id=None;w.selected_track_ids.clear()
        w._tracking_selection_id=3
        w.sync_tracking_selection()
        self.assertEqual(ctrl.panel.track_id.text(),'3')

    def test_setup_accept_existing_id_is_one_dialog_and_takeover_reuses_session(self):
        w = self.w
        panel = w.tracking_controller.panel
        panel.track_id.setText('1')
        failures = []

        def accept():
            try:
                dialog = QApplication.activeModalWidget()
                self.assertEqual(dialog.windowTitle(), 'Start tracking')
                self.assertTrue(any('already exists' in label.text() for label in dialog.findChildren(QLabel)))
                self.assertIsNotNone(dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Cancel))
                dialog.accept()
            except BaseException as exc:
                failures.append(exc)
                QApplication.activeModalWidget().reject()

        QTimer.singleShot(0, accept)
        with patch('ui.operations.tracking.QMessageBox.question', side_effect=AssertionError('duplicate prompt')):
            self.assertTrue(w.tracking_controller.begin('Manual'))
        if failures:
            raise failures[0]
        with patch.object(w, 'prompt_tracking_setup', side_effect=AssertionError('same session')):
            self.assertTrue(w.tracking_controller.begin('Auto'))
        w.tracking_controller.cancel()

    def test_blank_id_stays_blank_until_start_and_allocates_an_unused_identity(self):
        w, ctrl = self.w, self.w.tracking_controller
        w.active_track_id = None
        w.selected_track_ids.clear()
        ctrl.panel.track_id.clear()
        ctrl.refresh_choices()
        self.assertEqual(ctrl.panel.track_id.text(), '')
        seen = []

        def respond(accept):
            dialog = QApplication.activeModalWidget()
            seen.append(dialog.findChild(QLineEdit).text())
            button = QDialogButtonBox.Ok if accept else QDialogButtonBox.Cancel
            dialog.findChild(QDialogButtonBox).button(button).click()

        QTimer.singleShot(0, lambda: respond(False))
        self.assertFalse(ctrl.begin('Manual'))
        self.assertEqual(ctrl.panel.track_id.text(), '')
        QTimer.singleShot(0, lambda: respond(True))
        self.assertTrue(ctrl.begin('Manual'))
        self.assertEqual(seen, ['', ''])
        track_id = ctrl.buffer.track_id
        self.assertNotIn(track_id, w.session.track_index)
        ctrl.buffer.put(w.current_frame, dict(x=30, y=30, w=9, h=9), 'manual_point')
        self.assertTrue(ctrl.finish())
        ctrl.refresh_choices()
        self.assertEqual(ctrl.panel.track_id.text(), str(track_id))
        ctrl.panel.track_id.clear()
        self.assertNotEqual(w.confirm_tracking_id(), track_id)

    def test_setup_new_selects_unused_id_without_changing_panel_on_cancel(self):
        w = self.w
        w.tracking_controller.panel.track_id.setText('1')
        chosen = []

        def choose():
            dialog = QApplication.activeModalWidget()
            next(button for button in dialog.findChildren(QPushButton) if button.text() == 'New').click()
            chosen.append(dialog.findChild(QLineEdit).text())
            dialog.reject()

        QTimer.singleShot(0, choose)
        self.assertFalse(w.prompt_tracking_setup())
        self.assertEqual(chosen, [str(max(0, w.session.max_numeric_track_id) + 1)])
        self.assertNotIn(int(chosen[0]), w.session.track_index)
        self.assertEqual(w.tracking_controller.panel.track_id.text(), '1')

    def test_idle_delete_opens_only_range_popup_and_defers_session_until_apply(self):
        w, ctrl = self.w, self.w.tracking_controller
        ctrl.panel.track_id.setText('1')
        with patch.object(w, 'prompt_tracking_setup', side_effect=AssertionError('tracking setup')),\
             patch('ui.operations.tracking.QMessageBox.question', side_effect=AssertionError('existing ID prompt')):
            w.command_mode_tabs.setCurrentWidget(ctrl.panel)
            ctrl.panel.delete_range.click()
            self.assertTrue(w._tracking_delete_dialog.isVisible())
            self.assertIsNone(QApplication.activeModalWidget())
            self.assertIsNone(ctrl.buffer)
            self.assertFalse(ctrl.manual_active)
            w._tracking_delete_edit.setText('4-5')
            self.assertEqual(w.slider.extra_bands[1][0], [(4, 5)])
            w._tracking_delete_apply.click()
        self.assertEqual(ctrl.buffer.deleted, {4, 5})
        self.assertFalse(ctrl.manual_active)
        ctrl.cancel()

    def test_templates_survive_finish_cancel_and_switching_ids_but_not_video(self):
        w = self.w
        ctrl, panel = w.tracking_controller, w.tracking_controller.panel
        panel.track_id.setText('3')
        with patch.object(w, 'prompt_tracking_setup', return_value=True):
            self.assertTrue(ctrl.begin('Auto'))
            ctrl.engine = TrackingEngine(np.zeros((100, 200, 3), dtype=np.uint8), 5,
                dict(x=50, y=40, w=9, h=9), TrackingSettings())
            ctrl.template_box = dict(ctrl.engine.box)
            engine = ctrl.engine
            self.assertTrue(ctrl.finish())
            self.assertIs(ctrl.engine, engine)
            self.assertFalse(panel.edit_template.isEnabled())
            self.assertFalse(panel.recalculate_weights.isEnabled())
            with patch.object(ctrl.worker, 'submit') as submit:
                w.recalculate_tracking_weights()
                submit.assert_not_called()
            panel.track_id.setText('4')
            self.assertIsNone(ctrl.engine)
            panel.track_id.setText('3')
            self.assertIs(ctrl.engine, engine)
            self.assertTrue(ctrl.begin('Auto'))
            ctrl.cancel()
            self.assertIs(ctrl.engine, engine)
            panel.template_list.selectAll()
            w.remove_tracking_templates()
            self.assertIsNone(ctrl.engine)
            panel.track_id.setText('4')
            panel.track_id.setText('3')
            self.assertIsNone(ctrl.engine)
            w.session.video_path = Path('different.mp4')
            ctrl.sync_idle_templates()
            self.assertFalse(ctrl.template_bank)


if __name__ == '__main__':
    unittest.main()
