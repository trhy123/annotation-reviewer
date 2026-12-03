import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtTest import QTest, QSignalSpy

from ui.window import MainWindow
from tracking.tracking_models import TrackingSettings
from tracking.tracking_worker import TrackingWorker


class TrackingGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)
        self.window = MainWindow()
        self.window._recovery_enabled = False
        self.window.session.set_video_info("synthetic.avi", fps=25, total_frames=600, width=180, height=140)
        self.controller = self.window.tracking_controller
        self.panel = self.controller.panel
        self.window.command_mode_tabs.setCurrentWidget(self.panel)
        self.panel.auto_next.setChecked(False)

    def tearDown(self):
        self.window.idle_layer_cache_check.blockSignals(True)
        self.window.idle_layer_cache_check.setChecked(False)
        self.controller.cancel()
        self.window.session.dirty = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.app.processEvents()

    def test_tab_is_top_level_and_custom_class_manual_commits_once(self):
        labels = [self.window.command_mode_tabs.tabText(i) for i in range(self.window.command_mode_tabs.count())]
        self.assertIn("Tracking", labels)
        self.panel.class_name.setCurrentText("dragonfly")
        self.controller.start_manual()
        with patch.object(self.window.session, "rebuild", side_effect=AssertionError("rebuild per click")), \
             patch.object(self.window, "after_model_changed", side_effect=AssertionError("refresh per click")):
            for frame in range(100, 501):
                self.window.current_frame = frame
                self.controller.manual_point(40, 50)
        self.assertEqual(len(self.controller.buffer.rows), 401)
        with patch.object(self.window, "after_model_changed") as refresh:
            self.assertTrue(self.controller.finish())
            refresh.assert_called_once()
        self.assertEqual(len(self.window.session.commands), 1)
        self.window.session.undo()
        self.assertTrue(self.window.session.working_df.empty)
        self.window.session.redo()
        self.assertEqual(len(self.window.session.working_df), 401)

    def test_real_commit_refreshes_empty_video_session(self):
        self.controller.start_manual()
        self.controller.manual_point(40, 50)
        with patch.object(self.window, "read_video_frame", return_value=np.zeros((140, 180, 3), np.uint8)):
            self.assertTrue(self.controller.finish())
        self.assertEqual(self.window.session.frame_rows(1).iloc[0]["position_source"], "manual_point")

    def test_cancel_leaves_history_and_annotations_untouched(self):
        self.controller.start_manual()
        self.controller.manual_point(40, 50)
        self.controller.cancel()
        self.assertFalse(self.window.session.commands)
        self.assertTrue(self.window.session.working_df.empty)

    def test_canvas_click_routes_to_tracking_without_old_selection_signal(self):
        canvas = self.window.canvas
        canvas.resize(360, 280)
        canvas.set_frame_bgr(np.zeros((140, 180, 3), np.uint8))
        spy = QSignalSpy(canvas.mouseVideoClicked)
        self.controller.start_manual()
        position = canvas.video_to_widget_float(40, 50)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=position)
        self.assertEqual(spy.count(), 0)
        self.assertEqual(len(self.controller.buffer.rows), 1)
        self.assertAlmostEqual(self.controller.buffer.rows[1]["x"], 40, delta=1)
        self.controller.cancel()
        # With tracking inactive, the normal Canvas selection signal still fires.
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=position)
        self.assertEqual(spy.count(), 1)

    def test_previous_box_preserves_outside_center(self):
        self.controller.start_manual()
        self.panel.manual_width.setValue(17)
        self.panel.manual_height.setValue(13)
        self.controller.manual_point(40, 50)
        self.window.current_frame = 2
        self.panel.box_mode.setCurrentText("Previous box")
        self.panel.manual_width.setValue(5)
        self.controller.manual_point(-4, 0)
        row = self.controller.buffer.rows[2]
        self.assertEqual((row["x"], row["y"], row["w"], row["h"]), (-4, 0, 17, 13))

    def test_release_and_leave_invalidate_late_match_results(self):
        self.controller.arm_keyframe()
        self.controller.armed = False
        self.controller.template_ready = True
        self.controller.held = self.controller.running = True
        generation = self.controller.generation
        event = SimpleNamespace(type=lambda: QEvent.Type.MouseButtonRelease,
            position=lambda: QPointF(20, 20), button=lambda: Qt.MouseButton.LeftButton)
        with patch.object(self.window.tracking_input, "source_point", return_value=(20, 20)):
            self.assertTrue(self.window.tracking_input.eventFilter(self.window.canvas, event))
        self.assertFalse(self.controller.running)
        result = dict(action="match", frame=2, origin=1, generation=generation, path=self.controller.path)
        self.controller.accept(result)
        self.assertFalse(self.controller.buffer.rows)
        self.assertEqual(self.window.current_frame, 1)
        self.controller.held = self.controller.running = True
        self.window.tracking_input.eventFilter(self.window.canvas, SimpleNamespace(type=lambda: QEvent.Type.Leave))
        self.assertFalse(self.controller.running)

    def test_stale_refine_cannot_replace_newer_manual_point(self):
        self.panel.assist.setCurrentText("Edge")
        self.controller.start_manual()
        with patch.object(self.controller.refiner, "submit"):
            self.controller.manual_point(20, 20)
        result = dict(frame=1, generation=self.controller.generation,
            row_token=self.controller.buffer.revisions[1], buffer_token=self.controller.buffer.token, assist="Edge",
            box=dict(x=21, y=21, w=8, h=8))
        with patch.object(self.controller.refiner, "submit"):
            self.controller.manual_point(80, 80)
        self.controller.accept_refine(result)
        self.assertEqual(self.controller.buffer.rows[1]["x"], 80)

    def test_recovery_materializes_buffer_in_snapshot_only(self):
        self.controller.start_manual()
        self.controller.manual_point(40, 50)
        snapshot = self.controller.recovery_session()
        self.assertEqual(len(snapshot.working_df), 1)
        self.assertEqual(len(snapshot.commands), 1)
        self.assertTrue(self.window.session.working_df.empty)
        self.assertFalse(self.window.session.commands)
        snapshot.undo()
        self.assertTrue(snapshot.working_df.empty)

    def test_navigation_pauses_without_discarding_pending(self):
        self.controller.start_manual()
        self.controller.manual_point(40, 50)
        self.controller.running = True
        generation = self.controller.generation
        self.controller.navigation()
        self.assertFalse(self.controller.running)
        self.assertGreater(self.controller.generation, generation)
        self.assertEqual(len(self.controller.buffer.rows), 1)

    def test_edit_tab_switch_keeps_session_available_for_public_trajectory_tools(self):
        self.controller.start_manual()
        self.controller.manual_point(40, 50)
        token = self.controller.buffer.token
        self.window.command_mode_tabs.setCurrentIndex(0)
        self.assertEqual(self.controller.buffer.token, token)
        self.assertFalse(self.controller.running)
        self.assertFalse(self.window.session.commands)


    def test_failed_commit_retains_buffer_and_blocks_save_boundary(self):
        self.controller.start_manual()
        self.controller.manual_point(40, 50)
        with patch.object(self.window.session, "add_command", side_effect=ValueError("test failure")):
            self.assertFalse(self.window.finish_tracking())
        self.assertIsNotNone(self.controller.buffer)
        self.assertEqual(len(self.controller.buffer.rows), 1)


class TrackingWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait_result(self, results, count):
        deadline = time.monotonic() + 5
        while len(results) < count and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertEqual(len(results), count)
        self.assertNotIn("error", results[-1])
        return results[-1]

    def test_worker_decodes_matches_and_does_not_mutate_accepted_engine(self):
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "moving.avi")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"MJPG"), 25, (180, 140))
            self.assertTrue(writer.isOpened())
            patch_image = np.random.default_rng(4).integers(0, 255, (16, 16, 3), dtype=np.uint8)
            for x in (60, 63, 66):
                image = np.full((140, 180, 3), 30, np.uint8)
                image[50:66, x:x + 16] = patch_image
                writer.write(image)
            writer.release()
            worker = TrackingWorker()
            results = []
            worker.completed.connect(results.append)
            try:
                settings = TrackingSettings(threshold=.6)
                worker.submit(dict(path=path, frame=1, action="keyframe", settings=settings,
                    box=dict(x=68, y=58, w=16, h=16)))
                first = self.wait_result(results, 1)
                accepted = first["engine"]
                original = accepted.template.copy()
                worker.submit(dict(path=path, frame=2, action="match", settings=settings, engine=accepted))
                second = self.wait_result(results, 2)
                self.assertIsNotNone(second["box"])
                self.assertAlmostEqual(second["box"]["x"], 71, delta=1)
                self.assertEqual(accepted.predictor.frame, 1)
                np.testing.assert_array_equal(original, accepted.template)
                self.assertEqual(second["engine"].predictor.frame, 2)
            finally:
                worker.close()
                worker.thread.join(timeout=5)
                from media.video_timeline import get_video_timeline
                timeline = get_video_timeline(path)
                if timeline is not None:
                    timeline.future.result(timeout=5)


if __name__ == "__main__":
    unittest.main()
