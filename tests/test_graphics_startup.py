import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import launch, startup_guard


class StartupGuardTests(unittest.TestCase):
    def test_headless_window_skips_gl_probe_without_changing_desktop_mode(self):
        for platform in ("offscreen", "offscreen:configfile=test.json", "minimal", "windows", "xcb", ""):
            with self.subTest(platform=platform), patch.dict(os.environ, QT_QPA_PLATFORM=platform):
                self.assertEqual(launch._headless_platform(), platform.startswith(("offscreen", "minimal")))

    def test_windows_gui_fault_log_does_not_walk_background_threads(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(sys, "argv", ["reviewer", startup_guard.CHILD_FLAG, tmp, ""]), \
                patch.object(launch, "_run_window", return_value=0), \
                patch.object(launch.faulthandler, "enable") as enable, \
                patch.object(launch.faulthandler, "disable"):
            self.assertEqual(launch.main(), 0)
        self.assertEqual(enable.call_args.kwargs, {"all_threads": os.name != "nt"})

    def test_mpv_update_is_queued_and_discarded_after_renderer_changes(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from ui.video_canvas import RasterVideoCanvas

        app = QApplication.instance() or QApplication([])
        canvas = RasterVideoCanvas()
        renderer = object()
        canvas.mpv_gl_renderer = renderer
        presented = []
        canvas.mpvFrameReady.connect(lambda: presented.append(canvas.mpv_ready_serial))
        canvas.mpvUpdateRequested.emit(renderer)
        self.assertEqual(presented, [])
        app.processEvents()
        self.assertEqual(presented, [1])
        canvas.mpvUpdateRequested.emit(renderer)
        canvas.mpv_gl_renderer = None
        app.processEvents()
        self.assertEqual(presented, [1])
        canvas.close()

    def test_native_exit_keeps_arguments_and_log_for_one_raster_retry(self):
        child = """
import os, sys
from pathlib import Path
_, flag, folder, previous, *args = sys.argv
assert flag == '--reviewer-gui-child' and args == ['--video', 'a b.mp4']
if previous:
    assert 'First OpenGL paint' in Path(previous).read_text(encoding='utf-8')
else:
    Path(folder, 'stage').write_text('First OpenGL paint', encoding='utf-8')
    os._exit(37)
"""
        with tempfile.TemporaryDirectory() as tmp, patch.object(launch, "PROJECT_DIR", Path(tmp)), \
                patch.object(startup_guard, "_gui_command", return_value=[sys.executable, "-c", child]), \
                patch.object(startup_guard, "show_failure") as dialog:
            self.assertEqual(startup_guard.supervise(["--video", "a b.mp4"], launch.write_startup_error_log), 0)
            dialog.assert_not_called()
            report = (Path(tmp)/"annotation_reviewer_startup_error.log").read_text(encoding="utf-8")
            self.assertEqual(report.count("0x00000025"), 1)

    def test_import_error_reaches_external_dialog_and_log(self):
        child = "raise ImportError('Missing Qt library')"
        with tempfile.TemporaryDirectory() as tmp, patch.object(launch, "PROJECT_DIR", Path(tmp)), \
                patch.object(startup_guard, "_gui_command", return_value=[sys.executable, "-c", child]), \
                patch.object(startup_guard, "show_failure") as dialog:
            self.assertEqual(startup_guard.supervise([], launch.write_startup_error_log), 1)
            self.assertIn("Missing Qt library", dialog.call_args.args[0])
            self.assertIn("ImportError", (Path(tmp)/"annotation_reviewer_startup_error.log").read_text(encoding="utf-8"))

    def test_failed_probe_returns_its_exit_code_and_stderr(self):
        child = "import sys; print('driver error', file=sys.stderr); sys.exit(57)"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(startup_guard, "_gui_command", return_value=[sys.executable, "-c", child]):
            reason = startup_guard.check_opengl(Path(tmp), "offscreen")
            self.assertIn("0x00000039", reason)
            self.assertIn("driver error", reason)

    def test_probe_launch_error_returns_a_raster_fallback_reason(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(startup_guard.subprocess, "Popen", side_effect=PermissionError("access denied")):
            reason = startup_guard.check_opengl(Path(tmp), "windows")
            self.assertIn("OpenGL", reason)
            self.assertIn("access denied", reason)

    def test_log_failure_can_still_be_reported_when_both_locations_are_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocked = Path(tmp) / "file"
            blocked.touch()
            with patch.object(launch, "PROJECT_DIR", blocked), patch.object(tempfile, "gettempdir", return_value=str(blocked)):
                self.assertIn("Unable to write", str(launch.write_startup_error_log(RuntimeError("Qt error"))))

    def test_invalid_popup_wrapper_is_replaced_before_installing_the_delegate(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QListView, QSpacerItem
        from ui.localized_views import ChoiceDelegate
        from ui.widgets import QComboBox
        app = QApplication.instance() or QApplication([])

        class ReopenedCombo(QComboBox):
            def view(self):
                if not hasattr(self, '_content_tip_filter'):
                    return QSpacerItem(1, 1)
                return super().view()

        combo = ReopenedCombo()
        combo.addItems(["A", "B"])
        self.assertIsInstance(combo.view(), QListView)
        self.assertIsInstance(combo.itemDelegate(), ChoiceDelegate)
        self.assertEqual(combo.view().model().index(1, 0).data(), "B")

    def test_raster_canvas_presents_video_and_overlays_without_gl(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtWidgets import QApplication
        from PySide6.QtOpenGLWidgets import QOpenGLWidget
        from ui.video_canvas import RasterVideoCanvas
        app = QApplication.instance() or QApplication([])
        canvas = RasterVideoCanvas()
        self.assertNotIsInstance(canvas, QOpenGLWidget)
        canvas.setMinimumSize(0, 0)
        canvas.resize(240, 160)
        img = QImage(240, 160, QImage.Format.Format_RGB888)
        img.fill(QColor("red"))
        canvas.set_image(img)
        canvas.pending_box = dict(x=35, y=35, w=40, h=40)
        swaps = []
        canvas.frameSwapped.connect(lambda: swaps.append(canvas.last_painted_frame))
        canvas.show()
        app.processEvents()
        rendered = canvas.grab().toImage()
        self.assertTrue(swaps)
        self.assertEqual(rendered.pixelColor(120, 80), QColor("red"))
        self.assertNotEqual(rendered.pixelColor(40, 40), QColor("red"))
        canvas.close()
