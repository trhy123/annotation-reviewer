import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication, QMessageBox

from ui.window import MainWindow


class TrackingEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)

    def pump(self, condition):
        deadline = time.monotonic() + 8
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(condition(), "tracking timed out")

    @patch("PySide6.QtWidgets.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes)
    @patch("PySide6.QtWidgets.QMessageBox.warning", side_effect=AssertionError("unexpected warning dialog"))
    @patch("PySide6.QtWidgets.QMessageBox.critical", side_effect=AssertionError("unexpected critical dialog"))
    @patch("PySide6.QtWidgets.QMessageBox.information", side_effect=AssertionError("unexpected information dialog"))
    def test_video_manual_auto_commit_undo_redo_without_csv(self, *_dialogs):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "moving.avi"
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 25, (180, 140))
            self.assertTrue(writer.isOpened())
            target = np.random.default_rng(4).integers(0, 255, (16, 16, 3), dtype=np.uint8)
            for frame in range(12):
                image = np.full((140, 180, 3), 30, np.uint8)
                image[50:66, 40 + frame * 2:56 + frame * 2] = target
                writer.write(image)
            writer.release()
            window = MainWindow()
            window._recovery_enabled = False
            # Use CPU preview; the worker decoder is identical for either preview backend.
            window.settings.setValue("playback/render_mode", "cpu_frames")
            window.render_mode_combo.setCurrentText("cpu_frames")
            window.settings.setValue("decoder/backend", "opencv")
            window.settings.setValue("display/overlay_preview_backend", "qt")
            controller = window.tracking_controller
            try:
                window.load_video(path, auto_open_csv=False)
                self.app.processEvents()
                window.current_frame = 1
                window.command_mode_tabs.setCurrentWidget(controller.panel)
                controller.panel.class_name.setCurrentText("custom insect")
                controller.start_manual()
                controller.manual_point(48, 58)
                try:
                    self.pump(lambda: window.current_frame == 2 and not controller.busy)
                except AssertionError:
                    self.fail(f"frame={window.current_frame}, busy={controller.busy}, {controller.panel.status.text()}")
                self.assertEqual(len(controller.buffer.rows), 1)
                controller.manual_point(50, 58)
                self.pump(lambda: window.current_frame == 3 and not controller.busy)
                self.assertTrue(controller.finish())
                self.assertEqual(len(window.session.commands), 1)
                window.session.undo()
                self.assertTrue(window.session.working_df.empty)
                window.session.redo()
                self.assertEqual(len(window.session.working_df), 2)

                # Continue the same session through the real Expanded motion
                # canvas pipeline. Matching still operates on source pixels.
                window.camera_motion_by_frame = {frame: dict(active=True, dx=(frame - 1)*2, dy=0)
                                                 for frame in range(1, 13)}
                for checkbox in (window.camera_motion_enable_check, window.camera_canvas_expand_check):
                    checkbox.blockSignals(True)
                    checkbox.setChecked(True)
                    checkbox.blockSignals(False)
                self.assertTrue(window.camera_expanded_canvas_enabled())
                geometry = window.camera_canvas_geometry()
                self.assertGreater(geometry["width"], 180)
                controller.arm_keyframe()
                controller.armed = False
                controller.request("keyframe", 3, box=dict(x=52, y=58, w=16, h=16))
                self.pump(lambda: controller.template_ready)
                controller.start_auto()
                self.pump(lambda: not controller.running)
                self.assertEqual(window.current_frame, 12, controller.panel.status.text())
                np.testing.assert_allclose(window.canvas.video_to_display_matrix, geometry["matrices"][12])
                self.assertEqual(len(controller.buffer.rows), 10)
                self.assertTrue(controller.finish())
                self.assertEqual(len(window.session.commands), 2)
                self.assertEqual(len(window.session.working_df), 12)
                window.session.undo()
                self.assertEqual(len(window.session.working_df), 2)
                window.session.redo()
                self.assertEqual(len(window.session.working_df), 12)
                self.assertEqual(window.session.working_df["class"].unique().tolist(), ["custom insect"])
            finally:
                window.idle_layer_cache_check.blockSignals(True)
                window.idle_layer_cache_check.setChecked(False)
                controller.cancel()
                controller.shutdown()
                if controller.worker.thread:
                    controller.worker.thread.join(timeout=5)
                if controller.refiner.thread:
                    controller.refiner.thread.join(timeout=5)
                window.session.dirty = False
                window.close()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
