"""Native Scale draft, panel and SQLite regression."""
from threading import Event
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
import numpy as np

from core.annotation_store import ResultStore, metadata
from core.scale_calibration import planar_calibration_matrix
from test_annotation_store import rows
import test_geometry_audit as fixtures
from ui.scale_fit import ScaleFitOutcome


class CalibrateDraftTests(unittest.TestCase):
    setUpClass = fixtures.GeometryGuiTests.__dict__['setUpClass']
    setUp = fixtures.GeometryGuiTests.setUp
    tearDown = fixtures.GeometryGuiTests.tearDown

    def start(self):
        w = self.window
        w.session.width, w.session.height = 600, 440
        w.session.total_frames = 10
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        return w

    def wait_for(self, condition, timeout=3000):
        for _ in range(timeout // 10):
            if condition():
                return
            QTest.qWait(10)
        self.assertTrue(condition())

    def test_panel_only_edit_uses_source_pixels_and_preserves_unedited_subpixels(self):
        w = self.start()
        w.add_scale_bar_btn.click()
        self.assertEqual(w.scale_bar_combo.currentData(), 'L1')
        point = w.scale_pending_bars[0]['raw_observations'][0]
        point['source_px'][1] += .25
        w.scale_point_combo.setCurrentIndex(1)
        w.select_scale_point_from_panel(1)
        x, y, frame = w.scale_source_edits
        self.assertEqual(frame.text(), str(point['frame']))
        self.assertEqual(y.text(), str(round(point['source_px'][1])))
        w.change_scale_source_observation()
        self.assertEqual(point['source_px'][1] % 1, .25)
        x.setText('314')
        x.setModified(True)
        w.change_scale_source_observation()
        self.assertEqual(w.scale_pending_bars[0]['raw_observations'][0]['source_px'], [314., point['source_px'][1]])
        w.scale_constraint_combo.setCurrentIndex(1)
        w.select_scale_constraint()
        w.scale_constraint_edit.setText('10')
        w.scale_constraint_edit.setModified(True)
        w.apply_scale_constraint_value()
        candidate = w.scale_draft.request_now()
        self.assertEqual(candidate.state, 'accepted')
        self.assertEqual(candidate.calibration['type'], 'uniform')
        self.assertIsNotNone(w.preview_geometry())
        self.assertIsNone(getattr(w, '_geometry_review_dialog', None))
        self.assertTrue(w.apply_scale_edit())
        self.assertEqual(len(w.session.commands), 1)

    def test_multi_selection_disables_without_losing_constraints_and_undo_is_local(self):
        w = self.start()
        w.add_scale_bar()
        w.add_scale_bar()
        w.scale_selected_lines = [0, 1]
        w.refresh_scale_bar_overlay()
        self.assertTrue(w.scale_disable_btn.isEnabled())
        w.scale_disable_btn.click()
        self.assertEqual(w._excluded_scale_ids, {'L1', 'L2'})
        self.assertTrue(w.scale_enable_btn.isEnabled())
        self.assertFalse(w.scale_disable_btn.isEnabled())
        self.assertTrue(w._undo_once())
        self.assertEqual(w._excluded_scale_ids, set())
        self.assertTrue(w._redo_once())
        self.assertEqual(w._excluded_scale_ids, {'L1', 'L2'})
        self.assertEqual(len(w.session.commands), 0)
        w.cancel_scale_edit()
        self.assertIsNone(w.session.scale_calibration)

    def test_numeric_uniform_and_area_are_saved_without_refitting(self):
        w = self.window
        project = self.project_folder / 'display-scale.sqlite'
        with ResultStore(project) as store:
            store.save(rows(), metadata_values={'info_video': {'size': [500, 340], 'total_frames': 10, 'fps': 25}})
        w.load_annotation(project, metadata_override={}, auto_open_video=False)
        w.show_calibration_page(w.scale_tab_widget)
        w.begin_scale_edit()
        w.point_scale_edit.setText('23.645')
        w.scale_text_edited('23.645')
        w.scale_draft_options.update(area_policy='manual', roi='21, 34, 480, 309')
        w.scale_evidence_changed()
        result = w.scale_draft.request_now()
        self.assertEqual(result.state, 'accepted')
        self.assertIn('2D complete', w.scale_need_label.text())
        self.assertIn('Uniform', w.scale_model_combo.displayText('Auto'))
        with patch('ui.scale_draft.evaluate_scale_draft', side_effect=AssertionError('Apply refitted')):
            self.assertTrue(w.apply_scale_edit())
        saved = self.project_folder / 'scale-copy.sqlite'
        w.session.save_edited_as(saved)
        cal = metadata(saved)['scale_calibration']
        self.assertEqual(cal['scale_editor'], dict(mode='auto', area='manual'))
        self.assertEqual(cal['measurement_roi_px'][0], [21., 34.])
        np.testing.assert_allclose(planar_calibration_matrix(cal), np.diag([1/23.645, 1/23.645, 1]))
        w.load_annotation(saved, metadata_override={}, auto_open_video=False)
        w.begin_scale_edit()
        self.assertEqual(w.scale_model_combo.currentData(), 'auto')
        self.assertEqual(w.scale_area_combo.currentData(), 'manual')
        w.cancel_scale_edit()

    def test_draw_area_cancel_and_success_preserve_the_selected_rectangle(self):
        w = self.start()
        w.resize(1150, 760)
        w.show()
        w.show_frame(1, frame_override=np.zeros((440, 600, 3), dtype=np.uint8))
        self.app.processEvents()
        before = dict(w.scale_draft_options)
        w.scale_draw_btn.click()
        QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
        self.assertFalse(w.scale_draw_btn.isChecked())
        self.assertEqual(w.scale_draft_options, before)
        w.scale_draw_btn.click()
        first = QPointF(w.canvas.video_to_widget_float(40, 45)).toPoint()
        last = QPointF(w.canvas.video_to_widget_float(380, 310)).toPoint()
        QTest.mousePress(w.canvas, Qt.MouseButton.LeftButton, pos=first)
        QTest.mouseMove(w.canvas, last)
        QTest.mouseRelease(w.canvas, Qt.MouseButton.LeftButton, pos=last)
        self.assertEqual(w.scale_area_combo.currentData(), 'manual')
        before = w.scale_draft_options['roi']
        np.testing.assert_allclose([float(v) for v in before.split(',')], [40, 45, 380, 310], atol=3)
        w.canvas.zoom_at(2., first)
        self.assertEqual(w.scale_draft_options['roi'], before)
        w.show_calibration_page(w.camera_tab_widget)
        self.assertFalse(w.canvas.scale_bar_edit_enabled)
        self.assertTrue(w.scale_edit_active)
        w.cancel_scale_edit()

    def test_simple_grid_refreshes_while_dragging_and_apply_waits_for_release(self):
        w = self.start()
        w.add_scale_bar()
        bar = w.scale_pending_bars[0]
        bar['lengths_cm'] = [{'segment': 0, 'cm': 10.}]
        w.scale_evidence_changed()
        original = w.scale_draft.request_now().calibration['mean']
        x, y = bar['points'][0]
        w.begin_scale_point_drag(0, 0, x, y)
        count = len(w.scale_draft.timings)
        for offset in range(1, 11):
            w.move_scale_point_drag(0, 0, x + offset, y)
        self.assertEqual(len(w.scale_draft.timings), count)
        self.wait_for(lambda: w.scale_draft.result is not None)
        fresh = w.scale_draft.result
        self.assertEqual(len(w.scale_draft.timings), count + 1)
        self.assertNotEqual(fresh.calibration['mean'], original)
        self.assertEqual(w.preview_geometry()['calibration'], fresh.calibration)
        self.assertFalse(w.apply_point_scale_btn.isEnabled())
        w.finish_scale_point_drag(0, 0, x+10, y)
        self.wait_for(lambda: w.apply_point_scale_btn.isEnabled())
        self.assertTrue(w._undo_once())
        self.assertEqual(w.scale_pending_bars[0]['points'][0], [x, y])
        w.cancel_scale_edit()

    def test_late_worker_result_is_dropped_and_review_closes_without_cancelling(self):
        w = self.start()
        started, release = Event(), Event()

        def delayed(inputs):
            if inputs.mode == 'homography':
                started.set()
                release.wait(2.)
                return ScaleFitOutcome(dict(type='uniform', mean=99.), dict(status='accepted'), 'accepted')
            return ScaleFitOutcome(dict(type='uniform', mean=16.), dict(status='accepted'), 'accepted')

        with patch('ui.scale_draft.evaluate_scale_draft', side_effect=delayed):
            w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData('homography'))
            w.scale_draft.request_now()
            self.wait_for(started.is_set)
            dialog = w.open_geometry_review()
            dialog.reject()
            self.assertTrue(w.scale_edit_active)
            w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData('auto'))
            w.point_scale_edit.setText('16')
            w.scale_text_edited('16')
            self.assertFalse(w.apply_scale_edit())
            release.set()
            self.wait_for(lambda: not w.scale_draft.pending)
            self.assertEqual(w.scale_draft.result.calibration['mean'], 16.)
            self.assertTrue(any(background and not current for _, _, background, current in w.scale_draft.timings))
        w.cancel_scale_edit()
