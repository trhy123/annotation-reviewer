import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import copy
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

import test_tracking_interactive as fixtures
from test_tracking_pose import pattern, scene
from ui.window import MainWindow


class TrackingMotionTests(unittest.TestCase):
    setUpClass = classmethod(lambda cls: setattr(cls, "app", QApplication.instance() or QApplication([])))
    setUp = fixtures.TrackingInteractiveTests.setUp
    tearDown = fixtures.TrackingInteractiveTests.tearDown
    mouse = fixtures.TrackingInteractiveTests.mouse
    result = fixtures.TrackingInteractiveTests.result

    def key(self, key, modifiers, release=False, repeat=False, widget=None):
        event = QKeyEvent(QEvent.Type.KeyRelease if release else QEvent.Type.KeyPress, key, modifiers, "", repeat)
        self.app.sendEvent(widget or self.window.canvas, event)

    def test_modifiers_in_text_editor_do_not_switch_page_or_arm(self):
        self.window.command_mode_tabs.setCurrentWidget(self.window.edit_tab_widget)
        self.key(Qt.Key.Key_Shift, Qt.KeyboardModifier.AltModifier, widget=self.window.id_edit)
        self.assertIs(self.window.command_mode_tabs.currentWidget(), self.window.edit_tab_widget)
        self.assertEqual(self.panel.subtabs.currentIndex(), 0)
        self.assertFalse(self.ctrl.armed)
        self.assertFalse(self.ctrl.running)
        self.assertFalse(self.ctrl.manual_active)

    def test_modifier_orders_and_key_repeat_alone_have_no_effect(self):
        for key, modifier in ((Qt.Key.Key_Shift, Qt.KeyboardModifier.AltModifier),
                              (Qt.Key.Key_Alt, Qt.KeyboardModifier.ShiftModifier)):
            self.key(key, modifier)
            self.assertFalse(self.ctrl.armed)
            self.key(key, modifier, repeat=True)
            self.assertFalse(self.ctrl.armed)
            self.key(key, modifier, release=True)
        self.assertFalse(self.ctrl.running)

    def test_shortcut_leaves_templates_subtab_and_pauses_auto(self):
        self.panel.subtabs.setCurrentIndex(1)
        self.ctrl.running = True
        generation = self.ctrl.generation
        with patch.object(self.ctrl.worker,'submit'):
            self.mouse(QEvent.Type.MouseButtonPress,70,60,Qt.KeyboardModifier.AltModifier|Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(self.panel.subtabs.tabText(self.panel.subtabs.currentIndex()), "Track Motion")
        self.assertGreater(self.ctrl.generation, generation)
        self.assertFalse(self.ctrl.armed)
        self.assertFalse(self.ctrl.running)

    def test_ctrl_modifier_does_not_arm_template_shortcut(self):
        self.key(Qt.Key.Key_Shift, Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ControlModifier)
        self.assertFalse(self.ctrl.armed)

    def test_closed_window_unregisters_application_shortcut_filter(self):
        self.ctrl.cancel()
        self.window.session.dirty = False
        self.window.close()
        with patch.object(self.window, "select_tracking_template") as select:
            self.key(Qt.Key.Key_Shift, Qt.KeyboardModifier.AltModifier)
        select.assert_not_called()

    def test_alt_shift_click_captures_template_without_manual_takeover_or_autostart(self):
        with patch.object(self.ctrl.worker, "submit") as submit:
            self.mouse(QEvent.Type.MouseButtonPress, 70, 60,
                       Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier)
        request = submit.call_args.args[0]
        self.assertEqual(request["action"], "keyframe")
        self.assertAlmostEqual(request["box"]["x"], 70, delta=.3)
        self.assertFalse(self.ctrl.running)
        self.assertFalse(self.ctrl.manual_active)
        self.assertFalse(self.ctrl.buffer.rows)

    def test_button_then_unmodified_click_captures_template_without_autostart(self):
        self.panel.keyframe.click()
        with patch.object(self.ctrl.worker, "submit") as submit:
            self.mouse(QEvent.Type.MouseButtonPress, 70, 60)
        request = submit.call_args.args[0]
        result = dict(request, image=scene(pattern()), engine=copy.deepcopy(self.ctrl.engine),
                      box=dict(x=70, y=60, w=19, h=19))
        with patch.object(self.ctrl, "display"), patch.object(self.ctrl, "tick") as tick:
            self.ctrl.accept(result)
        self.assertEqual(request["action"], "keyframe")
        self.assertTrue(self.ctrl.template_ready)
        self.assertFalse(self.ctrl.running)
        tick.assert_not_called()

    def test_xywh_drag_has_move_and_resize_without_mode_combo(self):
        self.assertFalse(hasattr(self.panel, "resize_mode"))
        box = self.ctrl.template_box
        interaction = self.window.tracking_input
        self.assertEqual(interaction.hit_handle(box, interaction.point(box["x"], box["y"]), (box["x"], box["y"])), "move")
        self.assertIsNotNone(interaction.hit_handle(box, interaction.point(box["x"]-box["w"]/2, box["y"]-box["h"]/2), None))

    def test_running_and_manual_takeover_allow_template_and_search_resizing(self):
        for button, kind in ((self.panel.edit_template, 'template'), (self.panel.edit_search, 'search')):
            self.ctrl.running = self.ctrl.manual_active = True
            self.window.update_tracking_controls()
            self.assertTrue(button.isEnabled())
            button.click()
            self.assertFalse(self.ctrl.running)
            self.assertFalse(self.ctrl.manual_active)
            box = self.ctrl.template_box if kind == 'template' else self.ctrl.search_box()
            x, y = box['x']+box['w']/2, box['y']+box['h']/2
            with patch.object(self.ctrl.worker, 'submit') as submit:
                self.mouse(QEvent.MouseButtonPress, x, y)
                self.mouse(QEvent.MouseMove, x+8, y+6)
                self.mouse(QEvent.MouseButtonRelease, x+8, y+6)
            if kind == 'template':
                request = submit.call_args.args[0]
                self.assertEqual(request['action'], 'keyframe')
                self.assertGreater(request['box']['w'], box['w'])
            else:
                self.assertGreater(self.ctrl.search_size[0], box['w'])
            self.assertIsNotNone(self.ctrl.buffer)
            self.assertEqual(len(self.ctrl.engine.templates), 1)
            button.setChecked(False)

    def test_layout_contract_keeps_global_height_and_user_tab_names(self):
        from app.config import DEFAULT_COMMAND_PANEL_HEIGHT
        self.assertEqual(self.window.command_mode_tabs.maximumHeight(), DEFAULT_COMMAND_PANEL_HEIGHT)
        self.assertEqual(self.window.edit_tabs.maximumHeight(), 160)
        self.assertEqual(self.window.match_subtabs.maximumHeight(), 160)
        self.assertEqual(self.window.command_mode_tabs.tabText(self.window.command_mode_tabs.indexOf(self.panel)), "Tracking")
        self.assertEqual(self.panel.keyframe.text(), "Add Template")
        grid = self.panel.subtabs.widget(0).layout()
        self.assertEqual(grid.getItemPosition(grid.indexOf(self.panel.mark_offset)), (0, 7, 1, 2))
        self.assertEqual(grid.rowCount(), 4)
        self.assertEqual(grid.getItemPosition(grid.indexOf(self.panel.delete_range)),(3,7,1,2))
        self.ctrl.cancel()
        for button in (self.panel.cancel, self.panel.finish, self.panel.auto_start):
            reference = QPushButton(button.text())
            self.assertGreaterEqual(button.width(), button.fontMetrics().horizontalAdvance(button.text()) + 8)
            self.assertEqual(button.height(), reference.sizeHint().height())

    def test_relative_template_position_follows_search_guidance_and_correction(self):
        self.panel.search_mode.setCurrentText('Follow')
        self.ctrl.search_offset = (12., -6.)
        old_engine = self.ctrl.engine
        self.ctrl.set_search_box(dict(x=120., y=80., w=90., h=90.))
        self.assertEqual((old_engine.box['x'], old_engine.box['y']), (90., 70.))
        self.assertEqual(self.ctrl.search_offset, (12., -6.))
        self.assertEqual((self.ctrl.template_area_box()['x'], self.ctrl.template_area_box()['y']), (108., 86.))
        self.assertFalse(self.ctrl.buffer.rows)
        self.panel.edit_search.setChecked(True)
        before = self.ctrl.engine
        self.mouse(QEvent.MouseButtonPress, 120, 80)
        self.mouse(QEvent.MouseMove, 130, 85)
        self.window.tracking_input.cancel_drag()
        self.assertIs(self.ctrl.engine, before)
        self.assertEqual(self.ctrl.search_box()['x'], 120.)
        self.panel.edit_search.setChecked(False)
        self.panel.guided.setChecked(True)
        self.ctrl.cursor = (60., 50.)
        self.assertEqual((self.ctrl.search_box()['x'], self.ctrl.template_area_box()['x']), (72., 60.))
        self.ctrl.quick_correct(70, 60)
        self.assertEqual(self.ctrl.search_offset, (12., -6.))
        self.panel.edit_template.setChecked(True)
        previous = self.ctrl.search_box()
        box = dict(self.ctrl.template_box, x=self.ctrl.engine.box['x']-5)
        with patch.object(self.ctrl.worker, 'submit') as submit:
            self.ctrl.set_keyframe(box)
        self.assertEqual(self.ctrl.search_offset, (17., -6.))
        self.assertEqual(self.ctrl.search_box(), previous)
        self.assertEqual(submit.call_args.args[0]['settings'].search_offset, (17., -6.))

    def reverse_at(self, frame=8):
        self.window.current_frame = frame
        self.ctrl.engine.correct_position(90, 70, frame)
        self.panel.reverse.setChecked(True)

    def test_reverse_requests_previous_frame_and_stops_at_first(self):
        self.reverse_at()
        with patch.object(self.ctrl.worker, "submit") as submit:
            self.ctrl.start_auto()
            self.assertEqual(submit.call_args.args[0]["frame"], 7)
            self.ctrl.pause()
            self.window.current_frame = 1
            submit.reset_mock()
            self.ctrl.start_auto()
            submit.assert_not_called()
            self.assertFalse(self.ctrl.running)
            self.assertIn("Start of video", self.panel.status.text())

    def test_reverse_collision_pauses_then_requires_explicit_overwrite(self):
        self.reverse_at()
        self.ctrl.buffer.put(7, dict(x=50, y=60, w=9, h=9), "manual_point")
        with patch.object(self.ctrl.worker, "submit") as submit:
            self.ctrl.start_auto()
            self.assertEqual(self.ctrl.blocked_frame, 7)
            submit.assert_not_called()
            with patch.object(self.window, "confirm_tracking_overwrite", return_value=False) as ask:
                self.ctrl.start_auto()
            ask.assert_called_once_with(7)
            submit.assert_not_called()
            self.panel.overwrite.setChecked(True)
            with patch.object(self.window, "confirm_tracking_overwrite") as ask:
                self.ctrl.start_auto()
            ask.assert_not_called()
            self.assertEqual(submit.call_args.args[0]["frame"], 7)

    def test_direction_switch_discards_late_result_and_preserves_points(self):
        self.ctrl.buffer.put(1, dict(x=50, y=60, w=9, h=9), "manual_point")
        result = self.result()
        self.ctrl.running = True
        self.ctrl.blocked_frame = 2
        self.ctrl.pending_result = result
        self.panel.reverse.setChecked(True)
        self.ctrl.accept(result)
        self.assertFalse(self.ctrl.running)
        self.assertIsNone(self.ctrl.pending_result)
        self.assertIsNone(self.ctrl.blocked_frame)
        self.assertEqual(set(self.ctrl.buffer.rows), {1})

    def test_reverse_manual_takeover_keeps_fixed_size_and_autonext(self):
        self.reverse_at()
        self.panel.manual_width.setValue(20);self.panel.manual_height.setValue(14)
        self.panel.auto_next.setChecked(True)
        self.ctrl.buffer.put(9, dict(x=50, y=60, w=15, h=17), "template_track")
        with patch.object(self.ctrl.worker, "submit") as submit:
            self.ctrl.quick_correct(70, 60)
            self.assertEqual(submit.call_args.args[0]["action"], "decode")
            self.assertEqual(submit.call_args.args[0]["frame"], 7)
            self.assertEqual((self.panel.manual_width.value(), self.panel.manual_height.value()), (20, 14))
            self.window.current_frame = 7  # decoded after manual Auto next
            self.ctrl.busy = False
            self.ctrl.start_auto()
            self.assertEqual(submit.call_args.args[0]["frame"], 7)  # don't skip the unmarked frame
        self.assertEqual(len(self.ctrl.engine.templates), 1)

    def test_reverse_previous_box_and_first_frame_autonext_boundary(self):
        self.reverse_at()
        self.ctrl.buffer.mode = 'Manual'
        self.panel.box_mode.setCurrentText("Previous box")
        for frame, size in ((6, 31), (9, 13), (12, 19)):
            self.ctrl.buffer.put(frame, dict(x=50, y=60, w=size, h=size), "manual_point")
        self.ctrl.manual_point(50, 60)
        self.assertEqual(self.ctrl.buffer.rows[8]["w"], 13)
        self.window.current_frame = 1
        self.panel.auto_next.setChecked(True)
        with patch.object(self.ctrl.worker, "submit") as submit:
            self.ctrl.manual_point(50, 60)
        submit.assert_not_called()

    def test_reverse_speed_is_positive_and_has_cap_label_only_when_waiting(self):
        self.reverse_at()
        self.ctrl.running = self.ctrl.busy = True
        self.ctrl.last_display_time = 10.
        self.ctrl.rate_points.append((10., 8))
        result = self.result(7)
        with patch("ui.tracking_controller.time.perf_counter", return_value=10.01), patch.object(self.ctrl, "match_interval", return_value=.08):
            self.ctrl.accept(result)
        self.assertIs(self.ctrl.pending_result, result)
        with patch("ui.tracking_controller.time.perf_counter", return_value=10.08), patch.object(self.ctrl, "match_interval", return_value=.08), patch.object(self.ctrl, "display"), patch.object(self.ctrl, "tick"):
            result, self.ctrl.pending_result = self.ctrl.pending_result, None
            self.ctrl.accept(result, paced=True)
        self.assertTrue(self.panel.rate_label.text().startswith("0.50x (limit "))
        result = self.result(6)
        with patch("ui.tracking_controller.time.perf_counter", return_value=10.3), patch.object(self.ctrl, "match_interval", return_value=.08), patch.object(self.ctrl, "display"), patch.object(self.ctrl, "tick"):
            self.ctrl.accept(result)
        self.assertNotIn("limit", self.panel.rate_label.text())
        self.assertFalse(self.panel.rate_label.text().startswith("-"))

    def test_reverse_search_prediction_uses_previous_frame(self):
        self.reverse_at()
        with patch.object(type(self.ctrl.engine), "search_center", return_value=(90, 70)) as search:
            self.ctrl.search_box()
        self.assertEqual(search.call_args.args[0], 7)


class CameraGeometryTests(unittest.TestCase):
    def test_canvas_cache_and_live_anchor_preview(self):
        from types import SimpleNamespace
        from ui.operations.camera import OperationsCameraMixin

        class Camera(OperationsCameraMixin):
            def camera_expanded_canvas_enabled(self):
                return True

        w = Camera()
        w.session = SimpleNamespace(max_frame=120, width=1920, height=1080)
        w.camera_anchor_count = 2
        w.camera_motion_keyframes = {1: [(10, 10), (80, 30)], 120: [(15, 20), (85, 40)]}
        w.camera_motion_by_frame = {}
        w.invalidate_camera_motion_interpolator()
        original = w.camera_canvas_geometry()
        with patch.object(w, 'camera_point_slots', side_effect=AssertionError('recompiled cached anchors')):
            self.assertIs(w.camera_canvas_geometry(), original)
            w.camera_canvas_matrix_for_frame(60)
        w.tracking_controller = SimpleNamespace(camera_anchor=0)
        w.camera_motion_keyframes[60] = [(25, 25), (82, 35)]
        w.invalidate_camera_motion_interpolator(invalidate_canvas=False)
        with patch.object(w, 'camera_motion_matrix_for_frame', wraps=w.camera_motion_matrix_for_frame) as matrix:
            preview = w.camera_canvas_geometry(frame_id=60)
            matrix.assert_called_once_with(60)
            self.assertIs(w.camera_canvas_geometry(frame_id=60), preview)
        self.assertEqual(set(preview['matrices']), {60})
        w.tracking_controller.camera_anchor = None
        w.invalidate_camera_motion_interpolator()
        committed = w.camera_canvas_geometry()
        for geometry in (preview, committed):
            placement = geometry['matrices'][60].copy()
            placement[:2] -= np.asarray(geometry['offset'])[:, None] * placement[2]
            np.testing.assert_allclose(placement @ w.camera_motion_matrix_for_frame(60), np.eye(3), atol=1e-9)

    def test_auto_anchor_duplicates_preserve_plateau_boundaries(self):
        from tracking.camera_tracking import CameraAnchorBuffer
        initial = {1: [(0, 0), (8, 0)], 5: [None, (9, 0)]}
        buffer = CameraAnchorBuffer(initial, 0)
        for frame in range(2, 10):
            row = buffer.put(frame, dict(x=.2 if frame < 5 else 20.2, y=.4, w=9., h=9.),
                             'manual_point' if frame == 7 else 'template_track')
            self.assertEqual((row['x'], row['y']), (0 if frame < 5 else 20, 0))
            self.assertIsInstance(row['x'], int)
        self.assertEqual(buffer.merge(initial, compact=True),
                         {1: [(0, 0), (8, 0)], 4: [(0, 0)],
                          5: [(20, 0), (9, 0)], 7: [(20, 0)]})

class ReverseVideoTests(unittest.TestCase):
    def setUp(self):
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def pump(self, condition):
        deadline = time.monotonic() + 10
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(condition(), "Reverse tracking timed out")

    @patch("PySide6.QtWidgets.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes)
    def test_reverse_video_expanded_canvas_commit_and_undo(self, _dialog):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "moving.avi"
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25, (180, 140))
            self.assertTrue(writer.isOpened())
            target = np.random.default_rng(4).integers(0, 255, (16, 16, 3), dtype=np.uint8)
            for frame in range(12):
                image = np.full((140, 180, 3), 30, np.uint8)
                image[50:66, 40+frame*2:56+frame*2] = target
                writer.write(image)
            writer.release()
            window = MainWindow()
            window._recovery_enabled = False
            window.render_mode_combo.setCurrentText("cpu_frames")
            window.settings.setValue("decoder/backend", "opencv")
            ctrl = window.tracking_controller
            try:
                window.load_video(path, auto_open_csv=False)
                self.pump(lambda: not window.video_index_pending())
                window.current_frame = 12
                window.camera_motion_by_frame = {frame: dict(active=True, dx=(frame-1)*2, dy=0) for frame in range(1, 13)}
                for check in (window.camera_motion_enable_check, window.camera_canvas_expand_check):
                    check.blockSignals(True)
                    check.setChecked(True)
                    check.blockSignals(False)
                geometry = window.camera_canvas_geometry()
                self.assertGreater(geometry["width"], 180)
                window.command_mode_tabs.setCurrentWidget(ctrl.panel)
                ctrl.panel.reverse.setChecked(True)
                ctrl.arm_keyframe()
                ctrl.set_keyframe(dict(x=70, y=58, w=16, h=16))
                self.pump(lambda: ctrl.template_ready)
                self.assertFalse(ctrl.running)
                ctrl.start_auto()
                self.pump(lambda: not ctrl.running)
                self.assertEqual(window.current_frame, 1, ctrl.panel.status.text())
                self.assertEqual(sorted(ctrl.buffer.rows), list(range(1, 13)))
                for frame, row in ctrl.buffer.rows.items():
                    self.assertAlmostEqual(row["x"], 48+(frame-1)*2, delta=1)
                    self.assertAlmostEqual(row["y"], 58, delta=1)
                np.testing.assert_allclose(window.canvas.video_to_display_matrix, geometry["matrices"][1])
                self.assertTrue(ctrl.finish())
                self.assertEqual(len(window.session.commands), 1)
                self.assertEqual(len(window.session.working_df), 12)
                window.session.undo()
                self.assertTrue(window.session.working_df.empty)
                window.session.redo()
                self.assertEqual(len(window.session.working_df), 12)
            finally:
                window.idle_layer_cache_check.blockSignals(True)
                window.idle_layer_cache_check.setChecked(False)
                ctrl.cancel()
                ctrl.shutdown()
                if ctrl.worker.thread:
                    ctrl.worker.thread.join(timeout=10)
                    self.assertFalse(ctrl.worker.thread.is_alive())
                window.session.dirty = False
                window.close()
                self.app.processEvents()
