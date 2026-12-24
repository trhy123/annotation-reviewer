from __future__ import annotations

import json
import sqlite3
import numpy as np
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
import pandas as pd
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QProcess, QSettings, QTimer, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from inference.inference_config import load_config
from ui.inference_dialogs import InferenceSettingsDialog
from ui.inference_controller import (
    MAIN_PARAMETERS, add_batch_caches, prepare_batch,
)
from inference.raw_inference_cache import RawCacheWriter
from ui.inference_dialogs import BatchInferenceDialog
from ui.window import MainWindow


class InferenceHarness(QWidget):
    """Use the real Detection panel/process methods without unrelated video backends."""
    display_file_path = MainWindow.display_file_path
    _build_inference_panel = MainWindow._build_inference_panel
    open_inference_model_details = MainWindow.open_inference_model_details
    sync_inference_pipeline_controls = MainWindow.sync_inference_pipeline_controls
    inference_worker_command = MainWindow.inference_worker_command
    start_single_inference = MainWindow.start_single_inference
    start_inference_process = MainWindow.start_inference_process
    handle_inference_stdout = MainWindow.handle_inference_stdout
    handle_inference_stderr = MainWindow.handle_inference_stderr
    handle_inference_event = MainWindow.handle_inference_event
    inference_finished = MainWindow.inference_finished
    toggle_inference_pause = MainWindow.toggle_inference_pause
    stop_inference_process = MainWindow.stop_inference_process
    toggle_performance_monitor = MainWindow.toggle_performance_monitor

    def __init__(self, directory):
        super().__init__()
        self.settings = QSettings(str(directory / "test.ini"), QSettings.Format.IniFormat)
        from core.class_catalog import load_class_catalog
        self.model_class_names = load_class_catalog(self.settings.fileName())[0]
        self.inference_output_dir = directory / "output"
        self.session = SimpleNamespace(video_path=directory / "video.mp4", annotation_path=None, dirty=False)
        self.current_frame = 5
        self.inference_process = None
        self.inference_control_file = None
        self.latest_partial_annotation_path = None
        self.temporary_inference_rows_by_frame = {}
        self.timer = QTimer(self)
        self.tracking_controller = SimpleNamespace(closed=False, yolo=SimpleNamespace(stop_then=lambda callback: callback()))
        for name in ("choose_inference_model_file", "choose_inference_output_dir", "open_batch_inference_dialog",
                     "apply_gpu_runtime_settings", "load_inferred_annotations", "load_video", "show_frame", "sync_video_to_frame",
                     "register_table_widget", "remember_dir"):
            setattr(self, name, Mock())
        self.resolve_inference_device_for_launch = Mock(return_value="cpu")
        self.finish_tracking = Mock(return_value=True)
        self.remembered_dir = Mock(return_value=str(directory))
        self.panel = self._build_inference_panel()


class InferenceUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        question = patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No)
        self.result_question = question.start()
        self.addCleanup(question.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.video = self.directory / "video.mp4"
        self.video.touch()
        self.main = InferenceHarness(self.directory)
        self.ui = self.main.inference_ui
        self.cache = self.directory / "input.raw.sqlite"
        writer = RawCacheWriter(self.cache, {"video_path": str(self.video), "fps": 25,
                                            "width": 640, "height": 480, "total_frames": 20})
        for frame in range(1, 11):
            writer.add_frame(frame, {"xywh": [], "cls": [], "conf": [], "id": []})
        writer.finish("paused")
        writer.close()

    def tearDown(self):
        self.ui.close()
        self.main.close()
        self.main.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def args(self, proc):
        values = proc.arguments()
        return {values[i]: values[i + 1] for i in range(len(values) - 1) if values[i].startswith("--")}

    def test_choose_raw_again_detaches_without_opening_picker(self):
        self.main.preview_raw_cache = Mock()
        self.assertTrue(self.ui.mount_cache(self.cache))
        self.ui.choose_cache()
        self.assertIsNone(self.ui.raw_cache)
        self.assertFalse(self.ui.lab.active())
        self.assertTrue(self.cache.is_file())

    def test_load_result_can_discard_or_cancel_review_edits(self):
        self.ui.result_path = self.directory / 'result.csv'
        self.ui.result_path.touch()
        self.main.session.dirty = True
        self.result_question.return_value = QMessageBox.StandardButton.Cancel
        self.ui.load_result(confirm=False)
        self.main.load_inferred_annotations.assert_not_called()
        self.assertTrue(self.main.session.dirty)
        self.result_question.return_value = QMessageBox.StandardButton.Discard
        self.ui.load_result(confirm=False)
        self.main.load_inferred_annotations.assert_called_once_with(self.ui.result_path)

    def test_load_result_save_targets_review_not_preview(self):
        self.ui.result_path = self.directory / 'result.csv'
        self.ui.result_path.touch()
        self.main.session.dirty = True
        self.ui.lab.enabled = True
        def save_review():
            self.assertFalse(self.ui.lab.enabled)
            self.main.session.dirty = False
        self.main.save_current_annotations = Mock(side_effect=save_review)
        self.result_question.return_value = QMessageBox.StandardButton.Save
        self.ui.load_result(confirm=False)
        self.main.save_current_annotations.assert_called_once()
        self.main.load_inferred_annotations.assert_called_once_with(self.ui.result_path)

    def test_cancel_settings_after_new_cache_keeps_binding_and_raw_range(self):
        dialog = InferenceSettingsDialog(self.ui)
        self.main.preview_raw_cache = Mock()
        self.ui.lab.client.send = Mock()
        self.assertTrue(self.ui.mount_cache(self.cache))
        dialog.reject()
        self.assertTrue(self.ui.lab.active())
        self.assertEqual(self.ui.lab.view, 'Raw')
        self.assertEqual(self.ui.lab.last, 10)
        self.assertEqual((self.ui.lab.start, self.ui.lab.end), (1, 10))
        self.ui.lab.client.send.assert_not_called()

    def test_apply_unchanged_raw_settings_does_not_compute(self):
        self.main.preview_raw_cache = Mock()
        self.ui.lab.client.send = Mock()
        self.assertTrue(self.ui.mount_cache(self.cache))
        dialog = InferenceSettingsDialog(self.ui)
        dialog.use_settings()
        self.assertEqual(self.ui.lab.view, 'Raw')
        self.assertFalse(self.ui.lab.debounce.isActive())
        self.ui.lab.client.send.assert_not_called()

    def test_parameter_edits_wait_for_button_and_scope_stop_cancels(self):
        self.main.preview_raw_cache = Mock()
        self.ui.lab.client.send = Mock()
        self.assertTrue(self.ui.mount_cache(self.cache))
        dialog = InferenceSettingsDialog(self.ui)
        self.addCleanup(dialog.close)
        dialog.editors[("parameters", "MAX_INTERP_SECONDS")][0].setValue(.37)
        self.assertFalse(self.ui.lab.debounce.isActive())
        self.assertEqual(self.ui.lab.view, 'Raw')
        self.ui.lab.client.send.assert_not_called()
        self.ui.lab.active_id = 42
        dialog.stop_preview_btn.click()
        self.ui.lab.client.send.assert_called_once_with({'op': 'cancel', 'request_id': 42})
        self.assertIsNone(self.ui.lab.active_id)

    def test_preview_timeline_disables_old_marker_picking_without_deleting_marks(self):
        from ui.timeline_widgets import SeekSlider
        slider = SeekSlider()
        slider.resize(800, 90)
        slider.setRange(1, 1000)
        slider.set_marks(id_ranges=[(10, 100)], analysis_start=10, analysis_end=100, capture_frame=None)
        position = slider.symbol_layout()[0].bounds.center()
        expected = slider.mark_frame_at(position)
        self.assertIsNotNone(expected)
        slider.setProperty('labPreview', True)
        self.assertIsNone(slider.mark_frame_at(position))
        self.assertEqual(slider.id_ranges, [(10, 100)])
        slider.setProperty('labPreview', False)
        self.assertEqual(slider.mark_frame_at(position), expected)

    def test_compact_row_above_status_and_three_modes(self):
        combo = self.main.inference_mode_combo
        self.assertEqual([combo.itemData(i) for i in range(combo.count())], ["raw-only", "raw-postprocess", "replay"])
        layout = self.main.inference_tabs.widget(0).layout()
        self.assertIs(layout.itemAtPosition(4, 1).widget(), combo)
        self.assertIs(layout.itemAtPosition(4, 6).widget(), self.main.inference_batch_btn)
        self.assertIs(layout.itemAtPosition(4, 4).widget(), self.ui.cache_btn)
        self.assertIs(layout.itemAtPosition(5, 6).widget(), self.ui.load_btn)
        self.assertIs(layout.itemAtPosition(6, 0).widget(), self.main.inference_status_scroll)
        self.assertFalse(self.main.inference_status_label.wordWrap())

    def test_config_mode_and_fields_persist_without_starting_inference(self):
        dialog = InferenceSettingsDialog(self.ui)
        dialog.scheme_combo.setCurrentIndex(1)
        dialog.compare_scheme()
        dialog.use_scheme()
        dialog.editors[("parameters", "MAX_INTERP_SECONDS")][0].setValue(.4)
        self.main.inference_mode_combo.setCurrentIndex(0)
        self.main.inference_batch_wait_spin.setValue(.7)
        self.main.inference_show_frame_check.setChecked(False)
        dialog.use_settings()
        restored = InferenceHarness(self.directory)
        try:
            self.assertEqual(restored.inference_ui.effective_config()["preset"], "bee_hornet_revised")
            self.assertEqual(restored.inference_ui.effective_config()["parameters"]["MAX_INTERP_SECONDS"], .4)
            self.assertEqual(restored.inference_mode_combo.currentData(), "raw-only")
            self.assertAlmostEqual(restored.inference_batch_wait_spin.value(), .7)
            self.assertFalse(restored.inference_show_frame_check.isChecked())
        finally:
            restored.inference_ui.close()
            restored.close()
            dialog.close()

    def test_new_inputs_ignore_wheel_and_have_help(self):
        dialog = InferenceSettingsDialog(self.ui)
        targets = [dialog.scheme_combo, self.main.inference_mode_combo,
                   dialog.editors[("parameters", "MAX_INTERP_SECONDS")][0]]
        for widget in targets:
            getter = widget.currentIndex if hasattr(widget, "currentIndex") else widget.value
            before = getter()
            event = QWheelEvent(QPointF(2, 2), QPointF(2, 2), QPoint(), QPoint(0, -120),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.NoScrollPhase, False)
            self.app.sendEvent(widget, event)
            self.assertEqual(getter(), before)
            self.assertTrue(widget.toolTip())
        for widget, _value, _row in dialog.editors.values():
            self.assertTrue(widget.toolTip())
        dialog.close()

    def test_progress_batches_cover_skipped_frames_and_sync_real_video(self):
        proc = QProcess(self.main)
        proc.setProperty("inference_mode", "raw-postprocess")
        proc.setProperty("video_path", str(self.video))
        proc.setProperty("worker_backend", "source")
        self.main.inference_show_frame_check.setChecked(True)
        frames = [{"frame": f, "rows": [{"frame": f, "track_id": 7}]} for f in range(1, 7)]
        self.main.handle_inference_event(dict(event="progress", frame=6, total=20, device="cuda:0",
                                             rate=.45, rows=frames[-1]["rows"], preview_frames=frames), proc=proc)
        self.assertEqual(set(self.main.temporary_inference_rows_by_frame), set(range(1, 7)))
        self.main.sync_video_to_frame.assert_called_once_with(6, update_panels=False, browse=False)
        self.main.show_frame.assert_not_called()
        self.assertIn("(0.45x)", self.main.inference_status_label.text())

    def test_empty_session_autoload_and_existing_annotations_protected(self):
        result = self.directory / "final.csv"
        result.write_text("frame,track_id\n1,7\n", encoding="utf-8")
        self.main.session.working_df = pd.DataFrame()
        proc = QProcess(self.main)
        proc.setProperty("inference_mode", "raw-postprocess")
        proc.setProperty("video_path", str(self.video))
        self.ui.handle_event({"event": "started"}, proc=proc)
        self.ui.handle_event({"event": "done", "csv": str(result), "rows": 1}, proc=proc)
        self.main.load_inferred_annotations.assert_called_once_with(result)
        self.main.load_inferred_annotations.reset_mock()
        self.main.session.working_df = pd.DataFrame({"frame": [1], "track_id": [8]})
        proc.setProperty("auto_load_empty", False)
        self.ui.handle_event({"event": "started"}, proc=proc)
        self.ui.handle_event({"event": "done", "csv": str(result), "rows": 1}, proc=proc)
        self.main.load_inferred_annotations.assert_not_called()

    def test_existing_annotations_prompt_once_and_accept_loads(self):
        result = self.directory / "final.csv"
        result.touch()
        self.main.session.working_df = pd.DataFrame({"frame": [1], "track_id": [8]})
        self.result_question.return_value = QMessageBox.StandardButton.Yes
        proc = QProcess(self.main)
        proc.setProperty("inference_mode", "raw-postprocess")
        proc.setProperty("video_path", str(self.video))
        self.ui.handle_event({"event": "started"}, proc=proc)
        self.ui.handle_event({"event": "done", "csv": str(result)}, proc=proc)
        self.ui.handle_event({"event": "done", "csv": str(result)}, proc=proc)
        self.result_question.assert_called_once()
        self.main.load_inferred_annotations.assert_called_once_with(result)

    def test_default_label_generic_english_tip_and_alias(self):
        from inference.inference_config import load_config
        dialog = InferenceSettingsDialog(self.ui)
        self.assertEqual(dialog.scheme_combo.itemText(0), "General")
        self.assertNotIn("Revised", dialog.scheme_combo.toolTip())
        dialog.scheme_combo.setCurrentIndex(1)
        from PySide6.QtWidgets import QLabel
        label = next(label for label in dialog.findChildren(QLabel) if label.text() == 'Preset / Trial:')
        self.assertIn("does not change", label.toolTip())
        self.assertEqual(load_config("Default")["preset"], "General")
        with self.assertRaises(ValueError):
            load_config("legacy")
        for widget in dialog.findChildren(QWidget):
            self.assertFalse(any('\u4e00' <= c <= '\u9fff' for c in widget.toolTip()))
        dialog.close()

    def test_changes_during_run_and_preview_prevent_autoload(self):
        result = self.directory / "final.csv"
        result.touch()
        self.main.session.working_df = pd.DataFrame()
        proc = QProcess(self.main)
        proc.setProperty("inference_mode", "raw-postprocess")
        proc.setProperty("video_path", str(self.video))
        self.ui.handle_event({"event": "started"}, proc=proc)
        self.main.session.dirty = True
        self.ui.handle_event({"event": "done", "csv": str(result)}, proc=proc)
        self.main.load_inferred_annotations.assert_not_called()
        self.main.session.dirty = False
        proc.setProperty("is_preview", True)
        proc.setProperty("auto_load_empty", None)
        self.ui.handle_event({"event": "started"}, proc=proc)
        self.ui.handle_event({"event": "done", "csv": str(result)}, proc=proc)
        self.main.load_inferred_annotations.assert_not_called()

    def test_status_has_two_unwrapped_lines_and_horizontal_scroll(self):
        self.main.panel.resize(600, 280)
        self.addCleanup(self.main.panel.close)
        self.main.panel.show()
        self.ui.set_status("Done\n" + "very-long-output-path/" * 35)
        self.app.processEvents()
        self.assertEqual(self.main.inference_status_label.text().count("\n"), 1)
        self.assertGreater(self.main.inference_status_scroll.horizontalScrollBar().maximum(), 0)
        self.assertLess(self.main.inference_status_scroll.height(), 70)

    def test_configured_worker_precedes_source_and_source_remains_available(self):
        compiled = self.directory / "InferenceWorker.exe"
        compiled.touch()
        self.main.settings.setValue("inference/worker_path", str(compiled))
        program, prefix = self.main.inference_worker_command()
        self.assertEqual(Path(program),compiled)
        self.assertEqual(prefix,[])
        self.main.settings.remove('inference/worker_path')
        program,prefix=self.main.inference_worker_command()
        self.assertEqual(Path(prefix[0]).name, "inference_worker.py")
        self.assertEqual(program, sys.executable)

    def test_presets_reset_and_only_main_fields_preserve_hidden_parameters(self):
        self.ui.config = load_config("bee_hornet_revised", {"parameters": {"SHORT_DUP_IOU": 0.67}})
        dialog = InferenceSettingsDialog(self.ui)
        self.assertEqual(dialog.scheme_combo.currentData(), "bee_hornet_revised")
        keys = {path[1] for path in dialog.editors if path[0] == "parameters"}
        self.assertTrue(set(MAIN_PARAMETERS) <= keys)
        self.assertEqual(len(dialog.editors), len(self.ui.config["modules"]) + len(keys))
        dialog.editors[("parameters", "MAX_INTERP_SECONDS")][0].setValue(0.5)
        dialog.editors[("modules", "roi_similarity")][0].setChecked(True)
        config = dialog.effective_config()
        self.assertEqual(config["parameters"]["MAX_INTERP_SECONDS"], 0.5)
        self.assertEqual(config["parameters"]["SHORT_DUP_IOU"], 0.67)
        self.assertTrue(config["modules"]["roi_similarity"])
        dialog.compare_scheme()
        dialog.use_scheme()
        self.assertEqual(dialog.effective_config(), load_config("bee_hornet_revised"))
        dialog.scheme_combo.setCurrentIndex(0)
        dialog.compare_scheme()
        dialog.use_scheme()
        self.assertEqual(dialog.effective_config(), load_config("Default"))
        dialog.close()

    def test_no_cache_replay_is_validated_without_device_probe(self):
        self.main.inference_mode_combo.setCurrentIndex(2)
        with patch("ui.inference_controller.QMessageBox.warning") as warning:
            self.main.start_single_inference()
        warning.assert_called_once()
        self.assertIn("raw cache", warning.call_args.args[2])
        self.main.resolve_inference_device_for_launch.assert_not_called()
        self.assertIsNone(self.ui.replay_process)

    def test_preview_while_paused_owns_process_control_and_endpoint(self):
        raw = QProcess(self.main)
        raw.setProperty("launch_pending", True)
        self.main.inference_process = raw
        control = self.directory / "raw.ctl"
        control.write_text("pause", encoding="utf-8")
        self.main.inference_control_file = control
        self.main.inference_pause_btn.setText("Resume")
        self.ui.raw_cache = self.cache
        self.ui.config = load_config("bee_hornet_revised")
        with patch.object(QProcess, "start"):
            replay = self.ui.start_replay(preview=True)
        args = self.args(replay)
        self.assertEqual(args["--preview-end"], "5")
        self.assertEqual(args["--mode"], "replay")
        self.assertEqual(args["--raw-cache"], str(self.cache))
        self.assertEqual(args["--preset"], "bee_hornet_revised")
        self.assertEqual(json.loads(Path(args["--postprocess-config"]).read_text(encoding="utf-8")), self.ui.config)
        self.assertIs(self.main.inference_process, raw)
        self.assertEqual(self.main.inference_control_file, control)
        self.assertNotEqual(replay.property("control_file"), str(control))
        self.assertEqual(control.read_text(), "pause")
        self.assertIn("cached prefix", self.ui.detail)
        self.ui.handle_event({"event": "progress", "frame": 5, "total": 10, "rows": []}, proc=replay)
        self.assertEqual(self.main.temporary_inference_rows_by_frame, {})
        self.ui.replay_finished(replay, 0)
        self.assertEqual(self.main.inference_pause_btn.text(), "Resume")
        self.assertIs(self.main.inference_process, raw)

    def test_preview_requires_matching_video_and_clamps_endpoint(self):
        self.ui.raw_cache = self.cache
        self.main.session.video_path = self.directory / "different.mp4"
        with patch("ui.inference_controller.QMessageBox.warning") as warning:
            self.assertIsNone(self.ui.start_replay(preview=True))
        warning.assert_called_once()
        self.main.session.video_path = self.video
        self.main.current_frame = 100
        with patch.object(QProcess, "start"):
            proc = self.ui.start_replay(preview=True)
        self.assertEqual(self.args(proc)["--preview-end"], "10")
        self.ui.replay_finished(proc, 0)

    def test_apply_full_uses_cached_prefix_and_unique_output(self):
        self.ui.raw_cache = self.cache
        outputs = []
        for _ in range(2):
            with patch.object(QProcess, "start"):
                proc = self.ui.start_replay()
            args = self.args(proc)
            outputs.append(args["--output-dir"])
            self.assertEqual(args["--preview-end"], "10")
            self.assertTrue(Path(outputs[-1]).name.startswith("video_inference_"))
            self.ui.replay_finished(proc, 0)
        self.assertNotEqual(*outputs)

    def test_raw_launch_contract_and_no_implicit_load_on_done(self):
        for index, mode in enumerate(("raw-only", "raw-postprocess")):
            self.main.inference_mode_combo.setCurrentIndex(index)
            with patch.object(QProcess, "start"):
                proc = self.main.start_inference_process(self.video, self.directory / "output")
            self.assertEqual(self.args(proc)["--mode"], mode)
            self.assertIn("--postprocess-config", self.args(proc))
            self.assertEqual(proc.property("worker_backend"), "source")
            self.main.handle_inference_event({"event": "done", "rows": 12, "csv": "", "raw_cache": str(self.cache), "raw_state": "complete"}, proc=proc)
            self.assertEqual(self.ui.raw_cache, self.cache)
            self.assertIn("cached prefix", self.ui.cache_btn.toolTip())
            self.assertIn("frame 10", self.ui.cache_btn.toolTip())
            self.assertTrue(self.ui.cache_btn.isChecked())
            self.assertIn("12 rows", self.main.inference_status_label.text())
            self.main.load_inferred_annotations.assert_not_called()
            self.main.inference_finished(proc, 0, QProcess.ExitStatus.NormalExit)

    def test_preview_load_explicit_and_dirty_review_protected(self):
        csv = self.directory / "preview.csv"
        csv.write_text("frame,track_id\n1,1\n", encoding="utf-8")
        proc = QProcess(self.main)
        proc.setProperty("inference_mode", "replay")
        proc.setProperty("video_path", str(self.video))
        self.main.handle_inference_event({"event": "done", "csv": str(csv), "rows": 1}, proc=proc)
        self.main.load_inferred_annotations.assert_not_called()
        self.main.session.dirty = True
        with patch("ui.inference_controller.QMessageBox.information"):
            self.ui.load_result()
        self.main.load_inferred_annotations.assert_not_called()
        self.main.session.dirty = False
        with patch("ui.inference_controller.QMessageBox.question", return_value=QMessageBox.StandardButton.No):
            self.ui.load_result()
        self.main.load_inferred_annotations.assert_not_called()
        with patch("ui.inference_controller.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            self.ui.load_result()
        self.main.load_inferred_annotations.assert_called_once_with(csv)

    def test_batch_cache_selection_and_replay_skips_device_probe(self):
        batch = BatchInferenceDialog(self.main)
        batch.mode_combo.setCurrentIndex(2)
        add_batch_caches(batch, [str(self.cache), str(self.cache)])
        self.assertEqual(len(batch.jobs), 1)
        self.assertEqual(batch.jobs[0]["video"], str(self.video.resolve()))
        self.assertTrue(prepare_batch(batch))
        batch.current_index = 0
        with patch.object(QProcess, "start"):
            proc = self.main.start_inference_process(self.video, self.directory / "output", batch_dialog=batch)
        self.assertEqual(self.args(proc)["--mode"], "replay")
        self.assertEqual(self.args(proc)["--raw-cache"], str(self.cache.resolve()))
        self.assertEqual(self.args(proc)["--preview-end"], "10")
        self.assertIn("cached prefix", batch.job_frames_text(batch.jobs[0]))
        self.main.resolve_inference_device_for_launch.assert_not_called()
        batch.active_processes[proc] = 0
        batch.handle_worker_event({"event": "done", "csv": "", "raw_cache": str(self.cache)}, proc)
        self.assertEqual(batch.jobs[0]["output"], str(self.cache))
        batch.active_processes.clear()
        batch.close()

    def test_batch_rejects_videos_in_replay_and_cache_entries_in_raw_modes(self):
        batch = BatchInferenceDialog(self.main)
        batch.jobs = [{"video": str(self.video)}]
        batch.mode_combo.setCurrentIndex(2)
        with patch("ui.inference_controller.QMessageBox.warning"):
            self.assertFalse(prepare_batch(batch))
        batch.jobs = []
        add_batch_caches(batch, [str(self.cache)])
        batch.mode_combo.setCurrentIndex(0)
        with patch("ui.inference_controller.QMessageBox.warning"):
            self.assertFalse(prepare_batch(batch))
        batch.close()

    def test_raw_batch_can_run_again_after_output_cache_is_reported(self):
        batch = BatchInferenceDialog(self.main)
        batch.jobs = [{"video": str(self.video), "raw_cache": str(self.cache), "status": "done"}]
        for index in (0, 1):
            batch.mode_combo.setCurrentIndex(index)
            self.assertTrue(prepare_batch(batch))
        batch.close()

    def test_cache_completion_metadata_includes_actual_last_frame(self):
        complete_cache = self.directory / "complete.raw.sqlite"
        writer = RawCacheWriter(complete_cache, {"video_path": str(self.video), "total_frames": 1})
        writer.add_frame(1, {"xywh": [], "cls": [], "conf": [], "id": []})
        writer.finish()
        writer.close()
        proc = QProcess(self.main)
        proc.setProperty("inference_mode", "raw-only")
        proc.setProperty("video_path", str(self.video))
        self.main.handle_inference_event({"event": "done", "csv": "", "raw_cache": str(complete_cache),
                                          "raw_state": "complete", "raw_complete": True, "rows": 0}, proc=proc)
        self.assertIn("complete", self.ui.cache_btn.toolTip())
        self.assertNotIn("cached prefix", self.ui.cache_btn.toolTip())
        self.assertIn("frame 1", self.ui.cache_btn.toolTip())

    def test_real_main_window_loads_Default_csv_and_explicit_replay_result(self):
        import ui.window as reviewer

        ini = self.directory / "real-window.ini"
        settings = QSettings(str(ini), QSettings.Format.IniFormat)
        settings.setValue("recovery/enabled", "0")
        settings.setValue("paths/recovery_dir", str(self.directory / "recovery"))
        settings.setValue("paths/overlay_cache_dir", str(self.directory / "layers"))
        settings.sync()
        Default = self.directory / "Default.csv"
        Default.write_text("frame,track_id,class,x,y,w,h,confidence,detected\n1,7,bee,20,30,10,12,0.9,1\n", encoding="utf-8")
        replay_result = self.directory / "replay.csv"
        replay_result.write_text("frame,track_id,class,x,y,w,h,confidence,detected\n1,9,hornet,40,50,20,25,0.8,1\n", encoding="utf-8")
        original = Default.read_bytes()
        with patch.object(reviewer, "SETTINGS_INI_PATH", ini), patch.object(reviewer, "ensure_settings_ini"), \
                patch.object(QMessageBox, "critical") as critical:
            window = MainWindow()
            try:
                window.load_annotation(Default)
                critical.assert_not_called()
                self.assertEqual(set(window.session.working_df["track_id"].astype(int)), {7})
                with patch("ui.operations.file.get_open_file_name", return_value=("", "")) as chooser:
                    window.open_annotation_dialog()
                    self.assertEqual(chooser.call_args.args[2], str(Default))
                    window.session.video_path = self.video
                    window.open_video_dialog()
                    self.assertEqual(chooser.call_args.args[2], str(self.video))
                    window.manual_track_path = Default
                    window.open_import_dialog()
                    self.assertEqual(window.pose_panel.source.text(), str(Default))
                    window.pose_panel.import_dialog.reject()
                    window.manual_track_path = None
                with patch.object(QMessageBox, "exec", return_value=0), \
                     patch.object(QMessageBox, "clickedButton", new=lambda box: next(b for b in box.buttons() if b.text() == "Append")):
                    window.import_annotation_dialog(replay_result)
                critical.assert_not_called()
                self.assertEqual(set(window.session.working_df["track_id"].astype(int)), {7, 9})
                window.command_mode_tabs.setCurrentWidget(window.file_tab_widget)
                self.assertEqual(window.file_annotation_stack.currentIndex(), 1)
                self.assertEqual(window.file_annotation_combo.count(), 2)
                window.file_annotation_combo.setCurrentIndex(window.file_annotation_combo.findData(str(replay_result.resolve())))
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                    window.close_selected_annotation_source()
                self.assertEqual(set(window.session.working_df["track_id"].astype(int)), {7})
                window.session.undo()
                self.assertEqual(set(window.session.working_df["track_id"].astype(int)), {7, 9})
                window.session.undo()
                self.assertEqual(set(window.session.working_df["track_id"].astype(int)), {7})
                window.session.dirty = False
                reviewed = window.session.working_df.copy()
                with sqlite3.connect(self.cache) as db:
                    db.execute('INSERT INTO raw_detections(frame,det_index,raw_track_id,class_id,confidence,x,y,w,h) '
                               'VALUES (5,0,99,0,0.9,50,60,10,12)')
                db.close()
                window.session.set_video_info(self.video, fps=25, total_frames=10, width=640, height=480)
                window.current_frame = 5
                with patch.object(window, "sync_video_to_frame") as sync:
                    self.assertTrue(window.inference_ui.mount_cache(self.cache))
                    sync.assert_called_once()
                self.assertIsNone(window._raw_preview_cache)
                self.assertTrue(window.inference_ui.lab.active())
                self.assertEqual(window.inference_ui.lab.view, 'Raw')
                self.assertFalse(window.inference_ui.lab.debounce.isActive())
                self.assertIn('RAW', window.inference_ui.lab.hud.text())
                self.assertTrue(window.slider.property('labPreview'))
                self.assertTrue(window.tabs.isTabVisible(0))
                self.assertIn('(Raw)', window.tabs.tabText(0))
                self.assertFalse(window.right_vertical_splitter.widget(0).isHidden())
                pd.testing.assert_frame_equal(window.session.working_df, reviewed)
                base, raw_rows = window.packet_gl_dynamic_items(5, include_base=True)
                self.assertEqual(base, [])
                self.assertEqual([r['track_id'] for r in raw_rows], [99])
                from rendering.overlay_data_store import OverlayStyle
                packet = window.build_overlay_packet(5, generation=123, style=OverlayStyle(),
                    trails=None, trail_config=None, manual_points=None, dynamic_items=raw_rows,
                    use_snapshot=False, selected_uids=set(), selected_track_ids={99})
                self.assertEqual(list(packet.track_ids), [99])
                with patch.object(window, 'opengl_overlay_requested', return_value=False):
                    window.show_frame(5, frame_override=np.zeros((480, 640, 3), dtype=np.uint8))
                self.assertEqual([r['track_id'] for r in window.canvas.overlay_items], [99])
                self.assertEqual(window.frame_table.rowCount(), 1)
                window.update_ids_table()
                preview_ids = [table.item(i, 0).data(Qt.ItemDataRole.UserRole)
                               for table in window.ids_tables.values() for i in range(table.rowCount())]
                self.assertEqual(preview_ids, [99])
                window.canvas.mouseVideoDoubleClicked.emit(50, 60)
                self.assertTrue(window.inference_ui.lab.isolate_focus)
                window.update_track_table()
                self.assertEqual(window.track_table.rowCount(), 1)
                self.assertEqual(window.track_table.item(0, 0).data(Qt.ItemDataRole.UserRole + 1), 99)
                points = window.tracking_input.pickable_trail_points(visible_only=False)
                self.assertEqual(set(points[:, 0]), {99})
                pd.testing.assert_frame_equal(window.session.working_df, reviewed)
                self.assertIn('SINGLE ONLY', window.inference_ui.lab.hud.text())
                window.canvas.mouseVideoDoubleClicked.emit(500, 400)
                self.assertFalse(window.inference_ui.lab.isolate_focus)
                lab = window.inference_ui.lab
                interval = (lab.start, lab.end, lab.anchor_frame)
                with patch.object(lab.client, 'send') as send:
                    dialog = InferenceSettingsDialog(window.inference_ui)
                    self.assertEqual(lab.view, 'Raw')
                    self.assertEqual((lab.start, lab.end, lab.anchor_frame), interval)
                    self.assertFalse(lab.debounce.isActive())
                    send.assert_not_called()
                    from ui.postprocess_lab import ResultReader
                    preview_path = self.directory / 'closed-dialog-preview.sqlite'
                    with sqlite3.connect(preview_path) as db:
                        db.executescript('CREATE TABLE preview_rows(frame,track_id,det_index,data); CREATE TABLE postprocess_events(frame,track_id,det_index,data);')
                        db.execute('INSERT INTO preview_rows VALUES (5,77,0,?)', (json.dumps(dict(
                            frame=5, x=50, y=60, w=10, h=12, detected=1, **{'class': 'bee'})),))
                    db.close()
                    lab.b = ResultReader(dict(result_path=str(preview_path), video=str(self.video),
                        request_id=123, start=4, end=7, mode='local', config={}))
                    lab.source.install(lab.b)
                    lab.view = 'Mixed'
                    lab.refresh()
                    dialog.reject()
                self.assertEqual(lab.view, 'Mixed')
                self.assertIn((4, 7, (40, 190, 80), 10), window.slider.property('labBands'))
                self.assertEqual([r['track_id'] for r in lab.rows(5)], [77])
                window.update_ids_table()
                self.assertEqual([table.item(i, 0).data(Qt.ItemDataRole.UserRole)
                                  for table in window.ids_tables.values() for i in range(table.rowCount())], [77])
                pd.testing.assert_frame_equal(window.session.working_df, reviewed)
                self.assertEqual(window.file_annotation_combo.count(), 2)
                window.file_annotation_combo.setCurrentIndex(window.file_annotation_combo.findData(str(self.cache.resolve())))
                with patch.object(window, "show_frame"):
                    window.close_selected_annotation_source()
                self.assertIsNone(window.inference_ui.raw_cache)
                self.assertTrue(window.tabs.isTabVisible(0))
                self.assertFalse(window.slider.property('labPreview'))
                self.assertTrue(lab.hud.isHidden())
                self.assertFalse(window.inference_ui.cache_btn.isChecked())
                self.assertTrue(self.cache.exists())
                self.assertEqual(window.inference_preview_rows(1), [])
                pd.testing.assert_frame_equal(window.session.working_df, reviewed)
                window.inference_ui.result_path = replay_result
                with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                    window.inference_ui.load_result()
                critical.assert_not_called()
                self.assertEqual(set(window.session.working_df["track_id"].astype(int)), {9})
                self.assertEqual(Default.read_bytes(), original)
            finally:
                window.session.dirty = False
                window._recovery_enabled = False
                window.recovery_timer.stop()
                window.recovery_debounce_timer.stop()
                window.close()
                self.app.processEvents()

    def test_save_as_exports_effective_config(self):
        dialog = InferenceSettingsDialog(self.ui)
        output = self.directory / "custom.json"
        dialog.editors[("modules", "roi_similarity")][0].setChecked(True)
        with patch("ui.inference_controller.QFileDialog.getSaveFileName", return_value=(str(output), "")):
            dialog.save_as()
        self.assertTrue(json.loads(output.read_text(encoding="utf-8"))["modules"]["roi_similarity"])
        dialog.compare_scheme()
        dialog.use_scheme()
        with patch("ui.inference_dialogs.get_open_file_name", return_value=(str(output), "")):
            dialog.load_preset()
        self.assertTrue(dialog.effective_config()["modules"]["roi_similarity"])
        dialog.close()

    def test_real_qprocess_reads_final_json_without_newline(self):
        result = self.directory / "preview.csv"
        result.write_text("frame,track_id\n1,1\n", encoding="utf-8")
        payload = json.dumps({"event": "done", "csv": str(result), "rows": 1, "raw_cache": str(self.cache)})
        script = "import sys; sys.stdout.write(" + repr(payload) + "); sys.stdout.flush()"
        self.ui.raw_cache = self.cache
        with patch.object(self.main, "inference_worker_command", return_value=(sys.executable, ["-c", script])):
            self.ui.start_replay(preview=True)
        deadline = time.monotonic() + 8
        while self.ui.replay_process is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertIsNone(self.ui.replay_process)
        self.assertEqual(self.ui.result_path, result)
        self.assertIn("Done", self.ui.detail)
        self.main.load_inferred_annotations.assert_not_called()

    def test_replay_failed_start_releases_own_control_without_touching_paused_raw(self):
        raw = QProcess(self.main)
        self.main.inference_process = raw
        control = self.directory / "paused.ctl"
        control.write_text("pause", encoding="utf-8")
        self.main.inference_control_file = control
        self.ui.raw_cache = self.cache
        with patch.object(self.main, "inference_worker_command", return_value=(str(self.directory / "missing.exe"), [])):
            self.ui.start_replay(preview=True)
        deadline = time.monotonic() + 3
        while self.ui.replay_process is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertIsNone(self.ui.replay_process)
        self.assertIs(self.main.inference_process, raw)
        self.assertEqual(control.read_text(), "pause")
        self.assertIn("failed", self.ui.detail.lower())
        self.assertIn("compiled", self.ui.detail)

    def test_dialog_import_does_not_load_inference_libraries(self):
        result = subprocess.run([sys.executable, "-c", "import sys; import ui.inference_controller; "
                                 "assert 'ultralytics' not in sys.modules; assert 'torch' not in sys.modules"],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
