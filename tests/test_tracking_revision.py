import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QLineEdit, QSpinBox, QDoubleSpinBox, QGroupBox
from PySide6.QtTest import QTest

import test_settings_roundtrip
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_geometry import drag_box
from tracking.tracking_models import TrackingSettings


class TrackingRevisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)
        folder = self.enterContext(TemporaryDirectory())
        self.window = self.enterContext(test_settings_roundtrip.SettingsRoundtripTests.window(self, Path(folder) / 'settings.ini'))
        self.window._recovery_enabled = False
        self.window.session.set_video_info("test.avi", fps=25, total_frames=100, width=180, height=140)
        self.ctrl = self.window.tracking_controller
        self.panel = self.ctrl.panel
        self.window.command_mode_tabs.setCurrentWidget(self.panel)
        self.panel.auto_next.setChecked(False)
        self.canvas = self.window.canvas
        self.canvas.resize(720, 560)
        self.canvas.set_frame_bgr(np.zeros((280, 360, 3), np.uint8))

    def tearDown(self):
        self.window.idle_layer_cache_check.blockSignals(True)
        self.window.idle_layer_cache_check.setChecked(False)
        self.ctrl.cancel()
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()

    def existing_track(self):
        self.window.session.base_df = pd.DataFrame([dict(frame=1, track_id=100123,
            **{"class": "bee"}, x=40., y=50., w=9., h=9., detected=1, confidence=.9)])
        self.window.session.rebuild()
        self.panel.track_id.setText("100123")

    def mouse(self, kind, source):
        position = self.window.tracking_input.point(*source)
        event = SimpleNamespace(type=lambda: kind, position=lambda: QPointF(position), button=lambda: Qt.MouseButton.LeftButton,
                                modifiers=lambda: Qt.KeyboardModifier.NoModifier)
        return self.window.tracking_input.eventFilter(self.canvas, event)

    def test_plain_id_accepts_large_values_and_new_uses_actual_maximum(self):
        self.assertIsInstance(self.panel.track_id, QLineEdit)
        self.panel.track_id.setText("987654")
        self.assertEqual(self.window.confirm_tracking_id(), 987654)
        self.existing_track()
        self.ctrl.new_id()
        self.assertEqual(self.panel.track_id.text(), "100124")

    def test_collision_no_clears_field_without_creating_session(self):
        self.existing_track()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as dialog:
            self.panel.manual_start.click()
        dialog.assert_called_once()
        self.assertEqual(self.panel.track_id.text(), "")
        self.assertIsNone(self.ctrl.buffer)
        self.assertFalse(self.panel.manual_start.isChecked())
        self.assertEqual(self.window.session.frame_rows(1).iloc[0]["x"], 40)

    def test_collision_yes_replaces_overlap_and_undo_restores(self):
        self.existing_track()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes) as dialog:
            self.assertEqual(self.window.confirm_tracking_id(), 100123)
            self.ctrl.start_manual()
        dialog.assert_called_once()
        self.ctrl.manual_point(70, 80)
        with patch.object(self.window, "after_model_changed"):
            self.ctrl.finish()
        self.assertEqual(len(self.window.session.working_df), 1)
        self.assertEqual(self.window.session.frame_rows(1).iloc[0]["x"], 70)
        self.window.session.undo()
        self.assertEqual(self.window.session.frame_rows(1).iloc[0]["x"], 40)

    def test_manual_and_auto_buttons_reflect_state(self):
        self.panel.manual_start.click()
        self.assertTrue(self.panel.manual_start.isChecked())
        self.panel.manual_start.click()
        self.assertFalse(self.panel.manual_start.isChecked())
        self.mouse(QEvent.Type.MouseButtonPress, (40, 50))
        self.assertFalse(self.ctrl.buffer.rows)
        self.ctrl.cancel()
        self.ctrl.arm_keyframe()
        self.ctrl.armed = False
        self.ctrl.template_ready = True
        self.ctrl.engine = TrackingEngine(np.random.default_rng(4).integers(0,255,(140,180,3),dtype=np.uint8), 1, dict(x=40,y=50,w=9,h=9), TrackingSettings())
        self.panel.auto_start.click()
        self.assertTrue(self.ctrl.running)
        self.assertTrue(self.panel.auto_start.isChecked())
        self.assertEqual(self.panel.auto_start.text(), "Pause")
        self.panel.auto_start.click()
        self.assertFalse(self.ctrl.running)
        self.assertFalse(self.panel.auto_start.isChecked())
        self.assertEqual(self.panel.auto_start.text(), "Resume")

    def test_timeline_press_immediately_pauses_and_rejects_late_result(self):
        self.ctrl.arm_keyframe()
        self.ctrl.armed = False
        self.ctrl.template_ready = True
        self.ctrl.start_auto()
        generation = self.ctrl.generation
        self.window.begin_timeline_seek()
        self.assertFalse(self.ctrl.running)
        self.assertGreater(self.ctrl.generation, generation)
        self.assertIsNotNone(self.ctrl.buffer)
        self.ctrl.accept(dict(generation=generation))
        self.assertFalse(self.ctrl.buffer.rows)
        self.assertEqual(self.window.current_frame, 1)

    def test_cursor_to_follow_keeps_selected_mode(self):
        self.panel.search_mode.setCurrentText("Cursor")
        self.assertTrue(self.panel.guided.isChecked())
        self.panel.search_mode.setCurrentText("Follow")
        self.assertFalse(self.panel.guided.isChecked())
        self.assertEqual(self.panel.search_mode.currentText(), "Follow")

    def test_expanded_padding_records_the_original_outside_point(self):
        self.canvas.set_coordinate_transform(np.array([[1., 0., 80.], [0., 1., 50.], [0., 0., 1.]]))
        self.ctrl.start_manual()
        self.mouse(QEvent.Type.MouseButtonPress, (-30, -20))
        self.assertAlmostEqual(self.ctrl.buffer.rows[1]["x"], -30, delta=.6)
        self.assertAlmostEqual(self.ctrl.buffer.rows[1]["y"], -20, delta=.6)
        self.mouse(QEvent.Type.MouseButtonPress, (40, 50))
        self.assertAlmostEqual(self.ctrl.buffer.rows[1]["x"], 40, delta=.6)
        self.assertAlmostEqual(self.ctrl.buffer.rows[1]["y"], 50, delta=.6)

    def test_expanded_rotation_scale_and_pan_map_click_back_to_source(self):
        angle = .25
        matrix = np.array([[1.2*np.cos(angle), -1.2*np.sin(angle), 70.],
                           [1.2*np.sin(angle), 1.2*np.cos(angle), 30.], [0., 0., 1.]])
        self.canvas.set_coordinate_transform(matrix)
        self.canvas.zoom = 1.3
        self.canvas.pan = QPoint(12, -8)
        self.ctrl.start_manual()
        point = self.window.tracking_input.point(64, 62)
        QTest.mouseClick(self.canvas, Qt.MouseButton.LeftButton, pos=point)
        self.assertAlmostEqual(self.ctrl.buffer.rows[1]["x"], 64, delta=1)
        self.assertAlmostEqual(self.ctrl.buffer.rows[1]["y"], 62, delta=1)

    def test_visual_template_corner_drag_recaptures_original_frame(self):
        self.canvas.set_coordinate_transform(np.array([[1.1, -.2, 60.], [.2, 1.1, 25.], [0., 0., 1.]]))
        self.ctrl.arm_keyframe()
        self.ctrl.armed = False
        self.ctrl.template_box = dict(x=70., y=65., w=20., h=20.)
        self.panel.edit_template.setEnabled(True)
        self.panel.edit_template.setChecked(True)
        with patch.object(self.ctrl, "request") as request:
            self.mouse(QEvent.Type.MouseButtonPress, (80, 75))
            self.assertIsNotNone(self.window.tracking_input.drag)
            self.mouse(QEvent.Type.MouseMove, (95, 85))
            self.mouse(QEvent.Type.MouseButtonRelease, (95, 85))
        self.assertEqual(request.call_args.args, ("keyframe", 1))
        box = request.call_args.kwargs["box"]
        self.assertAlmostEqual(box["w"], 35, delta=1)
        self.assertAlmostEqual(box["h"], 30, delta=1)
        self.assertAlmostEqual(box["x"] - box["w"]/2, 60, delta=1)

    def test_search_visual_region_controls_matcher_center_and_size(self):
        self.ctrl.arm_keyframe()
        self.ctrl.armed = False
        self.ctrl.template_box = dict(x=70., y=60., w=20., h=20.)
        self.ctrl.search_offset = (15., -3.)
        self.ctrl.fixed_search_center = (85., 57.)
        self.ctrl.set_search_box(dict(x=95., y=77., w=50., h=40.))
        self.assertEqual(self.ctrl.search_offset, (15., -3.))
        self.assertEqual((self.ctrl.template_area_box()['x'], self.ctrl.template_area_box()['y']), (80., 80.))
        settings = self.ctrl.settings()
        self.assertEqual((settings.search_width, settings.search_height), (50, 40))
        image = np.random.default_rng(3).integers(0, 255, (140, 180, 3), dtype=np.uint8)
        engine = TrackingEngine(image, 1, self.ctrl.template_box, settings)
        self.assertEqual(engine.search_center(2), (95., 77.))
        self.panel.search_mode.setCurrentText("Fixed")
        engine.settings = self.ctrl.settings()
        self.assertEqual(engine.search_center(20), (95., 77.))

    def test_wh_geometry_keeps_center_at_edges(self):
        box = drag_box(dict(x=5., y=5., w=6., h=6.), "br", (8, 8), (30, 30), "WH", 180, 140)
        self.assertEqual((box["x"], box["y"], box["w"], box["h"]), (5., 5., 50., 50.))

    def test_trail_toggle_uses_display_style_and_retains_selection_after_commit(self):
        self.window.trail_before_check.setChecked(False)
        self.ctrl.start_manual()
        for frame in range(1, 7):
            self.window.current_frame = frame
            self.ctrl.manual_point(20 + frame, 30)
        self.assertEqual(self.window.tracking_trails(), [])
        self.panel.show_trail.setChecked(True)
        self.assertTrue(self.window.trail_before_check.isChecked())
        self.window.before_trail_frames_all_check.setChecked(False)
        self.window.before_trail_simple_check.setChecked(False)
        self.window.before_trail_frames_spin.setValue(2)
        self.window.before_start_alpha_spin.setValue(123)
        self.window.before_end_alpha_spin.setValue(123)
        self.window.before_start_width_spin.setValue(2)
        self.window.before_end_width_spin.setValue(2)
        trails = self.window.tracking_trails()
        self.assertTrue(trails)
        for t in trails:
            for suffix in ("", "_end"):
                self.assertAlmostEqual(t["alpha" + suffix], 123, delta=1e-5)
                self.assertEqual(t["thickness" + suffix], 2)
        self.assertTrue(all(t["points"][-1][0] >= 24 for t in trails))
        track_id = self.ctrl.buffer.track_id
        self.assertNotIn(track_id, self.window.trail_ids_for_mode("before"))
        with patch.object(self.window, "after_model_changed"):
            self.ctrl.finish()
        self.assertIn(track_id, self.window.selected_track_ids)
        self.assertIn(track_id, self.window.trail_ids_for_mode("before"))
        self.window.trail_before_check.setChecked(False)
        self.assertFalse(self.panel.show_trail.isChecked())

    def test_ui_uses_three_tabs_no_group_frames_or_spin_arrows(self):
        self.assertEqual([self.panel.subtabs.tabText(i) for i in range(4)], ["Track Motion", "Templates", "Weights", "Advanced"])
        self.assertEqual(self.panel.findChildren(QGroupBox), [])
        self.assertEqual(self.panel.findChildren(QSpinBox), [])
        self.assertEqual(self.panel.findChildren(QDoubleSpinBox), [])
        self.assertEqual(self.panel.keyframe.text(), "Add Template")
        self.assertIn("click", self.panel.keyframe.toolTip().lower())

    def test_wheel_cannot_change_numeric_or_combo_value(self):
        for widget in (self.panel.manual_width, self.panel.threshold, self.panel.class_name, self.panel.search_mode):
            before = widget.text() if isinstance(widget, QLineEdit) else widget.currentText()
            event = QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(0, 0), QPoint(0, -120),
                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
            self.app.sendEvent(widget, event)
            after = widget.text() if isinstance(widget, QLineEdit) else widget.currentText()
            self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
