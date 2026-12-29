from __future__ import annotations
from core.display_settings import PROJECT_DISPLAY_STYLE_KEY
from app.i18n import tr, join_text
from ui.file_picker import get_open_file_name
from ui.help_text import help_message, set_help, input_value_tip
from app.constants import application_title
from PySide6.QtCore import QEventLoop, QThread
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QDialog
from PySide6.QtWidgets import QDialogButtonBox, QPlainTextEdit, QVBoxLayout
from PySide6.QtWidgets import QFileDialog
from PySide6.QtWidgets import QGridLayout
from PySide6.QtWidgets import QInputDialog
from ui.path_links import FilePath
from ui.widgets import QLabel
from ui.widgets import QMessageBox
from ui.widgets import QPushButton
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QStackedWidget
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid
from app.settings import save_overlay_worker_settings
from ui.export_window import ExportProgressWindow
from ui.export_window import format_elapsed
from matching.manual_track_matching import DEFAULT_VIDEO_REFERENCE, infer_manual_track_metadata
from matching.manual_track_matching import ManualAlignment
from pathlib import Path
from core.reviewer_core import V5AnnotationSession
from core.reviewer_core import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from core.reviewer_core import bout_identifier
from core.reviewer_core import read_boutlist
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int, ranges_to_text, parse_frame_ranges
from core.scale_calibration import calibration_mean_scale, declared_uniform_scale
from core.scale_calibration import calibration_to_json_value
from core.scale_calibration import compact_json as compact_scale_json
from typing import Any
from media.video_timeline import capture_picture_refs
from media.video_timeline import get_video_timeline
import copy
import cv2
import json
import math
import numpy as np
import os
import pandas as pd
import re
import sqlite3
import sys
import time
from app.config import DEFAULT_BOUTLIST_PATH, DEFAULT_INFERENCE_OUTPUT_CONFIG, INFERENCE_RESULTS_DIR, MANUAL_TRACK_EXTENSIONS, SCRIPT_DIR, BOUTLIST_PATH_FIELDS, boutlist_display_value, boutlist_path_value, boutlist_values_equal, config_path_value, expand_portable_path, resolve_boutlist_path, resolve_config_path, update_boutlist_cells_preserve_text, video_file_filter
from media.decoding import open_video_capture, probe_ffmpeg_encoders, resolve_ffmpeg_executable
from media.mpv import PlaybackState
from media.video_frame_reader import OrdinalVideoCapture
from ui.boutlist_dialog import BoutSelectDialog
from ui.file_dialogs import ExportSettingsDialog, ManualTrackMetadataDialog
from core.boutlist_edit import BoutlistEditor, BoutlistConflict
from ui.widgets import QComboBox, QLineEdit
from ui.worker_relays import AnnotationSaveGuiRelay, VideoExportGuiRelay, defer_open_window_callback
from workers.annotation_save import AnnotationSaveWorker, SaveCancelled, SaveGate
from ui.edit_commands import ProcessingInputFilter
from workers.video_export import VideoExportWorker


class FileDetailsLabel(QLabel):
    # A clipped native label keeps the text baseline, selection and context menu.
    def __init__(self, parent):
        super().__init__('', parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                     Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def setText(self, text):
        changed = self.text() != text
        if changed:
            super().setText(text)
        self.adjustSize()
        self.parentWidget().setFixedHeight(self.height())
        self.move(0 if changed else max(min(0, self.parentWidget().width() - self.width()), self.x()), 0)

    def wheelEvent(self, event):
        delta = event.pixelDelta()
        dx = (delta.x() or delta.y()) if not delta.isNull() else (event.angleDelta().x() or event.angleDelta().y()) / 2
        minimum = min(0, self.parentWidget().width() - self.width())
        self.move(max(minimum, min(0, self.x() + round(dx))), 0)
        event.accept()


class OperationsFileMixin:
    def _build_file_panel(self) -> QWidget:
        panel = QWidget()
        layout = QGridLayout(panel)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setHorizontalSpacing(5)
        layout.setVerticalSpacing(2)
        self.unit_name_label = QLabel(tr('Name:'))
        self.unit_name_edit = QLineEdit()
        self.unit_name_apply_btn = QPushButton(tr('Apply'))
        self.unit_name_sync_btn = QPushButton(tr('Sync'))
        self.unit_name_apply_btn.clicked.connect(self.apply_unit_name)
        self.unit_name_sync_btn.clicked.connect(self.sync_unit_name)
        self.unit_name_edit.returnPressed.connect(self.apply_unit_name)

        def add_file_row(row: int, label: str, callback, close_callback=None) -> tuple[QLineEdit, QLabel]:
            edit = FilePath()
            edit.setReadOnly(True)
            edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            info = FileDetailsLabel(QWidget(panel))
            btn = QPushButton(tr("Select"))
            btn.clicked.connect(callback)
            layout.addWidget(QLabel(tr(label)), row, 0)
            if label == "Video:":
                self.file_video_select_btn = btn
            if label == "Annotation:":
                self.file_annotation_select_btn = btn
                set_help(btn, help_message('operations.file.file_annotation_select_btn'))
                self.file_annotation_combo = QComboBox()
                self.file_annotation_combo.setMinimumWidth(0)
                self.file_annotation_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                self.file_annotation_stack = QStackedWidget()
                self.file_annotation_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                self.file_annotation_stack.addWidget(edit)
                self.file_annotation_stack.addWidget(self.file_annotation_combo)
                layout.addWidget(self.file_annotation_stack, row, 1)
            else:
                layout.addWidget(edit, row, 1)
            layout.addWidget(btn, row, 2)
            if close_callback is not None:
                close_btn = QPushButton(tr("Close"))
                close_btn.clicked.connect(close_callback)
                layout.addWidget(close_btn, row, 3)
            layout.addWidget(info.parentWidget(), row + 1, 1, 1, 2 if row in (0,2) else 3)
            return edit, info

        self.file_video_edit, self.file_video_info_label = add_file_row(0, "Video:", self.open_video_dialog, self.close_current_video)
        from ui.time_review import show_time_review
        self.time_review_btn = QPushButton(tr('Time'))
        self.time_review_btn.clicked.connect(lambda: show_time_review(self))
        layout.addWidget(self.time_review_btn, 1, 3)
        self.file_annotation_edit, self.file_annotation_info_label = add_file_row(2, "Annotation:", self.select_annotation_source, self.close_selected_annotation_source)
        from ui.clip_dialog import show_clip
        self.clip_btn = QPushButton(tr('Clip'))
        self.clip_btn.clicked.connect(lambda: show_clip(self))
        layout.addWidget(self.clip_btn, 3, 3)
        self.file_annotation_combo.currentIndexChanged.connect(lambda _index: self.update_file_panel())
        self.file_import_edit, self.file_import_info_label = add_file_row(4, "Import:", self.open_import_dialog, self.close_current_import)
        self.file_demo_edit = FilePath()
        self.file_demo_edit.setReadOnly(True)
        self.file_demo_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.export_btn = QPushButton(tr("Export"))
        self.export_btn.clicked.connect(self.open_export_settings_dialog)
        from ui.reviewer_api import ReviewerAPI
        from ui.script_dialog import show_script_dialog
        from ui.reviewer_bridge import show_mcp_dialog, set_mcp_enabled
        self.reviewer_api = ReviewerAPI(self)
        self.mcp_dialog = self.ai_dialog = None
        self.mcp_btn.clicked.connect(lambda: show_mcp_dialog(self))
        self.mcp_enable_check.toggled.connect(lambda enabled: set_mcp_enabled(self, enabled))
        set_mcp_enabled(self, self.mcp_enable_check.isChecked())

        self.script_dialog = None
        self.script_btn = QPushButton(tr("Script"))
        self.script_btn.clicked.connect(lambda: show_script_dialog(self))
        self.file_demo_info_label = FileDetailsLabel(QWidget(panel))
        layout.addWidget(QLabel(tr("Demonstrate:")), 6, 0)
        layout.addWidget(self.file_demo_edit, 6, 1)
        layout.addWidget(self.export_btn, 6, 2)
        layout.addWidget(self.script_btn, 6, 3)
        layout.addWidget(self.file_demo_info_label.parentWidget(), 7, 1, 1, 3)
        layout.addWidget(self.unit_name_label, 8, 0)
        layout.addWidget(self.unit_name_edit, 8, 1)
        layout.addWidget(self.unit_name_apply_btn, 8, 2)
        layout.addWidget(self.unit_name_sync_btn, 8, 3)
        layout.setColumnStretch(1, 1)
        for control_name in [
            "ids_check",
            "confidence_check",
            "box_shape_check",
            "point_shape_check",
            "axis_check",
            "trail_before_check",
            "before_trail_simple_check",
            "trail_after_check",
            "after_trail_simple_check",
            "camera_motion_enable_check",
            "camera_motion_marker_check",
            "camera_motion_hud_check",
            "camera_canvas_expand_check",
        ]:
            control = getattr(self, control_name, None)
            if isinstance(control, QCheckBox):
                control.toggled.connect(lambda _checked=False: self.update_file_panel())
        self.update_file_panel()
        return panel

    def format_duration_hms(self, seconds: float) -> str:
        if not math.isfinite(float(seconds)) or seconds < 0:
            return "00:00:00.000"
        total_ms = int(round(float(seconds) * 1000.0))
        ms = total_ms % 1000
        total_s = total_ms // 1000
        s = total_s % 60
        total_min = total_s // 60
        m = total_min % 60
        h = total_min // 60
        return tr('Duration: {v0:02d}:{v1:02d}:{v2:02d}.{v3:03d}', v0=(h), v1=(m), v2=(s), v3=(ms))

    def video_rate_and_scan(self):
        from media.export_clock import decoded_picture_rate, source_scan_info

        video = self.session.video_path
        index = getattr(self, 'video_pts_index', None)
        pts = getattr(index, 'pts', ())
        scan, sampled_rate = None, None
        if video:
            ffmpeg = str(self.settings.value('export/ffmpeg_path', 'ffmpeg')).strip() or 'ffmpeg'
            scan, sampled_rate = source_scan_info(resolve_ffmpeg_executable(ffmpeg) or ffmpeg, video)
        fps = decoded_picture_rate(pts, sampled_rate or self.session.fps)
        return fps, scan

    def file_video_info_text(self) -> str:
        if self.session.video_path is None:
            return tr("Annotation only") if self.session.annotation_path is not None else ""
        frames = int(self.session.total_frames or self.session.max_frame or 0)
        fps, scan = self.video_rate_and_scan()
        duration = frames / fps
        scan_text = (f' ({2*fps:.5g}i)' if scan == 'i' else f' ({fps:.5g}p)' if scan == 'p'
                     else f" ({tr('Mixed scan')})" if scan == 'mixed' else '')
        width = max(0, int(self.session.width or 0))
        height = max(0, int(self.session.height or 0))
        resolution = f",  {width}*{height}" if width > 0 and height > 0 else ""
        return (
            tr(' {v0} frames,  {v1},  FPS: {v2:.3f}{v3}', v0=(frames), v1=(self.format_duration_hms(duration)), v2=(fps), v3=(scan_text + resolution))
            if math.isfinite(fps)
            else tr('  {v0} frames{v1}', v0=(frames), v1=(resolution))
        )

    def file_annotation_info_text(self) -> str:
        if self.file_annotation_combo.currentData(Qt.ItemDataRole.UserRole+1):
            return ""
        source = self.file_annotation_combo.currentData() or self.session.annotation_path
        if not source:
            return ""
        path = Path(source)
        try:
            signatures = []
            for candidate in (path, Path(str(path)+'-wal')):
                stat = candidate.stat() if candidate.is_file() else None
                signatures.append((stat.st_mtime_ns, stat.st_size) if stat else None)
            key = (str(path.resolve()), *signatures)
            if getattr(self, '_file_annotation_info_key', None) == key:
                return self._file_annotation_info_cache
        except (OSError, ValueError, sqlite3.Error):
            return ""
        task = getattr(self, '_file_annotation_summary_job', None)
        if task is None or task[0] != key:
            if task is not None:
                task[1].cancel()
            from core.annotation_store import annotation_file_summary
            from workers.document_load import DocumentLoadJob
            job = DocumentLoadJob(lambda cancelled: annotation_file_summary(path, cancelled=cancelled))
            self._file_annotation_summary_job = (key, job)
            if not hasattr(self, '_file_annotation_summary_timer'):
                self._file_annotation_summary_timer = QTimer(self)
                self._file_annotation_summary_timer.setInterval(30)
                self._file_annotation_summary_timer.timeout.connect(self.finish_file_summary)
            self._file_annotation_summary_timer.start()
            self.set_background_progress('saved-annotation-info', tr('Loading saved annotation information...'))
            job.start()
        return ""

    def finish_file_summary(self):
        key, job = self._file_annotation_summary_job
        if not job.done.is_set():
            return
        self._file_annotation_summary_timer.stop()
        self._file_annotation_summary_job = None
        if self._closing:
            return
        self.set_background_progress('saved-annotation-info')
        if job.error is not None or job.result is None:
            return
        counts = job.result
        self._file_annotation_info_cache = tr(
            ' {v0} frames,  {v1} rows,  {v2} IDs  (bee {v3}, hornet {v4})',
            v0=counts['frames'], v1=counts['rows'], v2=counts['ids'],
            v3=counts['bee_ids'], v4=counts['hornet_ids'])
        self._file_annotation_info_key = key
        if self.command_mode_tabs.currentWidget() is self.file_tab_widget:
            self.update_file_panel()

    def file_import_info_text(self) -> str:
        if self.pose_panel.external_path:
            return tr("Read-only") + " · " + str(self.pose_panel.external_path)
        rows = self.manual_track_rows()
        if rows.empty:
            return ""
        frames = int(pd.to_numeric(rows.get("manual_frame_aligned"), errors="coerce").dropna().nunique())
        points = int(len(rows))
        names = rows.get("manual_track_name", pd.Series(dtype=str)).astype(str)
        tracks = int(names.replace("", np.nan).dropna().nunique())
        grouped = rows.groupby(names, dropna=False)
        bee_tracks = 0
        hornet_tracks = 0
        for _name, group in grouped:
            cls_values = {str(v).strip().lower() for v in group.get("class", pd.Series(dtype=str)).dropna().tolist()}
            if "bee" in cls_values:
                bee_tracks += 1
            if "hornet" in cls_values:
                hornet_tracks += 1
        fps = safe_float(self.manual_metadata.get("trk_fps", self.manual_metadata.get("fps", math.nan)), math.nan)
        fps_text = tr('FPS: {v0:.3f}', v0=(fps)) if math.isfinite(fps) and fps > 0 else ""
        return tr(' {v0} frames,  {v1} points,  {v2} tracks  (bee {v3}, hornet {v4}),  {v5}', v0=(frames), v1=(points), v2=(tracks), v3=(bee_tracks), v4=(hornet_tracks), v5=(fps_text))

    def file_export_info_text(self) -> str:
        encoder = str(self.settings.value("export/encoder", "libx264") or "libx264").strip()
        preset = str(self.settings.value("export/preset", "medium") or "medium").strip()
        quality = str(self.settings.value("export/quality", "26")).strip()
        overlays: list[str] = []

        def checked(name: str) -> bool:
            widget = getattr(self, name, None)
            return bool(isinstance(widget, QCheckBox) and widget.isChecked())

        if checked("trail_before_check"):
            overlays.append("Trail Before (simple)" if checked("before_trail_simple_check") else "Trail Before")
        if checked("trail_after_check"):
            overlays.append("Trail After (simple)" if checked("after_trail_simple_check") else "Trail After")
        if checked("axis_check"):
            overlays.append("Axis")
        if checked("box_shape_check"):
            overlays.append("Box")
        if checked("point_shape_check"):
            overlays.append("Point")
        if checked("ids_check"):
            overlays.append("IDs")
        if checked("confidence_check"):
            overlays.append("Confidence")
        panel = self.pose_panel
        if ('pose_json' in self.session.working_df or panel.external_path) and any(
                item.isChecked() for item in (panel.points,panel.edges,panel.arrow,panel.names,panel.scores)):
            overlays.append("Pose")
        camera_enabled = checked("camera_motion_enable_check")
        if camera_enabled and checked("camera_motion_marker_check"):
            overlays.append("Anchor")
        if camera_enabled and checked("camera_motion_hud_check"):
            overlays.append("Anchor HUD")
        if self.camera_canvas_mode() == 'fixed_canvas':
            overlays.append("Fixed canvas")
        overlay_text = join_text(", ", (tr(label) for label in overlays)) if overlays else tr("none")
        return tr(' OVERLAY: {v0};  EXPORT: {v1} ({v2}), CRF={v3}', v0=(overlay_text), v1=(encoder), v2=(preset), v3=(quality))

    def update_file_panel(self) -> None:
        queue = getattr(self, 'external_review_queue', None)
        if queue is not None:
            queue.table.viewport().update()
        if not hasattr(self, "file_video_edit"):
            return
        if not hasattr(self, 'file_tab_widget') or self.command_mode_tabs.currentWidget() is not self.file_tab_widget:
            return
        self.refresh_unit_name()
        video_text = self.display_file_path(self.session.video_path)
        annotation_text = self.display_file_path(self.session.last_saved_path or self.session.annotation_path)
        if self.session.dirty:
            annotation_text = (annotation_text + " (" + tr("To be saved") + ")") if annotation_text else tr("To be saved")
        import_text = self.display_file_path(self.pose_panel.external_source or self.manual_track_path)
        demo_text = self.display_file_path(getattr(self, "last_export_path", ""))
        if self.session.working_df.empty:
            demo_text = ""
        elif not demo_text:
            demo_text = tr("To be saved")
        self.file_video_edit.setText(video_text)
        self.file_annotation_edit.setText(annotation_text)
        from core.annotation_import import source_entries
        revision = self.session.navigation_revision
        if getattr(self, '_file_sources_revision', None) != revision:
            self._file_sources_cache = source_entries(self.session.working_df)
            self._file_sources_revision = revision
        sources = list(self._file_sources_cache)
        cache = getattr(getattr(self, "inference_ui", None), "raw_cache", None)
        if cache is not None and not any(source and Path(source).resolve() == Path(cache).resolve() for source, count in sources):
            sources.append((str(cache), None))
        selected = self.file_annotation_combo.currentData()
        self.file_annotation_combo.blockSignals(True)
        self.file_annotation_combo.clear()
        for source, count in sources:
            label = (self.display_file_path(source) + " (" + tr("Raw cache") + ")") if count is None else (
                self.display_file_path(source) or tr("Unsaved annotations"))
            self.file_annotation_combo.addItem(label, source)
            self.file_annotation_combo.setItemData(self.file_annotation_combo.count()-1, count is None, Qt.ItemDataRole.UserRole+1)
        self.file_annotation_combo.setCurrentIndex(max(0, self.file_annotation_combo.findData(selected)))
        self.file_annotation_combo.blockSignals(False)
        self.file_annotation_stack.setCurrentIndex(1 if len(sources) > 1 else 0)
        if len(sources) == 1:
            self.file_annotation_edit.setText(
                (self.display_file_path(sources[0][0]) + " (" + tr("Raw cache") + ")") if sources[0][1] is None else
                annotation_text or self.display_file_path(sources[0][0]) or tr("Unsaved annotations"))
        input_value_tip(self.file_annotation_combo)
        self.file_import_edit.setText(import_text)
        self.file_demo_edit.setText(demo_text)
        self.file_video_info_label.setText(tr(self.file_video_info_text()))
        self.file_annotation_info_label.setText(tr(self.file_annotation_info_text()))
        self.clip_btn.setEnabled(bool(self.session.video_path) and Path(self.session.video_path).suffix.lower() not in IMAGE_EXTENSIONS)
        self.file_import_info_label.setText(tr(self.file_import_info_text()))
        self.file_demo_info_label.setText(tr(self.file_export_info_text()))

    def remembered_dir(self, key: str, fallback: Path) -> str:
        path = resolve_config_path(self.settings.value(key, config_path_value(fallback)), fallback)
        return str(path if path.exists() else fallback)

    def remember_dir(self, key: str, path: str | Path) -> None:
        try:
            folder = Path(path)
            if folder.is_file() or folder.suffix:
                folder = folder.parent
            if folder:
                self.settings.setValue(key, config_path_value(folder))
                self.settings.sync()
        except Exception:
            pass

    def dragEnterEvent(self, event) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:  # noqa: N802
        if self.annotation_commit_busy():
            return
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.is_dir():
                from inference.inference_artifacts import final_result_files
                candidates = final_result_files(path)
                chosen = self.choose_matching_annotation_path(path, candidates)
                if chosen:
                    self.import_annotation_dialog(chosen)
                elif not candidates:
                    QMessageBox.information(self, tr("No final result"), tr("This folder has no completed annotation database. Use Choose raw to preview a raw-only cache."))
            elif path.suffix.lower() in {".csv", ".sqlite", ".sqlite3", ".db"}:
                self.import_annotation_dialog(path)
            elif path.suffix.lower() in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS:
                if self.confirm_save_if_dirty("opening another video"):
                    self.load_video(path, replace_bout=True)
            elif path.suffix.lower() in MANUAL_TRACK_EXTENSIONS:
                self.open_manual_track_with_metadata_dialog(path)
        event.acceptProposedAction()

    def open_video_dialog(self) -> None:
        if self.annotation_commit_busy():
            return
        current = self.session.video_path
        start = str(current) if current and Path(current).is_file() else self.remembered_dir("paths/last_video_dir", SCRIPT_DIR)
        path, _ = get_open_file_name(self, tr("Open source video"), start, video_file_filter(images=True))
        if path:
            self.remember_dir("paths/last_video_dir", path)
            if self.confirm_save_if_dirty("opening another video"):
                self.load_video(Path(path), replace_bout=True)

    def open_annotation_dialog(self, *, initial_source=None) -> None:
        if self.annotation_commit_busy():
            return
        current = initial_source or self.session.annotation_path
        start = str(current) if current and Path(current).is_file() else self.remembered_dir("paths/last_csv_dir", INFERENCE_RESULTS_DIR)
        path, _ = get_open_file_name(self, tr("Open Annotation"), start, tr("Annotation files (*.csv *.sqlite *.sqlite3 *.db);;All files (*.*)"))
        if path:
            self.remember_dir("paths/last_csv_dir", path)
            self.import_annotation_dialog(Path(path))

    def select_annotation_source(self) -> None:
        if self.annotation_commit_busy():
            return
        source = self.file_annotation_combo.currentData()
        if source and self.file_annotation_combo.currentData(Qt.ItemDataRole.UserRole+1):
            self.inference_ui.choose_cache()
            return
        self.open_annotation_dialog(initial_source=source)

    def close_selected_annotation_source(self) -> None:
        if self.annotation_commit_busy():
            return
        source = self.file_annotation_combo.currentData()
        if source and self.file_annotation_combo.currentData(Qt.ItemDataRole.UserRole+1):
            self.inference_ui.clear_cache()
            self.show_frame(self.current_frame)
            return
        if source is None:
            self.close_current_annotation()
            return
        if not self.finish_tracking():
            return
        if QMessageBox.question(self, tr("Close source"), tr("Remove this source's rows, including edits, from the current review?\n{v0}\n\nOther sources remain. Undo restores the rows. No disk file is deleted.", v0=(source or 'Unsaved annotations')),
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        from core.annotation_import import remove_source_command
        command = remove_source_command(self.session.working_df, source)
        self.confirm_and_apply(command, confirm=False, preview_override=command.note)
        self.update_file_panel()

    @staticmethod
    def is_raw_cache_file(path: Path) -> bool:
        from core.annotation_store import SQLITE_SUFFIXES, is_result_database, metadata
        return path.suffix.lower() in SQLITE_SUFFIXES and (
            not is_result_database(path) or metadata(path).get('has_reviewed') is False)

    def import_annotation_dialog(self, path: Path) -> None:
        if self.annotation_commit_busy():
            return
        if self.is_raw_cache_file(path):
            self.inference_ui.mount_cache(path)
            return
        if not self.finish_tracking():
            return
        if self.session.annotation_path is None and self.session.working_df.empty and not self.session.dirty:
            self.load_annotation(path)
            return
        box = QMessageBox(self)
        box.setProperty('reviewerPrompt',True)
        box.setWindowTitle(tr("Import annotation database"))
        box.setText(tr('Import {v0} into this review?', v0=(path.name)))
        box.setInformativeText(tr("Append keeps current annotations and assigns new IDs to conflicts. "
                               "Sources must use the same video, frame numbering and pixel coordinates. "
                               "The import can be undone; Save As exports the combined annotations.\n\n"
                               "Replace opens the selected file and its saved history."))
        append = box.addButton(tr("Append"), QMessageBox.ButtonRole.AcceptRole)
        replace = box.addButton(tr("Replace"), QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        if box.clickedButton() is replace:
            if self.confirm_save_if_dirty("replacing annotations"):
                self.load_annotation(path)
        elif box.clickedButton() is append:
            from core.annotation_import import csv_append_command
            try:
                command, remap = csv_append_command(path, self.session.working_df, raw_source_id=self.session.metadata.get('raw_source_id'))
                if self.confirm_and_apply(command, confirm=False, preview_override=f"Append {path.name}"):
                    self.update_file_panel()
                    count = sum(old != new for old, new in remap.items())
                    self.statusBar().showMessage(tr('Appended {v0}; {v1} conflicting IDs reassigned. Save As to export combined results.', v0=(path.name), v1=(count)))
            except Exception as exc:
                QMessageBox.warning(self, tr("Annotation import failed"), tr(str(exc)))

    def open_import_dialog(self) -> None:
        if not self.annotation_commit_busy():
            self.pose_panel.open_import()

    def find_bout_metadata_for_manual_path(self, manual_path: Path) -> dict[str, Any]:
        configured = resolve_config_path(
            self.default_boutlist_edit.text().strip() if hasattr(self, "default_boutlist_edit") else "",
            DEFAULT_BOUTLIST_PATH,
        )
        candidates = [configured, DEFAULT_BOUTLIST_PATH]
        seen: set[Path] = set()
        for boutlist_path in candidates:
            try:
                boutlist_path = Path(boutlist_path).resolve()
            except Exception:
                boutlist_path = Path(boutlist_path)
            if boutlist_path in seen or not boutlist_path.exists():
                continue
            seen.add(boutlist_path)
            table = self.read_mapped_boutlist(boutlist_path)
            if table.empty:
                continue
            manual_abs = Path(os.path.expandvars(str(manual_path))).expanduser()
            try:
                manual_abs = manual_abs.resolve()
            except Exception:
                pass
            manual_name = manual_abs.name.lower()
            manual_stem = manual_abs.stem.lower()
            best: tuple[int, dict[str, Any]] | None = None
            for _, row in table.iterrows():
                score = 0
                for column in ["manual_track_file", "trk_file"]:
                    raw_text = str(row.get(column, "")).strip()
                    if not raw_text:
                        continue
                    raw_path = Path(os.path.expandvars(raw_text)).expanduser()
                    path_candidates = [raw_path]
                    if not raw_path.is_absolute():
                        path_candidates.extend([boutlist_path.parent / raw_path, SCRIPT_DIR / raw_path, SCRIPT_DIR / raw_path.name])
                    for candidate in path_candidates:
                        try:
                            resolved = candidate.resolve()
                        except Exception:
                            resolved = candidate
                        if str(resolved).lower() == str(manual_abs).lower():
                            score = max(score, 120 if column == "manual_track_file" else 110)
                        if candidate.name.lower() == manual_name:
                            score = max(score, 90 if column == "manual_track_file" else 80)
                        if candidate.stem.lower() == manual_stem:
                            score = max(score, 70)
                if score and (best is None or score > best[0]):
                    best = (score, {str(k): v for k, v in row.to_dict().items()})
            if best is not None:
                return best[1]
        return {}

    def manual_track_defaults_for_path(self, path: Path) -> dict[str, Any]:
        from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS

        defaults = dict(self.session.metadata)
        bout_meta = self.find_bout_metadata_for_manual_path(Path(path))
        has_bout_meta = bool(bout_meta)
        if bout_meta:
            defaults.update(bout_meta)
        project_alignment = {key: self.session.metadata[key] for key in MATCH_ALIGNMENT_FIELDS
                             if self.session.annotation_path is not None and key in self.session.metadata}
        defaults.update(project_alignment)
        defaults.setdefault("fps", self.session.fps)
        defaults.setdefault("scale_px_per_cm", self.session.scale_px_per_cm)
        if safe_int(self.session.width, None):
            defaults.setdefault("target_width", int(self.session.width))
            defaults.setdefault("resolution_width", int(self.session.width))
            defaults.setdefault("video_width", int(self.session.width))
        if safe_int(self.session.height, None):
            defaults.setdefault("target_height", int(self.session.height))
            defaults.setdefault("resolution_height", int(self.session.height))
            defaults.setdefault("video_height", int(self.session.height))
        try:
            infer_defaults = dict(defaults)
            if not has_bout_meta:
                for stale_key in ["trk_reverse", "trk_capture_frame"]:
                    infer_defaults.pop(stale_key, None)
            inferred = infer_manual_track_metadata(Path(path), infer_defaults)
            for key, value in inferred.items():
                existing = defaults.get(key, "")
                if key not in project_alignment and (
                    (not has_bout_meta and key in {"trk_reverse", "trk_capture_frame", "trk_align_first_frame", "trk_align_last_frame", "trk_fps"})
                    or existing is None or str(existing).strip() == ""
                ):
                    defaults[key] = value
        except Exception as exc:
            QMessageBox.warning(self, tr("Manual track metadata"), tr('Could not infer metadata from this track file before opening:\n{v0}\n\nYou can still enter timing values manually.', v0=(exc)))
        if 'trk_video_reference' in self.session.working_info_points:
            defaults['trk_video_reference'] = self.session.working_info_points['trk_video_reference']
        return self.live_manual_marker_metadata(defaults)

    def open_manual_track_with_metadata_dialog(self, path: Path) -> None:
        defaults = self.manual_track_defaults_for_path(Path(path))
        dialog = ManualTrackMetadataDialog(defaults, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        meta = dict(defaults)
        meta.update(dialog.metadata())
        reference = meta['trk_video_reference']
        if (self.session.annotation_path or self.session.video_path) and reference != self.session.working_info_points.get(
                'trk_video_reference', DEFAULT_VIDEO_REFERENCE):
            self.commit_info_points({'trk_video_reference': reference}, note='Set video alignment reference', sync=False)
        self.load_manual_track(Path(path), metadata_override=meta)

    def open_review_queue_dialog(self) -> None:
        if self.annotation_commit_busy() or self.annotation_save_thread is not None:
            return
        from app.review_launch import open_review_queue
        start = self.remembered_dir("paths/last_boutlist_dir", SCRIPT_DIR)
        name, _ = get_open_file_name(self, tr("Open Review queue"), start, tr("CSV files (*.csv)"))
        if not name:
            return
        try:
            open_review_queue(self, Path(name))
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr("Cannot open review queue"), tr(str(exc)))

    def open_boutlist_dialog(self) -> None:
        force_choose = bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        review_target = getattr(self.session, 'review_queue_target', None)
        configured = review_target[1] if review_target is not None else None
        configured = configured or resolve_config_path(self.default_boutlist_edit.text().strip() if hasattr(self, "default_boutlist_edit") else "", DEFAULT_BOUTLIST_PATH)
        if configured.exists() and not force_choose:
            path = str(configured)
        else:
            path, _ = get_open_file_name(self, tr("Open boutlist CSV"), str(configured) if configured.is_file() else self.remembered_dir("paths/last_boutlist_dir", SCRIPT_DIR), "CSV files (*.csv);;All files (*.*)")
            if not path:
                return
            if hasattr(self, "default_boutlist_edit"):
                self.default_boutlist_edit.setText(self.display_file_path(path))
        self.show_boutlist_path(path)

    def show_boutlist_path(self, path):
        self.remember_dir("paths/last_boutlist_dir", str(path))
        try:
            path = Path(path).resolve()
            editor = self._boutlist_editors.get(path)
            if editor is None:
                editor = self._boutlist_editors[path] = BoutlistEditor(path)
            dialog = getattr(self, 'boutlist_dialog', None)
            if dialog is not None and dialog.editor is editor:
                if not dialog.refresh():
                    return
            else:
                if dialog is not None:
                    if not dialog.flush_editor():
                        return
                    dialog.reject()
                    dialog.deleteLater()
                editor.reload()
                source_table = pd.DataFrame(editor.rows, columns=editor.columns)
                if source_table.empty:
                    QMessageBox.warning(self, tr("Empty boutlist"), tr("No rows found."))
                    return
                dialog = BoutSelectDialog(source_table, self, editor=editor)
                self.boutlist_dialog = dialog
                dialog.openRequested.connect(lambda source=dialog: self.open_selected_bout(source))
                dialog.cellSaved.connect(lambda row, column, value, source=dialog: self.boutlist_cell_saved(source, row))
            try:
                table = self.read_mapped_boutlist(path)
                current_row = self.locate_current_boutlist_row(table, allow_changed=True)
            except ValueError:
                # The raw table must remain editable while related metadata cells are being corrected.
                current_row = None
            if dialog.isMinimized():
                dialog.showNormal()
            else:
                dialog.show()
            dialog.center_source_row(current_row)
            dialog.raise_()
            dialog.activateWindow()
        except Exception as exc:
            QMessageBox.critical(self, tr("Boutlist failed"), tr(str(exc)))

    def boutlist_cell_saved(self, dialog, row_index):
        if (getattr(self, 'selected_boutlist_path', None) == dialog.editor.path
                and getattr(self, 'selected_boutlist_row_index', None) == row_index):
            from core.boutlist_fields import canonical_columns
            table = canonical_columns(dialog.boutlist, self._boutlist_field_mapping)
            self.selected_boutlist_row_snapshot = table.iloc[row_index].to_dict()

    def refresh_boutlist_editor(self, path, *, trusted=True):
        """Notify the text editor of a successful in-application metadata sync."""
        path = Path(path).resolve()
        editor = self._boutlist_editors.get(path)
        if editor is not None:
            dialog = getattr(self, 'boutlist_dialog', None)
            if dialog is not None and dialog.editor is editor:
                dialog.refresh(trusted=trusted)
            else:
                editor.reload(trusted=trusted)

    def open_selected_bout(self, dialog):
        if self.annotation_commit_busy():
            return
        if dialog.selected_index is None:
            return
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        try:
            path = dialog.editor.path
            table = self.read_mapped_boutlist(path)
            if ((getattr(self, '_bout_is_open', True) or getattr(self.session, 'annotation_path', None)
                 or self.session.video_path)
                    and getattr(self, 'selected_boutlist_path', None) in (None, path)
                    and self.locate_current_boutlist_row(table, allow_changed=True) == dialog.selected_index):
                return
            if not self.confirm_save_if_dirty("opening another bout"):
                return
            row = table.iloc[dialog.selected_index]
            video = self.resolve_video_from_boutlist(str(row.get("origin_video_file", "")).strip(), path)
            preserve_browse = (video is not None and self.session.video_path is not None
                               and video.resolve() == Path(self.session.video_path).resolve())
            self.reset_loaded_bout_state(refresh_ui=False, preserve_browse=preserve_browse)
            generation=getattr(self,'_document_load_generation',0)
            self.session.boutlist_path = path
            self.pending_bout_metadata = row.to_dict()
            self.pending_bout_metadata["bout_id"] = bout_identifier(row)
            self.selected_boutlist_path = path
            self.selected_boutlist_row_index = int(dialog.selected_index)
            self.selected_boutlist_row_snapshot = row.to_dict()
            annotation_name = str(row.get("annotation_file", "")).strip()
            annotation_path = self.resolve_annotation_from_boutlist(annotation_name, path)
            if video and video.exists():
                self.load_video(video, auto_open_csv=False, preserve_browse=preserve_browse)
            if generation != getattr(self,'_document_load_generation',0):
                return
            if annotation_name and annotation_path and annotation_path.exists():
                if self.is_raw_cache_file(annotation_path):
                    self.inference_ui.mount_cache(annotation_path)
                else:
                    self.load_annotation(annotation_path, metadata_override=row.to_dict(),
                                         preserve_manual=False, from_boutlist=True)
                if generation != getattr(self,'_document_load_generation',0):
                    return
                trk_path = self.resolve_trk_from_boutlist(str(row.get("manual_track_file", "")).strip(), path)
                restored_track = self.manual_track_path if getattr(self.session, '_restored_undo_history', False) else None
                if trk_path and trk_path.exists() and (restored_track is None or restored_track.resolve() != trk_path.resolve()):
                    track_metadata = row.to_dict()
                    track_metadata.update(self.saved_match_metadata())
                    self.load_manual_track(trk_path, metadata_override=track_metadata, quiet=True)
            elif annotation_name:
                QMessageBox.warning(self, tr("Annotation file not found"), tr('Could not find annotation file: {v0}', v0=(annotation_name)))
            self._bout_is_open=True
            self._last_bout_selection=(self.selected_boutlist_path,self.selected_boutlist_row_index,self.selected_boutlist_row_snapshot)
        except Exception as exc:
            QMessageBox.critical(self, tr("Boutlist failed"), tr(str(exc)))

    def unit_name_key(self):
        meta = {**self.session.metadata, **self.session.working_info_points}
        keys = ('bout_id', 'trial_id')
        mapped = [key for key in keys if self._boutlist_field_mapping.get(key)]
        for key in getattr(self.session, '_unit_name_boutlist_fields', ()):
            if key in mapped:
                return key
        return next((key for key in mapped if meta.get(key)),
                    mapped[0] if mapped else next((key for key in keys if meta.get(key)), 'trial_id'))

    def refresh_unit_name(self):
        key = self.unit_name_key()
        value = bout_identifier({**self.session.metadata, **self.session.working_info_points})
        identity = (self.session, self.session.annotation_path, self.session.video_path, key, value)
        if getattr(self, '_unit_name_loaded', None) != identity:
            self.unit_name_edit.setText(value)
            self._unit_name_loaded = identity
        column = self._boutlist_field_mapping.get(key, '')
        self.unit_name_label.setText(column + ':' if column else tr('Name:'))
        enabled = bool(self.session.video_path or self.session.annotation_path or not self.session.working_df.empty)
        self.unit_name_edit.setEnabled(enabled)
        self.unit_name_apply_btn.setEnabled(enabled)
        self.unit_name_sync_btn.setEnabled(enabled and bool(column))

    def apply_unit_name(self):
        if self.annotation_commit_busy():
            return
        from core.reviewer_core import EditCommand
        name = self.unit_name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, tr('Name'), tr('Enter a name.'))
            return False
        key = self.unit_name_key()
        meta = {**self.session.metadata, **self.session.working_info_points}
        current = bout_identifier(meta)
        if name == current:
            return True
        if not self.prepare_for_annotation_edit():
            return False
        keys = [field for field in ('bout_id', 'trial_id') if field == key or field in meta]
        for field in keys:
            self.session.working_info_points.setdefault(field, str(meta.get(field, current) or ''))
            self.session.info_points.setdefault(field, self.session.working_info_points[field])
        command = EditCommand('set_info_points', {'values': dict.fromkeys(keys, name)}, note=f'Rename {current} to {name}')
        self.session.add_command(command)
        self.after_model_changed(command.note, command=command)
        self.refresh_unit_name()
        return True

    def sync_unit_name(self):
        if self.apply_unit_name():
            meta = {**self.session.metadata, **self.session.working_info_points}
            keys = [key for key in getattr(self.session, '_unit_name_boutlist_fields', ())]
            keys = [key for key in keys if self._boutlist_field_mapping.get(key)] or [self.unit_name_key()]
            self.prompt_update_boutlist_fields(dict.fromkeys(keys, bout_identifier(meta)),
                reason=tr('Sync name'), notify_no_changes=True)

    def update_window_title(self) -> None:
        self.refresh_pending_project_state()
        label = ""
        meta = {**self.session.metadata, **self.session.working_info_points}
        bout_id = bout_identifier(meta)
        if bout_id and bout_id.lower() != "nan":
            label = f"Current Bout: {bout_id}"
        elif self.session.video_path:
            label = self.session.video_path.stem
        elif self.session.annotation_path:
            label = self.session.annotation_path.stem
        suffix = f" - {label}" if label else ""
        dirty = " *" if self.session.dirty else ""
        self.setWindowTitle(tr('{v0}{v1}{v2}', v0=(application_title()), v1=(suffix), v2=(dirty)))
        self.update_file_panel()

    def resolve_video_from_boutlist(self, video_name: str, boutlist_path: Path) -> Path | None:
        value = expand_portable_path(video_name)
        if not value:
            return None
        raw = Path(value)
        candidates = [resolve_boutlist_path(video_name, boutlist_path)]
        if not raw.is_absolute():
            candidates.append(SCRIPT_DIR / raw.name)
        for candidate in candidates:
            if candidate is not None and candidate.exists():
                return candidate
        return None

    def resolve_annotation_from_boutlist(self, annotation_name: str, boutlist_path: Path | None = None) -> Path | None:
        value = expand_portable_path(annotation_name)
        if not value:
            return None
        raw = Path(value)
        candidates = [resolve_boutlist_path(annotation_name, boutlist_path)]
        if not raw.is_absolute():
            candidates.extend((INFERENCE_RESULTS_DIR / raw, SCRIPT_DIR / DEFAULT_INFERENCE_OUTPUT_CONFIG / raw,
                               SCRIPT_DIR / "detection_results" / raw))
        stem = raw.stem
        merged = SCRIPT_DIR / f"{stem}_manual_merged.csv"
        if raw.suffix.lower() == ".csv" and merged.exists():
            return merged
        for candidate in candidates:
            if candidate is not None and candidate.exists():
                return candidate
        return None

    def resolve_trk_from_boutlist(self, trk_name: str, boutlist_path: Path | None = None) -> Path | None:
        value = expand_portable_path(trk_name)
        if not value:
            return None
        raw = Path(value)
        candidates = [resolve_boutlist_path(trk_name, boutlist_path)]
        if not raw.is_absolute():
            candidates.extend((INFERENCE_RESULTS_DIR / raw, SCRIPT_DIR / DEFAULT_INFERENCE_OUTPUT_CONFIG / raw,
                               SCRIPT_DIR / "detection_results" / raw, SCRIPT_DIR / raw.name))
        for candidate in candidates:
            if candidate is not None and candidate.exists():
                return candidate
        return None

    def choose_default_boutlist(self) -> None:
        path, _ = get_open_file_name(self, tr("Choose default boutlist CSV"), str(resolve_config_path(self.default_boutlist_edit.text(), DEFAULT_BOUTLIST_PATH)), "CSV files (*.csv);;All files (*.*)")
        if path:
            self.default_boutlist_edit.setText(self.display_file_path(path))
            self.remember_dir("paths/last_boutlist_dir", path)

    def configured_boutlist_path(self, *, project=True) -> Path | None:
        review_target = getattr(self.session, 'review_queue_target', None)
        if project and review_target is not None and review_target[1] is not None:
            return review_target[1]
        text = self.default_boutlist_edit.text().strip() if hasattr(self, "default_boutlist_edit") else ""
        path = resolve_config_path(text, DEFAULT_BOUTLIST_PATH)
        if path.is_file():
            return path
        if not project:
            return None
        session_path = Path(getattr(self.session, "boutlist_path", "") or "")
        return session_path if session_path.is_file() else None

    def clear_open_boutlist_row(self):
        self.pending_bout_metadata = None
        self.selected_boutlist_path = None
        self.selected_boutlist_row_index = None
        self.selected_boutlist_row_snapshot = None
        self._bout_is_open = False
        if self.boutlist_dialog is not None:
            self.boutlist_dialog.table.set_open_source_row(None)

    def locate_current_boutlist_row(self, table: pd.DataFrame, *, allow_changed=False) -> int | None:
        self._ambiguous_boutlist_rows = []
        if table.empty:
            return None
        selected_path = getattr(self, "selected_boutlist_path", None)
        selected_index = getattr(self, "selected_boutlist_row_index", None)
        if selected_path is not None and selected_index is not None:
            source_path = table.attrs.get("source_path")
            if source_path is None or Path(source_path).resolve() != selected_path:
                return None
            snapshot = getattr(self, "selected_boutlist_row_snapshot", None)
            if not snapshot:
                return None
            from core.boutlist_fields import BOUTLIST_FIELDS
            columns = [key for key in snapshot if key in table.columns]

            def matches(index, keys):
                return bool(keys) and all(
                    boutlist_values_equal(key, table.at[index, key], snapshot[key], selected_path)
                    if key in BOUTLIST_FIELDS else str(table.at[index, key]) == str(snapshot[key])
                    for key in keys)

            if selected_index in table.index and matches(selected_index, columns):
                return selected_index
            candidates = [index for index in table.index if matches(index, columns)]
            if not candidates and allow_changed:
                # Display can recognize a bout whose metadata was changed externally;
                # writes still require the complete snapshot to match.
                identity = [key for key in ('bout_id', 'trial_id', 'phase', 'origin_video_file',
                                            'annotation_file', 'manual_track_file', 'trk_file')
                            if key in columns and str(snapshot[key]).strip()]
                if any(key != 'phase' for key in identity):
                    candidates = [index for index in table.index if matches(index, identity)]
                if not candidates:
                    for group in (('bout_id','trial_id','phase'), ('origin_video_file','annotation_file','manual_track_file','trk_file')):
                        keys = [key for key in group if key in identity]
                        if not keys or keys == ['phase']:
                            continue
                        found = [index for index in table.index if matches(index,keys)]
                        if len(found) == 1:
                            candidates = found
                            break
            if len(candidates) == 1:
                self.selected_boutlist_row_index = int(candidates[0])
                return self.selected_boutlist_row_index
            return None
        meta = dict(self.session.metadata)
        if self.pending_bout_metadata:
            meta.update(self.pending_bout_metadata)
        require_path = getattr(self.session, '_require_boutlist_annotation_path', False)
        if self.session.annotation_path is not None and "annotation_file" in table.columns:
            from core.boutlist_fields import annotation_candidates

            source = table.attrs.get('source_path')
            if source is not None:
                table, exact = annotation_candidates(table, self.session.annotation_path, source)
                if table.empty:
                    return None
                if exact:
                    if len(table) == 1:
                        return int(table.index[0])
                    self._ambiguous_boutlist_rows = [int(index) for index in table.index]
                    return None
            if require_path:
                return None
            annotation_name = self.session.annotation_path.name.lower()
            annotation_stem = self.session.annotation_path.stem.lower()
            paths = table["annotation_file"].astype(str).str.strip()
            mask = paths.apply(lambda value: Path(value).name.lower() == annotation_name or Path(value).stem.lower() == annotation_stem)
            if mask.sum() == 1:
                return int(table.index[mask][0])
            if mask.sum() > 1:
                self._ambiguous_boutlist_rows = [int(index) for index in table.index[mask]]
                return None
        elif require_path:
            return None
        bout_id = bout_identifier(meta)
        if bout_id:
            mask = table.apply(lambda row: bout_identifier(row) == bout_id, axis=1)
            if mask.sum() == 1:
                return int(table.index[mask][0])
            if mask.sum() > 1:
                self._ambiguous_boutlist_rows = [int(index) for index in table.index[mask]]
                return None
        if self.session.video_path is not None and "origin_video_file" in table.columns:
            video_name = self.session.video_path.name.lower()
            video_stem = self.session.video_path.stem.lower()
            origin = table["origin_video_file"].astype(str).str.strip()
            mask = origin.apply(lambda value: Path(value).name.lower() == video_name or Path(value).stem.lower() == video_stem)
            if mask.sum() == 1:
                return int(table.index[mask][0])
            if mask.sum() > 1:
                self._ambiguous_boutlist_rows = [int(index) for index in table.index[mask]]
        return None

    def locate_or_choose_current_boutlist_row(self, table: pd.DataFrame, *, allow_changed=False) -> int | None:
        row_idx = self.locate_current_boutlist_row(table, allow_changed=allow_changed)
        if row_idx is not None or getattr(self, "selected_boutlist_row_index", None) is not None:
            return row_idx
        candidates = getattr(self, "_ambiguous_boutlist_rows", [])
        if not candidates:
            return None
        labels = [
            f"Row {index + 1} (CSV line {index + 2}) | "
            + " | ".join(f"{key}: {table.at[index, key]}" for key in
                       ("trial_id", "bout_id", "phase", "annotation_file", "origin_video_file")
                       if key in table.columns and str(table.at[index, key]).strip())
            for index in candidates
        ]
        choice, accepted = QInputDialog.getItem(
            self, tr("Choose boutlist row"), tr("Multiple boutlist rows match. Select the row to update:"),
            labels, 0, False,
        )
        if not accepted:
            return None
        index = candidates[labels.index(choice)]
        source_path = table.attrs.get("source_path")
        if source_path:
            self.selected_boutlist_path = Path(source_path).resolve()
            self.selected_boutlist_row_index = index
            self.selected_boutlist_row_snapshot = table.loc[index].to_dict()
        return index

    def confirm_boutlist_update(self, path, row, reason, changes):
        if not changes:
            QMessageBox.information(self,tr('No change in boutlist'),tr('CSV line {line} · No change in boutlist',line=row+2))
            return True
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Update boutlist?'))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(tr('Review the Boutlist changes before updating.')))
        details = QPlainTextEdit(dialog)
        details.setReadOnly(True)
        details.setPlainText(f"{path}\n{tr('CSV line {line}', line=row + 2)}\n\n{changes}\n\n{reason}")
        layout.addWidget(details, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(tr('Update'))
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        area = self.screen().availableGeometry()
        dialog.resize(min(720, int(area.width() * .9)), min(240, int(area.height() * .8)))
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        return accepted

    def prompt_update_boutlist_fields(
        self,
        fields: dict[str, Any],
        *,
        reason: str,
        notify_no_changes: bool = False,
        include_empty: bool = False,
        saved_review=None,
        sync_review_points: bool = False,
    ) -> bool:
        review_target = getattr(self.session, 'review_queue_target', None)
        if review_target is not None:
            if review_target[1] is None and not saved_review:
                return False
            if (not saved_review and not sync_review_points and not notify_no_changes
                    and fields.keys() <= getattr(self.session, 'review_queue_saved_points', {}).keys()):
                # Queue edits sync with the annotation save, including any undo.
                return True
            from ui.review_queue import validate_active_review
            try:
                validate_active_review(self)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, tr('Boutlist update failed'), tr(str(exc)))
                return False
        saved_review = saved_review or ()
        if saved_review and (self.session,getattr(self.session,'_document_generation',0),
                getattr(self,'selected_boutlist_path',None),getattr(self,'selected_boutlist_row_index',None)) != saved_review[:4]:
            return False
        review_checks={row['key']:row for row in self.verification_types}
        if saved_review:
            fields = {key: value for key, value in fields.items() if key in review_checks}
        disabled_review={key for key,row in review_checks.items()
                         if not row['enabled'] or not row['sync'] or not self._boutlist_field_mapping.get(key)}
        disabled_review.update(set(review_checks)-set(saved_review[4] if saved_review else ()))
        disabled_review.update(self.verification_keys()-review_checks.keys())
        mapping = dict(self._boutlist_field_mapping)
        fields = {key: value for key, value in fields.items()
                  if mapping.get(key) and key not in disabled_review}
        if not fields:
            return True
        book = get_video_timeline(self.session.video_path)
        if not saved_review and not sync_review_points and book is not None and not book.active:
            pending = copy.deepcopy(fields)
            capture_picture_refs(pending, book)
            origin = (self.session, getattr(self.session, '_document_generation', 0))
            previous = getattr(self, '_pending_boutlist_document', None)
            updates = getattr(self, '_pending_boutlist_updates', [])
            if previous is None or previous[0] is not origin[0] or previous[1] != origin[1]:
                updates = []
            self._pending_boutlist_document = origin
            self._pending_boutlist_updates = updates + [
                (pending, reason, notify_no_changes, include_empty)]
            self.statusBar().showMessage(tr("Boutlist update queued until frame mapping is verified."), 6000)
            return True
        path = getattr(self, "selected_boutlist_path", None) or self.configured_boutlist_path()
        if path is None or not fields:
            return False
        try:
            editor = getattr(self, '_boutlist_editors', {}).get(Path(path).resolve())
            if editor is not None:
                try:
                    editor.check_version()
                except BoutlistConflict:
                    self.refresh_boutlist_editor(path, trusted=False)
                    self.statusBar().showMessage(help_message('boutlist.external_reload'), 8000)
            table = self.read_mapped_boutlist(path)
        except Exception as exc:
            if saved_review:
                QMessageBox.warning(self, tr("Boutlist update failed"), tr(str(exc)))
            return False
        row_idx = self.locate_or_choose_current_boutlist_row(table)
        if row_idx is None:
            if getattr(self, "selected_boutlist_row_index", None) is not None:
                QMessageBox.warning(self, tr("Boutlist row changed"),
                                    tr("The selected boutlist row has changed. Reopen the boutlist before updating it."))
            return False
        updates: dict[str, Any] = {}
        disabled_review.update(key for key in review_checks if key not in table.columns)
        for key, value in fields.items():
            if key in review_checks and key not in table.columns:
                continue
            if key == 'info_points' and isinstance(value, dict):
                if key not in table.columns:
                    continue
                try:
                    previous=table.at[row_idx,key]
                    previous=json.loads(previous) if isinstance(previous,str) and previous.strip() else previous
                except (TypeError,ValueError):
                    previous={}
                value = {point: stored for point, stored in value.items()
                         if point not in ('markers', 'marker_types', 'axis_origin')}
                # Preserve inactive features in an existing nested metadata column.
                if 'annotation_file' in fields and isinstance(previous, dict):
                    from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS
                    for name in (*MATCH_ALIGNMENT_FIELDS, 'camera_motion', 'camera_anchor_keyframes'):
                        if name not in fields and name in previous:
                            value[name] = previous[name]
                for review_key in disabled_review:
                    value.pop(review_key,None)
                    if isinstance(previous,dict) and review_key in previous:
                        value[review_key]=previous[review_key]
            if value is None and not include_empty:
                continue
            if key not in table.columns:
                if key in self.marker_boutlist_values(fields):
                    continue
                table[key] = ""
            new_value: Any = "" if value is None else boutlist_path_value(key, value, path,
                relative=self.use_relative_path_check.checkState() == Qt.CheckState.Checked)
            if key in review_checks:
                from core.type_catalog import review_value
                kind=review_checks[key].get('kind','checkbox')
                equal=(str(table.at[row_idx,key]).strip() != '' or kind != 'checkbox') and review_value(table.at[row_idx,key],kind)==review_value(new_value,kind)
            elif key in BOUTLIST_PATH_FIELDS:
                equal = str(table.at[row_idx, key]).strip() == str(new_value).strip()
            else:
                equal=boutlist_values_equal(key,table.at[row_idx,key],new_value,path)
            if not equal:
                updates[key] = new_value
        if not updates:
            message = tr("CSV line {line} · No change in boutlist", line=row_idx+2)
            if ('annotation_file' in fields and getattr(self, 'selected_boutlist_row_snapshot', None)
                    and not saved_review and not sync_review_points):
                return self.confirm_boutlist_update(path, row_idx, reason, '')
            self.statusBar().showMessage(message, 4000)
            if notify_no_changes:
                QMessageBox.information(self, tr("No change in boutlist"), message)
            return True
        lines = "\n".join(
            f"{mapping[key]} ({key}): {boutlist_display_value(key, table.at[row_idx, key])} -> "
            f"{boutlist_display_value(key, value)}"
            for key, value in updates.items()
        )
        original = table.loc[row_idx].to_dict()
        document = (self.session, self.session.annotation_path, self.session.video_path,
                    getattr(self.session, '_document_generation', 0))
        if not saved_review and not sync_review_points:
            if not self.confirm_boutlist_update(path, row_idx, reason, lines):
                return False
        if (document != (self.session, self.session.annotation_path, self.session.video_path,
                        getattr(self.session, '_document_generation', 0)) or mapping != self._boutlist_field_mapping):
            self.statusBar().showMessage(tr('The document or Boutlist field settings changed. Review the update again.'), 6000)
            return False
        try:
            editor = getattr(self, '_boutlist_editors', {}).get(Path(path).resolve())
            if editor is not None:
                try:
                    editor.check_version()
                except BoutlistConflict:
                    self.refresh_boutlist_editor(path, trusted=False)
                    table = self.read_mapped_boutlist(path)
                    row_idx = self.locate_or_choose_current_boutlist_row(table)
                    if row_idx is None:
                        raise ValueError('The current bout row cannot be identified in the updated file.')
                    self.statusBar().showMessage(help_message('boutlist.external_reload'), 8000)
            table = self.read_mapped_boutlist(path)
            row_idx = self.locate_or_choose_current_boutlist_row(table)
            if row_idx is None:
                raise ValueError('The current bout row cannot be identified in the updated file.')
            if saved_review and (row_idx!=saved_review[3] or Path(path).resolve()!=Path(saved_review[2]).resolve()):
                raise ValueError('The reviewed boutlist row has changed. Review it again before registration.')
            if saved_review and any(key not in table.columns or str(table.at[row_idx, key]) != str(saved_review[6][key])
                                    for key in updates):
                raise ValueError('The Boutlist verification changed. Review it again before saving.')
            if not saved_review and any(not boutlist_values_equal(key, original.get(key),
                    table.at[row_idx, key] if key in table else None, path) for key in updates):
                raise ValueError('The proposed Boutlist fields changed. Review the update again.')
            update_boutlist_cells_preserve_text(path, int(row_idx), updates, field_mapping=mapping)
            self.refresh_boutlist_editor(path)
        except Exception as exc:
            QMessageBox.warning(
                self,
                tr("Boutlist update failed"),
                tr('The annotation file was not affected, but the boutlist could not be updated:\n{v0}', v0=(exc)),
            )
            return False
        if getattr(self, "selected_boutlist_row_index", None) == row_idx:
            self.selected_boutlist_row_snapshot = self.read_mapped_boutlist(path).iloc[row_idx].to_dict()
        for key, value in updates.items():
            # The file was already updated through text-preserving csv I/O.
            # Do not assign back into this short-lived pandas table: pandas
            # may have inferred either a strict string or numeric dtype, and
            # the scalar from the UI can legitimately have the other type.
            if key not in review_checks:
                self.session.metadata[key] = value
                if self.pending_bout_metadata is not None:
                    self.pending_bout_metadata[key] = value
        self.statusBar().showMessage(tr('Updated boutlist: {v0}', v0=(path.name)))
        return True

    def annotation_save_boutlist_fields(self, match_fields, camera_enabled):
        """Use mapped Boutlist columns even when the matching session is no longer open."""
        from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS

        columns = set(self.selected_boutlist_row_snapshot or {})
        path = self.selected_boutlist_path or (None if columns else self.configured_boutlist_path())
        camera_columns = bool(columns & {'camera_motion', 'camera_anchor_keyframes'})
        if path:
            # A disabled keyframes column is absent from the mapped snapshot but still
            # identifies a list that uses camera motion. Never write disabled fields.
            try:
                header = pd.read_csv(path, nrows=0, encoding='utf-8-sig').columns
            except (OSError, ValueError):
                pass  # A missing optional list must not block the annotation save.
            else:
                columns = {key for key, name in self._boutlist_field_mapping.items() if name and name in header}
                camera_columns = bool(columns & {'camera_motion', 'camera_anchor_keyframes'}
                                      or {'camera_motion_enable', 'camera_anchor_keyframes'} & set(header))
        fields = self.current_marker_boutlist_fields()
        ignored = set(MATCH_ALIGNMENT_FIELDS) - columns
        if camera_enabled or camera_columns:
            fields['camera_motion'] = int(camera_enabled)
        else:
            ignored.add('camera_motion')
        if not camera_enabled and not ('camera_anchor_keyframes' in columns and self.camera_motion_keyframes):
            ignored.add('camera_anchor_keyframes')
        for key, value in self.current_manual_boutlist_fields().items():
            if key in columns:
                fields[key] = match_fields.get(key, value)
        points = fields['info_points']
        for key in ignored:
            fields.pop(key, None)
            points.pop(key, None)
        if not fields['info_events']:
            fields.pop('info_events')
        if not fields.get('scale_px_per_cm'):
            points.pop('scale_px_per_cm', None)
        if not points.keys() - {'marker_types'}:
            fields.pop('info_points')
        return fields

    def current_marker_boutlist_fields(self) -> dict[str, Any]:
        from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS

        scale = calibration_mean_scale(
            getattr(self.session, 'scale_calibration', None),
            getattr(self.session, "scale_px_per_cm", math.nan),
        )
        hive = self.marker_reference_point('hive')
        fields = {
            "analysis_start_frame": self.session.working_analysis_start_frame,
            "analysis_end_frame": self.session.working_analysis_end_frame,
            "capture_frame": self.session.working_capture_frame,
            "nest_x_px": round(hive[0]) if hive else None,
            "nest_y_px": round(hive[1]) if hive else None,
            "hive_reference_frame": hive[2] if hive else None,
            "scale_px_per_cm": round(float(scale), 6) if math.isfinite(scale) and scale > 0 else None,
            "victim_id_at_capture": None,
            "captor_id_at_capture": None,
            "review_notes": None,
            "camera_motion": int(
                bool(
                    hasattr(self, "camera_motion_enable_check")
                    and self.camera_motion_enable_check.isChecked()
                )
            ),
        }
        verification = self.verification_keys()
        fields.update({key: value for key, value in (self.session.working_info_points or {}).items()
                       if key not in verification | {'markers', 'marker_types', 'axis_origin', 'hive_reference_frame',
                                                      'hive_x_px', 'hive_y_px'}})
        fields.update(self.marker_boutlist_values(self._boutlist_field_mapping.keys()))
        # Paths are synchronized by the file actions from live sources, not imported Markers metadata.
        for key in BOUTLIST_PATH_FIELDS:
            fields.pop(key, None)
        fields['scale_calibration'] = self.compact_scale_calibration()
        fields['info_points'] = self.compact_session_metadata()
        fields['info_events'] = self.compact_session_events()
        if self._boutlist_field_mapping.get('camera_anchor_keyframes'):
            fields['camera_anchor_keyframes'] = json.loads(self.camera_save_payload()['keyframes_text'])
        for key,column in self._boutlist_field_mapping.items():
            if (column and key not in fields and key not in verification
                    and key not in BOUTLIST_PATH_FIELDS and key in self.session.metadata):
                fields[key] = self.session.metadata[key]
        for key in MATCH_ALIGNMENT_FIELDS:
            fields.pop(key, None)
        return fields

    def choose_ffmpeg_path(self) -> None:
        current = self.decoder_ffmpeg_edit.text().strip() if hasattr(self, "decoder_ffmpeg_edit") else "ffmpeg"
        file_filter = "Executable (*.exe);;All files (*.*)" if os.name == "nt" else "All files (*)"
        path, _ = get_open_file_name(self, tr("Choose ffmpeg executable"), current, file_filter)
        if path:
            self.decoder_ffmpeg_edit.setText(self.display_file_path(path))

    def choose_ffprobe_path(self) -> None:
        current = self.decoder_ffprobe_edit.text().strip() if hasattr(self, "decoder_ffprobe_edit") else ("ffprobe.exe" if os.name == "nt" else "ffprobe")
        file_filter = "Executable (*.exe);;All files (*.*)" if os.name == "nt" else "All files (*)"
        path, _ = get_open_file_name(self, tr("Choose ffprobe executable"), current, file_filter)
        if path:
            self.decoder_ffprobe_edit.setText(self.display_file_path(path))

    def choose_libmpv_path(self) -> None:
        current = self.libmpv_path_edit.text().strip() if hasattr(self, "libmpv_path_edit") else ""
        start = current
        if sys.platform == "win32":
            title, file_filter = "Choose libmpv DLL", "libmpv DLL (*.dll);;All files (*.*)"
        elif sys.platform == "darwin":
            title, file_filter = "Choose libmpv dynamic library", "libmpv (*.dylib);;All files (*)"
        else:
            title, file_filter = "Choose libmpv shared library", "libmpv (*.so *.so.*);;All files (*)"
        path, _ = get_open_file_name(self, title, start, file_filter)
        if path:
            self.libmpv_path_edit.setText(self.display_file_path(path))

    def preview_raw_cache(self, path: Path, metadata: dict) -> None:
        video = Path(metadata["video_path"])
        if self.session.video_path is None or Path(self.session.video_path).resolve() != video.resolve():
            if not self.session.working_df.empty or self.session.dirty:
                QMessageBox.information(self, tr("Raw preview video"), tr("Open the cache's video before previewing it. Current annotations have been kept."))
                return
            self.load_video(video, refresh=False, auto_open_csv=False)
        if self.session.video_path is None or Path(self.session.video_path).resolve() != video.resolve():
            return
        # Binding and rendering are committed together by mount_cache. Do not
        # draw an independent raw layer over the current review in between.
        self.temporary_inference_rows_by_frame.clear()
        self.inference_ui.set_status(tr('Raw preview: {v0}\nExplicit Raw edits modify this cache. Raw IDs are not postprocessed stable IDs.', v0=(path)))

    def inference_preview_rows(self, frame: int) -> list[dict]:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            return lab.rows(frame)
        preview = getattr(self, "_raw_preview_cache", None)
        if preview and self.session.video_path and Path(self.session.video_path).resolve() == preview[1]:
            from inference.raw_inference_cache import preview_frame
            try:
                return preview_frame(preview[0], frame)
            except (OSError, ValueError, sqlite3.Error) as exc:
                self._raw_preview_cache = None
                self.inference_ui.set_status(tr('Raw preview unavailable: {v0}', v0=(exc)))
                return []
        return self.temporary_inference_rows_by_frame.get(frame, [])

    def auto_open_annotation_video(self, path: Path, metadata: dict | None = None) -> str:
        """Auto-open the companion video after an annotation container is loaded."""
        if hasattr(self, 'auto_open_video_check') and not self.auto_open_video_check.isChecked():
            return ''
        from core.annotation_links import corresponding_videos
        path = Path(path).resolve()
        sources = []
        for column in ('origin_video_file', 'video_path', 'video_name'):
            if column in self.session.working_df:
                for value in self.session.working_df[column].dropna().unique():
                    sources.append(({column: str(value)}, path.parent))
        if 'info_video' in self.session.working_df:
            for value in self.session.working_df['info_video'].dropna().unique():
                try:
                    payload = json.loads(str(value))
                except ValueError:
                    continue
                if isinstance(payload, dict):
                    sources.append((payload, path.parent))
        boutlist = self.configured_boutlist_path()
        if boutlist is not None and boutlist.is_file():
            table = self.read_mapped_boutlist(boutlist)
            if 'annotation_file' in table:
                exact, by_name = [], []
                for _, row in table.iterrows():
                    value = str(row.get('annotation_file', '')).strip()
                    if not value:
                        continue
                    candidate = Path(os.path.expandvars(value)).expanduser()
                    resolved = candidate if candidate.is_absolute() else boutlist.parent/candidate
                    if resolved.resolve() == path:
                        exact.append(row.to_dict())
                    elif candidate.name.casefold() == path.name.casefold():
                        by_name.append(row.to_dict())
                sources.extend((row, boutlist.parent) for row in (exact or by_name))
        sources.append((metadata or self.session.metadata, boutlist.parent if boutlist else path.parent))
        search_dirs = [SCRIPT_DIR, Path(self.remembered_dir('paths/last_video_dir', path.parent))]
        candidates = corresponding_videos(path, sources, search_dirs)
        if not candidates:
            return '| No corresponding video found.'
        if len(candidates) == 1:
            video = candidates[0]
        else:
            choice, ok = QInputDialog.getItem(self, tr('Choose corresponding video'),
                tr('Multiple videos match {v0}:', v0=(path.name)), [str(candidate) for candidate in candidates], 0, False)
            if not ok or not choice:
                return '| Corresponding video selection cancelled.'
            video = Path(choice)
        if self.session.video_path is None or Path(self.session.video_path).resolve() != video.resolve():
            self.load_video(video, refresh=False, auto_open_csv=False)
        return ''

    def wait_document_load(self, job, generation):
        if generation != getattr(self,'_document_load_generation',0):
            raise InterruptedError('Loading cancelled.')
        self._active_document_load = job
        loop = QEventLoop(self)
        poll = QTimer(loop)
        poll.setInterval(10)
        poll.timeout.connect(lambda: loop.quit() if job.done.is_set() or job.cancelled.is_set() else None)
        def cancel_load():
            job.cancel()
            loop.quit()
            self.statusBar().showMessage(tr('Operation canceled.'), 6000)

        cancel_filter = ProcessingInputFilter(self, cancel_load)
        QApplication.instance().installEventFilter(cancel_filter)
        try:
            job.start()
            if not job.done.is_set():
                poll.start()
                loop.exec()
            if job.cancelled.is_set() or generation != getattr(self,'_document_load_generation',0):
                job.cancel()
                raise InterruptedError('Loading cancelled.')
            if job.error is not None:
                raise job.error
            return job.result
        finally:
            poll.stop()
            QApplication.instance().removeEventFilter(cancel_filter)
            cancel_filter.deleteLater()
            loop.deleteLater()
            if getattr(self, '_active_document_load', None) is job:
                self._active_document_load = None

    def load_annotation(self, path: Path, metadata_override: dict[str, Any] | None = None, *,
                        preserve_manual: bool = True, auto_open_video: bool = True, from_boutlist: bool = False,
                        paired_video: Path | None = None) -> None:
        if not self.finish_tracking():
            return
        path = Path(path)
        previous = self.session.annotation_path
        keep_boutlist = from_boutlist or (previous is not None and Path(previous).resolve() == path.resolve())
        if (review := getattr(self, '_geometry_review_dialog', None)) is not None:
            review.reject()
        active=getattr(self,'_active_document_load',None)
        if active is not None and not active.cancelled.is_set():
            active.cancel()
            self._document_load_generation=getattr(self,'_document_load_generation',0)+1
        generation=getattr(self,'_document_load_generation',0)
        self.begin_loading("Loading annotations...",prominent=True)
        try:
            if generation!=getattr(self,'_document_load_generation',0):
                return
            if auto_open_video and self.session.video_path is None and self.auto_open_video_check.isChecked():
                from core.annotation_links import corresponding_videos
                from core.annotation_store import SQLITE_SUFFIXES, metadata as saved_metadata
                try:
                    hint = saved_metadata(path) if path.suffix.lower() in SQLITE_SUFFIXES else {}
                    sources = [(value, path.parent) for value in
                        (metadata_override or {}, hint, hint.get('info_video', {}), hint.get('video_info', {}))]
                    videos = corresponding_videos(path, sources, [Path(self.remembered_dir('paths/last_video_dir', path.parent))])
                    if len(videos) == 1:
                        self.load_video(videos[0], refresh=False, auto_open_csv=False)
                except (OSError, ValueError, sqlite3.Error):
                    pass
            has_link = self.selected_boutlist_path is not None or getattr(self.session, 'review_queue_target', None)
            if not keep_boutlist and has_link:
                boutlist_path = self.configured_boutlist_path(project=False)
            else:
                boutlist_path = self.selected_boutlist_path or self.configured_boutlist_path()
            from workers.document_load import DocumentLoadJob
            loaded=V5AnnotationSession()
            if not from_boutlist:
                loaded._require_boutlist_annotation_path = (
                    getattr(self.session, '_require_boutlist_annotation_path', False) if keep_boutlist
                    else previous is not None or bool(has_link))
            loaded.default_marker_types = self.marker_types
            if boutlist_path is not None:
                loaded.boutlist_path = Path(boutlist_path)
            loaded.boutlist_field_mapping=self._boutlist_field_mapping
            from core.boutlist_fields import verification_field_names
            loaded._verification_fields = verification_field_names(self.verification_types)
            if self.session.video_path is not None:
                for name in ('video_path','fps','total_frames','width','height','video_frame_count_verified'):
                    if hasattr(self.session,name):
                        setattr(loaded,name,getattr(self.session,name))
            from core.annotation_import import source_entries, tag_loaded_sources

            def read(cancelled):
                loaded.load_annotation(path, cancelled=cancelled, read_command_archive=False, read_undo=True)
                if cancelled():
                    raise InterruptedError('Loading cancelled.')
                classes = loaded.working_df.get('class', pd.Series(dtype=object))
                loaded.annotation_classes = tuple(sorted({str(value).strip() for value in classes.unique()
                                                          if pd.notna(value) and str(value).strip()}))
                annotation_meta = self.infer_unique_metadata_from_loaded_annotation(session=loaded)
                bout_record = (metadata_override if metadata_override is not None
                               else self.find_bout_metadata_for_annotation(path, loaded.boutlist_path, session=loaded))
                return annotation_meta, bout_record

            annotation_meta, bout_record = self.wait_document_load(DocumentLoadJob(read), generation)
            from core.markers import marker_definitions
            bout_meta = self.essential_metadata_from_mapping(bout_record, marker_types=marker_definitions(loaded))
            alternative_meta = {}
            resolved_meta = self.resolve_metadata_conflicts(annotation_meta, bout_meta, alternatives=alternative_meta)
            from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS
            name_fields = ('bout_id', 'trial_id')
            loaded._unit_name_boutlist_fields = tuple(key for key in name_fields if key in bout_meta)
            undo_state = loaded.loaded_undo_state
            loaded.loaded_undo_state = None
            opening_meta = dict(resolved_meta)
            scale_saved = bool({'scale_calibration', 'scale_px_per_cm'} & annotation_meta.keys())
            if not scale_saved:
                # A Boutlist default belongs to the opening baseline, not an edit to the file.
                ratio = opening_meta.get('scale_calibration', opening_meta.get('scale_px_per_cm'))
                if type(ratio) in (int, float) and math.isfinite(ratio) and ratio > 0:
                    opening_meta['scale_calibration'] = calibration_to_json_value(declared_uniform_scale(ratio))
            explicit_points = {}
            if undo_state is not None and metadata_override:
                from app.config import boutlist_values_equal
                # Preserve undo for explicit edits to a saved project's analysis window.
                for key in ('analysis_start_frame', 'analysis_end_frame', 'capture_frame'):
                    if key in metadata_override and key in resolved_meta and not boutlist_values_equal(
                            key, annotation_meta.get(key), resolved_meta[key]):
                        explicit_points[key] = opening_meta.pop(key)
                        if key in annotation_meta:
                            opening_meta[key] = annotation_meta[key]
            configured={name.casefold() for name in self.class_names}
            missing=[name for name in loaded.annotation_classes if name.casefold() not in configured]
            from ui.reviewer_controls import review_question
            if missing and review_question(self,tr('Missing annotation classes'),
                    tr('Add these classes to settings.ini?\n') + ', '.join(missing) + tr('\n\n'
                    'New classes use the next unused model numbers. Edit the mapping in Display > Others if needed. '
                    'Choosing No keeps the current configuration and displays unknown classes in Other.'))==QMessageBox.StandardButton.Yes:
                from ui.class_catalog import apply_classes
                classes=dict(self.model_class_names)
                for name in missing:classes[max(classes,default=-1)+1]=name
                apply_classes(self,classes)
            def prepare_loaded(cancelled):
                # Missing values may come from the Boutlist. They are part of
                # the opening baseline, including when an undo archive exists.
                if any(loaded.metadata.get(key) != value for key, value in opening_meta.items()):
                    loaded.metadata.update(opening_meta)
                    loaded._load_metadata_values()
                    if undo_state is None:
                        loaded.rebuild()
                        loaded.dirty = False
                if cancelled():
                    raise InterruptedError('Loading cancelled.')
                if undo_state is None:
                    tag_loaded_sources(loaded, path)
                else:
                    self.restore_saved_undo_data(loaded, undo_state, path, opening_metadata=opening_meta)
                sources = source_entries(loaded.working_df)
                if not loaded.working_df.empty:
                    groups = tuple((key, tuple(names)) for key, names in self.id_class_groups)
                    loaded._prepared_ids_summary = self.build_ids_summary(loaded.working_df, cancelled=cancelled)
                    loaded._prepared_ids_groups = groups
                return sources

            sources = self.wait_document_load(DocumentLoadJob(prepare_loaded), generation)
            loaded._document_generation=getattr(self.session,'_document_generation',0)+1
            self.clear_cross_file_undo_history()
            if (dialog := getattr(self, '_metadata_conflict_dialog', None)) is not None:
                dialog.reject()
            self._manual_prepare_context = None
            self._manual_match_context = None
            # Control signals may repaint during the handoff. Never combine new
            # calibration observations with the preceding video's timeline.
            self._installing_annotation = True
            if self.session.annotation_path != path:
                self.clear_document_canvas()
            self.session=loaded
            if not keep_boutlist:
                self.clear_open_boutlist_row()
            self._opened_annotation_paths.add(path)
            for name in ('_ids_table_refresh_key','_ids_table_data_key','_ids_summary_key','_track_table_refresh_key'):
                setattr(self,name,None)
            self.inference_ui.lab.set_option('enabled', False, persist=False)
            self.browse_history.reset(selection_only=True)
            self.clear_file_visual_state()
            self._file_sources_cache = sources
            self._file_sources_revision = self.session.navigation_revision
            self.cache_loaded_ids_summary(loaded)
            self._raw_preview_cache = None
            self.load_prior_history_from_log(path, saved_entries=loaded.persisted_history)
            self._persisted_manual_ignored_frames = (
                self.read_persisted_manual_ignored_frames()
            )
            self._persisted_manual_only_frames = (
                self.read_persisted_manual_only_frames()
            )
            self.last_export_path = None
            self.last_annotation_save_path = None
            if preserve_manual and self.manual_track_path is not None:
                self.manual_binding_model.ignored_frames = {
                    name: set(frames)
                    for name, frames in self._persisted_manual_ignored_frames.items()
                }
                self.manual_binding_model.manual_only_frames = {
                    name: set(frames)
                    for name, frames in self._persisted_manual_only_frames.items()
                }
                self.manual_binding_model.reconcile_working_state(
                    self.session.working_df
                )
                self.manual_metadata = dict(self.session.metadata)
                self._manual_rows_cache_key = None
                self._manual_rows_cache = pd.DataFrame()
                self.update_manual_match_summary()
                self.update_manual_tables()
            else:
                self.clear_manual_track_state()
                self.manual_metadata = dict(self.session.metadata)
            self.update_history_table()
            self.clear_selection()
            self.persistent_trails_text_changed(None)
            try:
                if paired_video is not None:
                    video_note = ''
                    if self.session.video_path is None or Path(self.session.video_path).resolve() != paired_video:
                        self.load_video(paired_video, refresh=False, auto_open_csv=False)
                else:
                    video_note = self.auto_open_annotation_video(path, metadata_override) if auto_open_video else ''
            except (OSError, ValueError) as exc:
                video_note = f'| Corresponding video lookup failed: {exc}'
            if generation!=getattr(self,'_document_load_generation',0):
                return
            self.reset_project_camera_controls()
            self.set_manual_alignment_controls(ManualAlignment())
            self.set_manual_metadata_controls(self.manual_metadata)
            if undo_state is not None:
                self.restore_saved_undo_state(undo_state, path, points=explicit_points or None, data_prepared=True)
            match_meta = {key: resolved_meta[key] for key in MATCH_ALIGNMENT_FIELDS if key in resolved_meta}
            self.apply_match_metadata(match_meta)
            if undo_state is None or not undo_state['camera_state'] or (
                    {'camera_motion', 'camera_anchor_keyframes'} & resolved_meta.keys()):
                self.load_camera_motion_from_working_df(
                    compact_override=resolved_meta.get('camera_anchor_keyframes'),
                    resolved_enable=resolved_meta.get('camera_motion'),
                )
            if not self._camera_picture_refs:
                self._camera_timeline_base = copy.deepcopy(self.camera_motion_keyframes)
                self._camera_timeline_last = copy.deepcopy(self.camera_motion_keyframes)
            self._undo_focus_snapshots.update({widget: (record[0], self.undo_widget_text(widget), {})
                                               for widget, record in self._undo_focus_snapshots.items()})
            self.restore_project_display_styles()
            loaded._saved_project_state = self.capture_project_state(frozen=True)
            self.update_history_table()
            self.cache_loaded_ids_summary(loaded)
            index = self.video_pts_index
            if (index is not None and index.exact and self.session.video_path is not None
                    and Path(index.video_path).resolve() == Path(self.session.video_path).resolve()):
                self.session.total_frames = index.frame_count
                self.session.video_frame_count_verified = True
                self.session.video_duration_seconds = index.frame_to_pts(index.frame_count) + 1/max(1., self.session.fps)
            self._installing_annotation = False
            self.refresh_bounds()
            self.finish_scale_edit_ui()
            self.schedule_overlay_snapshot_rebuild("Annotation loaded")
            start = self.session.min_frame if self.session.video_path is None else self.current_frame
            self.show_frame(max(1, min(start, self.session.max_frame)), update_panels=True)
            self.update_marker_table()
            self.update_info_events_table()
            self.update_window_title()
            self.statusBar().showMessage(tr('Loaded annotations: {v0} | {v1} {v2}', v0=(path.name), v1=(self.metadata_summary()), v2=(video_note)))
            if (self.session.metadata.get('geometry_timeline') or {}).get('frame_mapping') == 'provisional':
                QMessageBox.information(self, tr('Estimated frames'), tr('This copy uses estimated frame numbers. Reopen the original session for corrected positions.'))
            self.show_metadata_conflicts(resolved_meta, alternative_meta, annotation_meta, {**bout_record, **bout_meta})
            self.inspect_geometry_revision(path, scale_saved=scale_saved)
            QTimer.singleShot(250, lambda: self.schedule_recovery_snapshot("csv-loaded") if isValid(self) else None)
        except InterruptedError:
            return
        except Exception as exc:
            QMessageBox.critical(self, tr("Annotation load failed"), tr(str(exc)))
        finally:
            self._installing_annotation = False
            self.update_file_panel()
            self.end_loading()

    def inspect_geometry_revision(self, path, *, scale_saved=True):
        from core.geometry_revision import inspect_revision
        from core.scale_calibration import calibration_to_json_value

        saved = self.session.metadata.get('geometry_revision')
        effective = calibration_to_json_value(self.session.scale_calibration)
        scale = self.session.metadata.get('scale_calibration', effective) if scale_saved else effective
        meta = dict(self.session.metadata, scale_calibration=scale, camera_anchor_keyframes=self.compact_camera_state())
        try:
            report = inspect_revision(meta)
        except (TypeError, ValueError, KeyError, ArithmeticError) as exc:
            report = dict(status='legacy', issues=[str(exc)], previous={
                key: meta.get(key) for key in ('scale_calibration', 'camera_anchor_keyframes')})
        # Keep the original snapshot as a reversible choice, and review new evidence afresh.
        if isinstance(saved, dict) and saved.get('previous'):
            report['previous'] = saved['previous']
            report['activated'] = (saved.get('activated', bool(saved.get('revision')))
                                   and report['status'] not in ('legacy', 'equivalent') and not report.get('issues'))
            report['source'] = saved.get('source')
            if report['status'] == 'current':
                report['status'] = 'review'
        self.session.geometry_revision = report
        self.session.geometry_revision_source = report.get('source')
        self._pending_geometry_review = None
        if report['status'] == 'equivalent' and not report.get('activated'):
            self.activate_equivalent_geometry()
        elif report['status'] != 'current' and not report.get('activated'):
            self._pending_geometry_review = report
            self.present_pending_geometry_review()

    def present_pending_geometry_review(self):
        report = getattr(self, '_pending_geometry_review', None)
        if report is None or not self.isVisible():
            return
        self._pending_geometry_review = None
        if report is getattr(self.session, 'geometry_revision', None) and not report.get('activated'):
            self.show_geometry_revision()

    def activate_equivalent_geometry(self):
        report = getattr(self.session, 'geometry_revision', None)
        if report and report['status'] == 'equivalent' and not report.get('activated'):
            if self.video_index_pending() and self.defer_until_picture_index('activate_equivalent_geometry'):
                return
            self.apply_geometry_revision(sync_boutlist=False)

    def show_geometry_revision(self):
        report = getattr(self.session, 'geometry_revision', None)
        if report:
            mode = 'saved'
            if not report.get('activated') and report.get('issues'):
                from ui.scale_review_state import saved_scale_mode
                candidate = (report.get('candidate') or {}).get('scale_calibration')
                if candidate and candidate != report['previous'].get('scale_calibration'):
                    mode = saved_scale_mode(candidate)
                elif any(key in report['issues'] for key in ('confirm_local_field_domain', 'confirm_measurement_roi')):
                    mode = saved_scale_mode(candidate)
            return self.open_geometry_review(mode, report=report)

    def apply_geometry_revision(self, *, sync_boutlist=True):
        report = self.session.geometry_revision
        target = report['previous' if report.get('activated') else 'candidate']
        return self.commit_geometry_selection(dict(calibration=target.get('scale_calibration'),
            camera=target.get('camera_anchor_keyframes')), report, restore=bool(report.get('activated')),
            sync_boutlist=sync_boutlist)

    def commit_geometry_selection(self, selection, report=None, *, restore=False, sync_boutlist=True):
        """Publish Scale, Camera and the active revision using a single History command."""
        from core.reviewer_core import EditCommand
        from core.scale_calibration import calibration_mean_scale, calibration_to_json_value
        from core.camera_geometry import saved_camera_motion

        old = dict(scale_calibration=self.compact_scale_calibration(), camera_anchor_keyframes=self.compact_camera_state())
        scale = calibration_to_json_value(selection['calibration'])
        camera = selection.get('camera')
        if camera is None:
            camera = old['camera_anchor_keyframes']
        elif camera != old['camera_anchor_keyframes']:
            saved_camera_motion(camera)  # Validate before changing the session or its history.
        if selection['calibration'] is not None and scale is None:
            return False
        target = dict(scale_calibration=scale, camera_anchor_keyframes=camera)
        geometry_change = None
        if report is not None:
            expected = report.get('candidate' if not restore else 'previous')
            if isinstance(expected, dict):
                expected = dict(expected, scale_calibration=calibration_to_json_value(expected.get('scale_calibration')))
            # Adding a final-result serialization envelope is not a geometric
            # change; compare both sides in the same persisted representation.
            status = 'equivalent' if report['status'] == 'equivalent' and target == expected else 'review'
            revision = dict(report, previous=report.get('previous') or old, status=status, activated=not restore)
            if not restore:
                revision['candidate'] = target
            if self.session.annotation_path:
                revision['source'] = report.get('source') or str(self.session.annotation_path.resolve())
            geometry_change = dict(
                before=dict(camera=old['camera_anchor_keyframes'], report=dict(report,
                    activated=bool(report.get('activated')), source=revision.get('source'))),
                after=dict(camera=camera, report=revision))
        mean = calibration_mean_scale(scale)
        params = dict(scale_calibration=scale, scale_px_per_cm=mean if math.isfinite(mean) else None)
        if geometry_change:
            params['geometry_change'] = geometry_change
        command = EditCommand('set_scale_calibration', params, note='Scale calibration')
        applied = self.confirm_and_apply(command, confirm=False, sync_boutlist=sync_boutlist)
        if applied and self.scale_edit_active:
            self.finish_scale_edit_ui()
        return bool(applied)

    def load_inferred_annotations(self, path: Path) -> None:
        if not path.exists():
            QMessageBox.warning(self, tr("Annotation file missing"), tr('Inference reported an annotation file that does not exist:\n{v0}', v0=(path)))
            return
        current_video = self.session.video_path
        generation=getattr(self,'_document_load_generation',0)
        previous = self.session
        row = self.selected_boutlist_row_snapshot
        linked = bool(row and self.selected_boutlist_path and current_video and
                      self.selected_boutlist_row_index is not None and
                      getattr(self, '_bout_is_open', False))
        if linked and str(row.get('origin_video_file', '')).strip():
            origin = self.resolve_video_from_boutlist(str(row['origin_video_file']), self.selected_boutlist_path)
            linked = bool(origin and origin.resolve() == Path(current_video).resolve())
        self.load_annotation(path, metadata_override=row if linked else None, from_boutlist=linked)
        if (generation!=getattr(self,'_document_load_generation',0) or self.session is previous
                or self.session.annotation_path != path):
            return
        # The inference database is a source, not a user-selected editing destination.
        self.session._inference_source = path.resolve()
        if current_video is not None and self.session.video_path is None:
            self.load_video(current_video, refresh=False)
        self.temporary_inference_rows_by_frame.clear()
        target = max(1, min(int(self.current_frame), int(self.session.max_frame)))
        if self.session.frame_rows(target, drawable_only=False).empty and not self.session.working_df.empty:
            target = int(self.session.min_frame)
        self.show_frame(target, update_panels=True)
        self.update_frame_table()
        self.update_track_table()
        self.update_slider_marks()
        self.statusBar().showMessage(tr('Loaded annotation file: {v0}', v0=(path.name)))

    def clear_manual_track_state(self) -> None:
        self.manual_track_path = None
        self.manual_bundle = None
        self._manual_bundle_metadata_key = None
        self.manual_points_by_frame = {}
        self.manual_match_df = pd.DataFrame()
        self.manual_summary_df = pd.DataFrame()
        self.manual_binding_model.clear()
        self.clear_manual_match_preview_index()
        self.manual_match_overrides = {}
        self.manual_match_enabled = False
        self.manual_match_preview_active = False
        self._manual_match_source_revision = -1
        if hasattr(self, "manual_show_matches_check"):
            self.manual_show_matches_check.setChecked(True)
        self.match_confirm_btn.setChecked(False)
        self.active_manual_track_name = None
        self.active_manual_frame = None
        self.selected_manual_keys = set()
        self.selected_manual_whole_track_names = set()
        self._manual_rows_cache_key = None
        self._manual_rows_cache = pd.DataFrame()
        if hasattr(self, "match_summary_label"):
            self.match_summary_label.setText(tr("No manual track loaded"))
            self.match_confirm_btn.setEnabled(False)
            self.match_run_btn.setEnabled(False)
        if hasattr(self, "manual_summary_table"):
            self.update_manual_tables()
        self.update_match_binding_action_state()
        self.update_file_panel()

    def prepare_for_annotation_edit(self, *, exact_filter: bool = False) -> bool:
        """Final rows are formal annotations and use the normal Edit pipeline."""
        if self.annotation_commit_busy() or not self.require_video_index():
            return False
        self.clear_linear_change_preview()
        if not exact_filter and getattr(self,'filter_edit_rows',None) is not None and self.filter_edit_guard():
            return False
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            self.statusBar().showMessage(tr('This operation requires the review layer. Load result first; preview Box/ID edits use their selected source.'), 4000)
            return False
        if not self.finish_tracking():
            return False
        return True

    def matching_annotation_paths_for_video(self, video_path: Path) -> list[Path]:
        from inference.inference_artifacts import matching_results
        folder = Path(video_path).parent
        output = resolve_config_path(self.inference_output_edit.text(), INFERENCE_RESULTS_DIR)
        return matching_results(video_path, [folder, folder / "csv", folder.parent / "csv", output])

    def choose_matching_annotation_path(self, video_path: Path, candidates: list[Path]) -> Path | None:
        if not candidates:
            return None
        if len(candidates) == 1:
            return candidates[0]
        items = [str(path) for path in candidates]
        choice, ok = QInputDialog.getItem(self, tr("Choose annotation database"), tr('Multiple annotation files match:\n{v0}', v0=(video_path.name)), items, 0, False)
        return Path(choice) if ok and choice else None

    def clear_document_canvas(self):
        self.canvas.reset_overlay_presentation()
        self.canvas.set_overlay([])
        self.canvas.set_scale_bar_overlay([], visible=False, angles=[])
        self.canvas.suggested_bar = None
        self.canvas.set_metric_overlay(None)
        self.canvas.local_view = None
        self.canvas.set_coordinate_transform(None)
        self.canvas.set_exact_paused_video_active(False)
        self.canvas.set_image(QImage())
        self.canvas.reset_view()

    def clear_file_visual_state(self):
        self.clear_linear_change_preview()
        if hasattr(self,'identity_review'):self.identity_review.reset()
        self._local_box_selection = None
        self._box_selected_ranges = []
        if hasattr(self,'filter_controller'):
            self.filter_controller.reset_document()
        self.end_canvas_pick()
        self.clear_marker_draft()
        self.anchor_a = self.anchor_b = None
        self._continuous_change_track_id = None
        self._continuous_change_commands.clear()
        self._continuous_steps.clear()
        self._continuous_redo_steps.clear()
        self._continuous_draw_preview_by_frame.clear()
        self._continuous_change_frames.clear()
        self._continuous_change_manual_changed = False
        self._continuous_change_manual_snapshot_saved = False
        self._continuous_change_manual_names.clear()
        self._continuous_change_messages.clear()
        self.canvas.axis_origin_point = None
        self.canvas.coordinate_markers = []
        self.canvas.box_marker_styles = {}
        self.canvas.invalidate_gl_static_overlay()
        self.tracking_input.set_hover(None)
        self.tracking_input.pick_key = None
        for field in (self.trajectory_panel.curve_start, self.trajectory_panel.curve_end):
            field.blockSignals(True)
            field.clear()
            field.blockSignals(False)

    def reset_loaded_bout_state(self, *, refresh_ui: bool = True, preserve_browse: bool = False, clear_drafts: bool = False) -> None:
        if (dialog := getattr(self, '_metadata_conflict_dialog', None)) is not None:
            dialog.reject()
        """Clear every Bout-owned state without changing application settings."""
        if hasattr(self,'operation_input_history'):
            self.operation_input_history.flush();self.operation_input_history.before.clear()
        if not self.finish_tracking():
            return
        active=getattr(self,'_active_document_load',None)
        if active is not None and not active.cancelled.is_set():
            active.cancel()
            self._document_load_generation=getattr(self,'_document_load_generation',0)+1
        if self.manual_worker_running() and not getattr(self,'_manual_loading_released',False):
            self._manual_loading_released=True
            self.end_loading()
        if self._manual_local_match_loading:
            self._manual_local_match_loading=False
            self.end_loading()
        if not self._loading_depth:
            self.loading_label.hide()
        self.timer.stop()
        self.seek_thumbnail.reset()
        self.seek_preview_timer.stop()
        self.pending_seek_frame = None
        self.cancel_exact_paused_request(clear_visible=True)
        self.clear_mpv_gl_pending_seek()
        from media.mpv import PlaybackState
        self.set_playback_state(PlaybackState.PAUSED)
        self.stop_video_index()
        self.video_pts_generation += 1
        self.video_pts_index = None
        self._pending_index_outputs = []
        self._pending_index_output_document = None
        self._pending_boutlist_updates = []
        self._pending_boutlist_document = None
        self.cancel_pending_modes()
        self.cancel_scale_edit()
        self.reset_export_selection()
        self.inference_ui.clear_cache()
        self.stop_decode_worker()
        self.stop_mpv_gl_player()
        for proc in (self.inference_process,self.inference_ui.replay_process):
            if proc is not None:
                proc.setProperty('review_document_closed',True)
        self.inference_ui.stop_replay()
        self.stop_inference_process()
        if self.cap is not None:
            self.cap.release()
        self.cap = None

        # Make results from an in-flight manual/overlay task stale before
        # clearing data.  The worker may finish, but its old result cannot be
        # committed to the next Bout.
        self._annotation_revision += 1
        self._manual_local_match_generation += 1
        self._manual_local_match_pending_frames.clear()
        self._manual_local_match_pending_names.clear()
        self._manual_prepare_context = None
        self._manual_match_context = None
        self.overlay_snapshot_generation += 1
        self.overlay_snapshot_target_revision = -1
        self.overlay_snapshot_build_revision = -1
        self.manual_overlay_snapshot_build_revision = -1
        self.trail_overlay_snapshot_build_revision = -1
        self.overlay_packet_generation = self.overlay_scheduler.next_generation(discard_pending=True)
        self.overlay_scheduler.clear_prefetch()
        self.overlay_data_store.clear()
        self.trail_overlay_store.clear()
        self.cancel_idle_layer_cache(clear_memory=True)

        self.clear_file_visual_state()
        self.pose_panel.detach()
        self.session = V5AnnotationSession()
        self.session.default_marker_types = self.marker_types
        self.update_index_interface()
        for name in ('_ids_table_refresh_key','_ids_table_data_key','_ids_summary_key',
                     '_ids_baseline_count_revision','_track_table_refresh_key'):
            setattr(self,name,None)
        self.cancel_ids_selection()
        self.tracking_controller.clear()
        self._tracking_selection_id = None
        self._stash_input_source = 'range'
        self.inference_ui.result_path = self.inference_ui.result_video = None
        self.inference_ui.load_btn.setEnabled(False)
        self.browse_history.reset(selection_only=preserve_browse)
        self.clear_open_boutlist_row()
        self.current_frame = 1
        self.last_cap_frame = 0
        self.last_export_path = None
        self.last_annotation_save_path = None
        self.frame_cache.clear()
        self.clear_decode_queue()
        self.temporary_inference_rows_by_frame.clear()
        self.latest_partial_annotation_path = None

        self.clear_manual_track_state()
        self.manual_metadata = {}
        self.set_manual_metadata_controls({})
        self.set_manual_alignment_controls(ManualAlignment())
        self.clear_cross_file_undo_history()
        self.reset_project_camera_controls()
        self.session._saved_project_state = self.capture_project_state(frozen=True)
        self.restore_project_display_styles()
        self.persistent_trail_ids.clear()
        self.persistent_before_trail_ids.clear()
        self.persistent_after_trail_ids.clear()
        self.persistent_before_trail_manual_names.clear()
        self.persistent_after_trail_manual_names.clear()

        self.release_binding_table_field_source()
        self._match_linked_auto_ids.clear()
        self._match_linked_manual_names.clear()
        self._selected_binding_segment_keys.clear()
        self.selected_track_ids.clear()
        self.selected_uids.clear()
        self.selected_manual_keys.clear()
        self.selected_manual_whole_track_names.clear()
        self.active_track_id = None
        self.active_uid = None
        self.active_manual_track_name = None
        self.active_manual_frame = None
        self.hive_selected = False
        self.selection_indicator_prefer_manual = False
        self.clear_selection_indicator()
        self.cancel_pending_modes()

        for name in (
            "id_edit",
            "range_edit",
            "merge_source_edit",
            "merge_target_edit",
            "split_new_id_edit",
            "x_edit", "y_edit", "w_edit", "h_edit",
            "match_bind_ids_edit",
            "match_bind_range_edit",
            "before_persistent_trail_edit",
            "after_persistent_trail_edit",
        ):
            widget = getattr(self, name, None)
            if widget is None:
                continue
            widget.blockSignals(True)
            widget.clear()
            widget.blockSignals(False)

        for fields in (*self.anchor_field_edits.values(), *self.swap_field_edits.values()):
            for widget in fields.values():
                self.set_widget_value_quietly(widget,'')
        self.set_widget_value_quietly(self.tracking_controller.panel.track_id,'')
        for widget in (self.all_ids_check,self.all_frames_check,self.trajectory_panel.whole_curve):
            widget.blockSignals(True)
            widget.setChecked(False)
            widget.blockSignals(False)
        self._stash_preview_ranges = []
        for name in ('_tracking_delete_dialog','_merge_overlap_dialog'):
            dialog = getattr(self,name,None)
            if dialog is not None:
                dialog.hide()
        self.finish_scale_edit_ui()

        self.clear_document_canvas()
        self.refresh_bounds()
        self.update_marker_table()
        self.update_info_events_table()
        self.update_manual_match_summary()
        self.update_manual_tables()
        self.update_camera_motion_table()
        self.update_history_table()
        self.update_slider_marks()
        self.update_tracking_controls()
        self.refresh_operation_stash_video()
        self.frame_spin.setValue(1)
        self.slider.setValue(1)
        self.slider.update()
        if refresh_ui:
            self.update_frame_table()
            self.update_track_table()
            self.update_ids_table()
            self.update_selected_info()
            self.update_file_panel()
            self.update_window_title()

    def load_video(
        self,
        path: Path,
        *,
        refresh: bool = True,
        auto_open_csv: bool = True,
        replace_bout: bool = False,
        preserve_browse: bool = False,
    ) -> None:
        if not self.finish_tracking():
            return
        preserve_browse = preserve_browse or (self.session.video_path is not None
                           and Path(self.session.video_path).resolve() == Path(path).resolve())
        if replace_bout:
            self.reset_loaded_bout_state(refresh_ui=False, preserve_browse=preserve_browse)
        attaching_video = self.session.video_path is None and self.session.annotation_path is not None
        if not preserve_browse and not attaching_video:
            self.reset_export_selection()
        self.seek_thumbnail.reset()
        self.cancel_exact_paused_request(clear_visible=True)
        self.set_playback_state(PlaybackState.LOADING)
        active=getattr(self,'_active_document_load',None)
        if active is not None and not active.cancelled.is_set():
            active.cancel()
            self._document_load_generation=getattr(self,'_document_load_generation',0)+1
        generation=getattr(self,'_document_load_generation',0)
        self.begin_loading("Loading video...",prominent=True)
        try:
            if generation!=getattr(self,'_document_load_generation',0):
                return
            self.stop_decode_worker()
            self.stop_mpv_gl_player()
            from workers.document_load import DocumentLoadJob
            capture = self.wait_document_load(DocumentLoadJob(lambda _cancelled: open_video_capture(path, preview=False),
                cleanup=lambda opened: opened.release()), generation)
            if not capture.isOpened():
                capture.release()
                QMessageBox.critical(self, tr("Video load failed"), tr('Could not open: {v0}', v0=(path)))
                return
            if self.cap is not None:
                self.cap.release()
            self.cap = capture
            fps = float(self.cap.get(cv2.CAP_PROP_FPS) or 25.0)
            total = int(self.cap.get(cv2.CAP_PROP_FRAME_COUNT) or 1)
            width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
            height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
            if self.session.video_path is None or Path(self.session.video_path).resolve() != Path(path).resolve():
                self.clear_document_canvas()
                self.clear_file_visual_state()
                if not preserve_browse:
                    self.browse_history.reset()
            self.session.set_video_info(path, fps=fps, total_frames=total, width=width, height=height)
            if self.inference_ui.raw_cache is not None and self.inference_ui.raw_video != Path(path).resolve():
                self.inference_ui.clear_cache()
            self.start_video_pts_index_build(Path(path))
            if isinstance(self.cap, OrdinalVideoCapture):
                from media.video_timeline import get_video_timeline
                self.cap.preview = True
                self.cap.timeline = get_video_timeline(path)
            self.last_export_path = None
            self.last_annotation_save_path = None
            self.frame_cache.clear()
            self.clear_decode_queue()
            self.last_cap_frame = 0
            self.refresh_bounds()
            self.canvas.set_video_dimensions(width, height)
            self.apply_render_mode(restart=True)
            if refresh:
                self.show_frame(1, update_panels=True)
            if auto_open_csv and hasattr(self, "auto_open_video_check") and self.auto_open_video_check.isChecked():
                annotation_path = self.choose_matching_annotation_path(path, self.matching_annotation_paths_for_video(path))
                if annotation_path is not None and annotation_path.exists():
                    current_annotation = self.session.annotation_path
                    if current_annotation is None or Path(current_annotation) != Path(annotation_path):
                        self.load_annotation(annotation_path, auto_open_video=False)
            if generation!=getattr(self,'_document_load_generation',0):
                return
            self.update_window_title()
            self.statusBar().showMessage(tr('Loaded video: {v0}', v0=(path.name)))
            QTimer.singleShot(250, lambda: self.schedule_recovery_snapshot("video-loaded"))
        except InterruptedError:
            return
        finally:
            if self.playback_state == PlaybackState.LOADING:
                self.set_playback_state(PlaybackState.PAUSED)
            self.update_file_panel()
            self.end_loading()

    def confirm_save_if_dirty(self, action_text: str) -> bool:
        if not self.finish_tracking():
            return False
        self.remember_project_display_styles()
        if self.session.dirty:
            answer = QMessageBox.question(
                self,
                tr("Unsaved changes"),
                tr('Save annotation database before {v0}?', v0=(action_text)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                return False
            if answer == QMessageBox.StandardButton.Yes:
                self.save_current_annotations()
                if self.session.dirty:
                    return False
        return True

    def close_current_annotation(self) -> None:
        if self.annotation_commit_busy():
            return
        if not self.confirm_save_if_dirty("closing the annotation"):
            return
        if (review := getattr(self, '_geometry_review_dialog', None)) is not None:
            review.reject()
        if (dialog := getattr(self, '_metadata_conflict_dialog', None)) is not None:
            dialog.reject()
        video_path = self.session.video_path
        fps = self.session.fps
        total_frames = self.session.total_frames
        width = self.session.width
        height = self.session.height
        boutlist_path = self.session.boutlist_path
        video_metadata = dict(self.session.metadata)
        video_metadata.pop(PROJECT_DISPLAY_STYLE_KEY, None)
        session_metadata_fields = {
            "base_scale_px_per_cm": self.session.base_scale_px_per_cm,
            "scale_px_per_cm": self.session.scale_px_per_cm,
            "analysis_start_frame": self.session.analysis_start_frame,
            "analysis_end_frame": self.session.analysis_end_frame,
            "capture_frame": self.session.capture_frame,
            "hive_x_px": self.session.hive_x_px,
            "hive_y_px": self.session.hive_y_px,
            "working_analysis_start_frame": self.session.working_analysis_start_frame,
            "working_analysis_end_frame": self.session.working_analysis_end_frame,
            "working_capture_frame": self.session.working_capture_frame,
            "working_hive_x_px": self.session.working_hive_x_px,
            "working_hive_y_px": self.session.working_hive_y_px,
        }
        self.stop_inference_process()
        self._annotation_revision += 1
        self._manual_local_match_generation += 1
        self._manual_local_match_pending_frames.clear()
        self._manual_local_match_pending_names.clear()
        self.overlay_snapshot_generation += 1
        self.overlay_packet_generation = self.overlay_scheduler.next_generation(
            discard_pending=True
        )
        self.overlay_scheduler.clear_prefetch()
        self.overlay_data_store.clear()
        self.trail_overlay_store.clear()
        self.canvas.reset_overlay_presentation()
        self.session = V5AnnotationSession()
        self.session.default_marker_types = self.marker_types
        self.session.boutlist_path = Path(boutlist_path)
        if video_path is not None:
            self.session.set_video_info(video_path, fps=fps, total_frames=total_frames, width=width, height=height)
        else:
            self.timer.stop()
            self.set_playback_state(PlaybackState.PAUSED)
            self.canvas.set_image(QImage())
        self.session.metadata.update(video_metadata)
        for field_name, value in session_metadata_fields.items():
            setattr(self.session, field_name, value)
        self.clear_cross_file_undo_history()
        self.reset_project_camera_controls()
        self.sync_camera_motion_controls()
        self.update_camera_motion_table()
        self.manual_metadata = {}
        self.set_manual_metadata_controls({})
        self.set_manual_alignment_controls(ManualAlignment())
        self.session._saved_project_state = self.capture_project_state(frozen=True)
        self.restore_project_display_styles()
        self.manual_binding_model.clear()
        self.manual_match_df = pd.DataFrame()
        self.manual_match_overrides = {}
        self.manual_match_enabled = False
        self.manual_match_preview_active = False
        self.clear_manual_match_preview_index()
        self.temporary_inference_rows_by_frame.clear()
        self.clear_selection()
        self.browse_history.reset(selection_only=True)
        self.update_manual_match_summary()
        self.update_manual_tables()
        self.last_export_path = None
        self.last_annotation_save_path = None
        self.refresh_bounds()
        self.schedule_overlay_snapshot_rebuild(
            "annotation closed",
            force=True,
        )
        self.show_frame(max(1, min(int(self.current_frame), int(self.session.max_frame))), update_panels=True)
        self.update_window_title()
        self.update_file_panel()
        self.statusBar().showMessage(tr("Closed annotation; video remains open" if video_path else "Closed annotation"))

    def close_current_video(self) -> None:
        if self.annotation_commit_busy():
            return
        self.close_current_bout()

    def close_current_import(self) -> None:
        if self.pose_panel.external_path:
            self.pose_panel.detach()
            self.canvas.update()
            self.update_file_panel()
        else:
            self.close_current_manual_track()

    def close_current_manual_track(self) -> None:
        if self.annotation_commit_busy():
            return
        self._manual_local_match_generation += 1
        self._manual_local_match_pending_frames.clear()
        self._manual_local_match_pending_names.clear()
        self.overlay_snapshot_generation += 1
        self.overlay_packet_generation = self.overlay_scheduler.next_generation(
            discard_pending=True
        )
        self.overlay_scheduler.clear_prefetch()
        self.clear_manual_track_state()
        self.clear_selection()
        self.invalidate_manual_overlay_caches(refresh=False)
        self.canvas.clear_gl_overlay()
        self.schedule_overlay_snapshot_rebuild(
            "manual track closed",
            force=True,
        )
        self.refresh_display()
        self.update_file_panel()
        self.statusBar().showMessage(tr("Closed manual track"))

    def close_current_bout(self) -> None:
        if getattr(self, '_processing_depth', 0) or getattr(self, 'annotation_save_snapshot_pending', False):
            return
        loading=bool(getattr(self,'_loading_depth',0))
        self._document_load_generation=getattr(self,'_document_load_generation',0)+1
        job=getattr(self,'_active_document_load',None)
        if job is not None:
            job.cancel()
            self._active_document_load=None
        if loading:
            self._loading_depth=0;self._loading_messages=[];self.refresh_loading_progress()
        selection=(getattr(self,'selected_boutlist_path',None),getattr(self,'selected_boutlist_row_index',None),
                   getattr(self,'selected_boutlist_row_snapshot',None))
        if loading:
            selection=getattr(self,'_last_bout_selection',selection)
        if not self.confirm_save_if_dirty("closing this bout"):
            return
        self.reset_loaded_bout_state(refresh_ui=True,clear_drafts=True)
        self.selected_boutlist_path,self.selected_boutlist_row_index,self.selected_boutlist_row_snapshot=selection
        self._bout_is_open=False
        if self.boutlist_dialog is not None:
            self.boutlist_dialog.center_open_bout()
        self.statusBar().showMessage(tr("Closed current bout"))

    def rebuild_frame_details(self) -> None:
        # draws annotation overlays directly from indexed session rows.
        # This no-op keeps inherited edit paths compatible without rebuilding
        # a full per-frame detail cache after every small edit.
        return None

    def rebuild_track_points_cache(self) -> None:
        # computes selected-ID trails on demand from indexed track rows,
        # avoiding a global all-track trajectory cache.
        return None

    def clean_annotation_save_stem(self) -> str:
        from inference.inference_artifacts import clean_video_stem
        if self.session.video_path is not None:
            return clean_video_stem(self.session.video_path)
        if self.session.annotation_path is not None:
            stem = clean_video_stem(self.session.annotation_path)
            return re.sub(r"_(edited|manual_merged)(_\d{8}_\d{6})?$", "", stem, flags=re.IGNORECASE) or "annotations"
        return "annotations"

    def current_annotation_timestamp(self) -> str | None:
        from inference.inference_artifacts import RESULT_SUFFIX_PATTERN
        for path in [self.session.annotation_path, Path(str(getattr(self, "last_export_path", "") or ""))]:
            if not path:
                continue
            match = re.search(RESULT_SUFFIX_PATTERN + r"_(\d{8}_\d{6})", Path(path).stem, flags=re.IGNORECASE)
            if match:
                return match.group(1)
        return None

    def export_canvas_size(self):
        geometry = self.camera_canvas_geometry() if self.camera_expanded_canvas_enabled() else None
        if geometry:
            return int(geometry['width']), int(geometry['height'])
        return self.session.annotation_view_size()

    def reset_export_selection(self, saved=None):
        if self.export_settings_dialog is not None:
            self.export_settings_dialog.reject()
        self._export_request = None
        saved = saved if isinstance(saved, dict) else {}
        rect = saved.get('frame_rect')
        positions = saved.get('hud_positions')
        self.export_hud_positions = {
            key: xy for key, xy in (positions.items() if isinstance(positions, dict) else ())
            if isinstance(xy, list) and len(xy) == 2 and all(type(v) in (int, float) and 0 <= v <= 1 for v in xy)}
        self.export_crop_controller.hud_rects.clear()
        self.export_crop_controller.hud_drag = None
        valid = (isinstance(rect, list) and len(rect) == 4 and all(isinstance(n, int) for n in rect)
                 and min(rect[:2]) >= 0 and min(rect[2:]) > 0)
        self.export_selection = dict(range_text=str(saved.get('range_text') or ''),
                                     range_start_end=int(bool(saved.get('range_start_end'))),
                                     frame_rect=tuple(rect) if valid else None)
        self.update_tracking_timeline()
        self.canvas.update()

    def analysis_export_range_text(self):
        ranges = self.session.analysis_ranges() or [(1, self.session.max_frame)]
        return ranges_to_text(ranges)

    def export_range_text(self):
        if self.export_selection.get('range_start_end'):
            return self.analysis_export_range_text()
        return self.export_selection.get('range_text', '')

    def open_export_settings_dialog(self) -> None:
        if self.export_settings_dialog is not None:
            self.export_settings_dialog.show()
            self.export_settings_dialog.raise_()
            return
        self._saved_export_selection = self.export_selection.copy()
        dialog = ExportSettingsDialog(
            self.settings, self, min_frame=1, max_frame=max(1, int(self.session.max_frame)),
            analysis_start=self.session.working_analysis_start_frame,
            analysis_end=self.session.effective_analysis_end(),
            selection=self.export_selection, canvas_size=self.export_canvas_size())
        self.export_settings_dialog = dialog
        dialog.crop_pick_btn.setEnabled(bool(self.session.video_path or self.session.annotation_path))
        dialog.previewChanged.connect(self.preview_export_selection)
        dialog.pickRequested.connect(self.export_crop_controller.start)
        dialog.accepted.connect(self.accept_export_settings)
        dialog.rejected.connect(self.reject_export_settings)
        dialog.show()

    def preview_export_selection(self):
        dialog = self.export_settings_dialog
        if dialog is None:
            return
        from rendering.export_annotations import crop_bounds
        values = dialog.values()
        self.export_selection.update({key: values[key] for key in ('range_text', 'range_start_end')})
        try:
            size = self.export_canvas_size()
            bounds = crop_bounds(values['frame_rect'], *size)
            self.export_selection['frame_rect'] = None if bounds == (0, 0, *size) else bounds
        except ValueError:
            pass
        self.update_tracking_timeline()
        self.canvas.update()

    def save_export_settings(self):
        self.preview_export_selection()
        values = self.export_settings_dialog.values()
        for key in ('ffmpeg_path', 'encoder', 'preset', 'quality', 'render_workers', 'time_policy', 'scan_mode'):
            self.settings.setValue('export/'+key, values[key])
        self.settings.setValue('export/speed', values['export_speed'])
        if self.session.video_path:
            self.settings.setValue('export/audio', int(values['keep_audio']))
            self.settings.setValue('export/normalize_audio', values['normalize_audio'])
            for key, value in values['loudness'].items():
                self.settings.setValue('export/loudness_'+key, value)
        for key in ('cfr_fps', 'export_speed', 'export_speed_fixed'):
            self.export_selection[key] = values[key]
        self._saved_export_selection = self.export_selection.copy()
        workers = int(values['render_workers'])
        save_overlay_worker_settings(self.settings, self.overlay_preview_workers_spin.value(), workers)
        self.set_widget_value_quietly(self.overlay_export_workers_spin, workers)
        self.settings.sync()
        self.update_file_panel()
        self.remember_project_display_styles()
        self.statusBar().showMessage(tr('Export settings saved.'), 3000)

    def accept_export_settings(self, *, destination=None):
        self.preview_export_selection()
        self._export_request = dict(self.export_settings_dialog.values(),
                                    frame_rect=self.export_selection.get('frame_rect'),
                                    range_text=self.export_range_text())
        self.reject_export_settings()
        if destination is None:
            self._start_video_export()
        else:
            self._start_video_export(destination=destination)

    def reject_export_settings(self):
        self.export_selection = self._saved_export_selection.copy()
        self.export_crop_controller.start(False)
        dialog, self.export_settings_dialog = self.export_settings_dialog, None
        if dialog is not None:
            dialog.deleteLater()
        self.update_tracking_timeline()
        self.canvas.update()

    def save_annotations_as(self) -> None:
        OperationsFileMixin._save_annotations(self, save_as=True)

    def save_current_annotations(self) -> None:
        OperationsFileMixin._save_annotations(self, save_as=False)

    def prepare_save_raw_source(self, output_path):
        from core.annotation_store import resolve_raw_source, check_raw_identity
        from inference.raw_inference_cache import read_metadata
        values = self.session.metadata
        raw_path = values.get('raw_cache')
        inference = getattr(self, 'inference_ui', None)
        if (not raw_path and values.get('raw_storage') != 'omitted' and inference and
                inference.raw_cache and self.session.video_path and
                inference.raw_video == Path(self.session.video_path).resolve()):
            raw_path = inference.raw_cache
        try:
            raw_path = resolve_raw_source(raw_path, self.session.annotation_path or output_path,
                                         project=self.session.last_saved_path or self.session.annotation_path,
                                         expected=values.get('raw_metadata'))
            if raw_path:
                return dict(raw_cache=str(raw_path), raw_metadata=read_metadata(raw_path), raw_storage='embedded')
            return {}
        except (OSError, ValueError, sqlite3.Error) as exc:
            problem = str(exc)
        while True:
            dialog = QMessageBox(QMessageBox.Icon.Warning, "Raw detections unavailable",
                                 help_message('file.raw_unavailable', error=problem),
                                 QMessageBox.StandardButton.Cancel, self)
            locate = dialog.addButton(tr("Locate raw..."), QMessageBox.ButtonRole.ActionRole)
            omit = dialog.addButton(tr("Save without raw"), QMessageBox.ButtonRole.AcceptRole)
            dialog.setDefaultButton(locate)
            dialog.exec()
            if dialog.clickedButton() == omit:
                return dict(raw_cache=None, raw_metadata=None, raw_source_id=None, raw_storage='omitted')
            if dialog.clickedButton() != locate:
                return None
            path, _ = get_open_file_name(self, tr("Locate raw detections"), str(raw_path or output_path),
                                        "Raw inference cache or result (*.sqlite *.sqlite3 *.db)")
            if not path:
                return None
            try:
                raw_metadata = read_metadata(path)
                check_raw_identity(raw_metadata, values.get('raw_metadata'))
                return dict(raw_cache=str(Path(path).resolve()), raw_metadata=raw_metadata, raw_storage='embedded')
            except (OSError, ValueError, sqlite3.Error) as exc:
                problem = str(exc)

    def _save_annotations(self, *, save_as: bool, destination: Path | None = None, metric_csv: bool = False) -> None:
        if getattr(self, '_processing_depth', 0) or getattr(self,'_active_document_load',None) is not None:
            return
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.save()
        provisional = False
        if getattr(self, 'video_index_pending', lambda: False)():
            choice = self.picture_save_choice()
            if choice == 'cancel':
                return
            if choice == 'copy':
                save_as = True
                provisional = self.video_index_pending()
        action = "save_annotations_as" if save_as else "save_current_annotations"
        if not provisional and self.defer_until_picture_index(action):
            return
        if not self.finish_tracking():
            return
        if not provisional and self.defer_until_picture_index(action):
            return
        def has_project_data():
            session = self.session
            return bool(not session.working_df.empty or session.annotation_path or session.last_saved_path
                        or session.commands or (session.video_path and session.dirty))

        if not has_project_data():
            controller = self.inference_ui
            if controller.result_path is not None and controller.result_video and self.session.video_path is not None and Path(controller.result_video).resolve() == Path(self.session.video_path).resolve():
                if not controller.load_result():
                    return
            elif self.inference_process is not None:
                QMessageBox.information(self, tr("Inference preview"), tr("Inference is still running. Pause or stop to load its partial result, or wait for the final result before saving annotations."))
                return
        if not has_project_data():
            QMessageBox.warning(self, tr("Nothing to save"), tr("Open or create annotations first."))
            return
        if (getattr(self, 'annotation_save_snapshot_pending', False)
                or self.annotation_save_thread is not None):
            QMessageBox.information(self, tr("Save running"), tr("The annotation database is already being saved."))
            return
        previous_project = self.session.last_saved_path or self.session.annotation_path
        if previous_project and self.session.requires_separate_save(previous_project):
            save_as = True
        self._review_submission = None
        review_target = getattr(self.session, 'review_queue_target', None)
        review_source = None
        if review_target is not None and not save_as:
            from ui.review_queue import validate_active_review
            try:
                review_source = validate_active_review(self)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, tr('Save failed'), tr(str(exc)))
                return
            if review_target[1] is not None and review_source.suffix.lower() == '.csv':
                QMessageBox.warning(self, tr('Save failed'),
                                    tr('This Boutlist review targets a legacy CSV. Save As to SQLite and update annotation_file before continuing.'))
                return
        target_only = bool(getattr(self, 'save_target_only', False)) and (review_target is None or save_as)
        target_ranges = (self.session.analysis_ranges() or [(1, self.session.max_frame)]) if target_only else []
        frame_range = (target_ranges[0] if len(target_ranges) == 1 else tuple(target_ranges)) if target_ranges else None
        stem = self.clean_annotation_save_stem()
        previous = review_source or previous_project
        first_save = not previous or (review_target is None and (
            Path(previous).suffix.lower() not in {'.sqlite', '.sqlite3', '.db'}
            or Path(previous).resolve() == getattr(self.session, '_inference_source', None)))
        source = (self.session.video_path if first_save else None) or previous or self.session.video_path
        default_dir = (Path(source).parent if source else
                       resolve_config_path(self.settings.value("paths/last_save_dir", "."), SCRIPT_DIR))
        stamp_suffix = f"_{time.strftime('%Y%m%d_%H%M%S')}" if save_as else ""
        default_path = default_dir / f"{stem}_annotations{stamp_suffix}.sqlite"
        if target_only:
            suffix = f"{target_ranges[0][0]}_{target_ranges[0][1]}" if len(target_ranges) == 1 else "analysis_ranges"
            default_path = default_dir / f"{stem}_annotations_segment_{suffix}{stamp_suffix}.sqlite"
        if provisional:
            default_path = default_path.with_stem(default_path.stem + '_estimated')
        selected_filter = 'Registered metric CSV (*.csv)' if metric_csv else ''
        if destination is not None:
            if not save_as or destination.exists() or destination.is_symlink():
                raise ValueError('Save As requires a new destination.')
            out_path = str(destination)
        elif not save_as and not target_only and not first_save:
            out_path = str(previous)
        else:
            filters = "SQLite result (*.sqlite)"
            if save_as and not provisional:
                filters += ";;Legacy CSV (*.csv);;Registered metric CSV (*.csv)"
            out_path, selected_filter = QFileDialog.getSaveFileName(self, tr("Save annotations"), str(default_path), tr(filters))
        if not out_path:
            return
        registered_csv = save_as and selected_filter in ('Registered metric CSV (*.csv)', tr('Registered metric CSV (*.csv)'))
        csv_export = save_as and (registered_csv or Path(out_path).suffix.lower() == '.csv' or selected_filter == 'Legacy CSV (*.csv)')
        if csv_export:
            out_path = str(Path(out_path).with_suffix('.csv'))
        elif Path(out_path).suffix.lower() not in {'.sqlite', '.sqlite3', '.db'}:
            out_path += '.sqlite'
        if provisional and (csv_export or Path(out_path).exists()):
            QMessageBox.warning(self, tr("Save failed"), tr("Choose a new SQLite filename for the estimated copy."))
            return
        if self.session.requires_separate_save(out_path):
            QMessageBox.warning(self, tr('Save failed'),
                                tr('Incremental save is unavailable for the source. Choose a new filename.'))
            return
        if target_only and self.session.is_protected_segment_target(out_path):
            QMessageBox.warning(self, tr('Save failed'), tr('Save the selected ranges to a separate file.'))
            return
        verify = self.verify_before_save_check.isChecked()
        if verify and not self.show_review_verification_dialog(after_save=True):
            self.statusBar().showMessage(tr("Save canceled: review verification was not confirmed."), 5000)
            QMessageBox.information(
                self,
                tr("Save canceled"),
                tr("The review verification was not confirmed. No file was saved."),
            )
            return
        replace_existing = (save_as or first_save) and Path(out_path).is_file()
        raw_choice = {} if csv_export else self.prepare_save_raw_source(out_path)
        if raw_choice is None:
            return
        self.remember_dir("paths/last_save_dir", out_path)
        # A recovery snapshot serializes the same large dataframe.  Do not let
        # its debounce timeout compete with the explicit CSV save.
        if hasattr(self, "recovery_debounce_timer"):
            self.recovery_debounce_timer.stop()
        progress_key = ('annotation-save', object())
        self.annotation_save_snapshot_pending = True
        save_gate = SaveGate()
        save_stages = {
            'prepare': tr('Preparing annotation save... (Esc to cancel)'),
            'cancel': tr('Canceling annotation save...'),
            'write': tr('Writing annotations...'),
            'commit': tr('Committing SQLite transaction...'),
            'finish': tr('Finishing annotation save...'),
        }

        def show_save_stage(stage):
            text = save_stages[stage]
            self.set_background_progress(progress_key, text)
            self.statusBar().showMessage(text)

        def cancel_save():
            if save_gate.cancel():
                show_save_stage('cancel')

        save_filter = ProcessingInputFilter(self, cancel_save)
        QApplication.instance().installEventFilter(save_filter)

        def remove_save_filter():
            QApplication.instance().removeEventFilter(save_filter)
            save_filter.deleteLater()

        def show_save_cancelled():
            self.set_background_progress(progress_key)
            self.statusBar().showMessage(tr('Annotation save canceled.'), 8000)

        show_save_stage('prepare')
        try:
            QApplication.processEvents()
            save_gate.check()
            compact_metadata_text = json.dumps(
                self.compact_session_metadata(),
                ensure_ascii=True,
                separators=(",", ":"),
            )
            info_events_text = json.dumps(
                self.compact_session_events(),
                ensure_ascii=True,
                separators=(",", ":"),
            )
            scale_payload = self.compact_scale_calibration()
            scale_calibration_text = compact_scale_json(scale_payload) if scale_payload is not None else ""
            camera_payload = self.camera_save_payload()
            saving_session = self.session
            from ui.time_review import timeline_for_save, review_states
            source_clock_fields = dict(geometry_timeline=timeline_for_save(self),
                                       geometry_review_states=review_states(self))
            if provisional:
                source_clock_fields['geometry_timeline']['frame_mapping'] = 'provisional'
            match_fields = self.saved_match_metadata()
            display_styles = self.remember_project_display_styles()
            saved_project_state = self.capture_project_state(frozen=True)
            saving_document = getattr(saving_session, '_document_generation', 0)
            save_source = copy.copy(saving_session)
            if not csv_export:
                saved_project_state[1][PROJECT_DISPLAY_STYLE_KEY] = display_styles
                sqlite_styles = self.sqlite_display_styles(display_styles)
                save_source.metadata = {**saving_session.metadata, PROJECT_DISPLAY_STYLE_KEY: sqlite_styles}
            save_source._save_command_signatures = {}
            save_state = self.compact_save_check.checkState()
            compact_save = provisional or csv_export or save_state == Qt.CheckState.Checked
            history_entries = [] if compact_save else copy.deepcopy(self.history_entries_for_log())
            verification_fields = self.verification_keys()
            undo_state = (self.capture_saved_undo_state(copy_working=False)
                          if save_state == Qt.CheckState.Unchecked and not (target_only or csv_export or provisional) else None)
            binding_model = copy.copy(self.manual_binding_model)
            for name in ('ignored_frames', 'manual_only_frames'):
                setattr(binding_model, name, {key: set(values) for key, values in getattr(binding_model, name).items()})
            binding_model.transactions = dict(binding_model.transactions)
            binding_model.final_id_by_manual = dict(binding_model.final_id_by_manual)
            binding_model.finalized_tracks = dict(binding_model.finalized_tracks)
            project_bindings = self.project_persisted_manual_binding_state
            event_types = copy.deepcopy(list(self.event_type_map().values()))
            save_revision = int(self._annotation_revision)
            review_submission=getattr(self,"_review_submission",None)
            saved_point_fields = copy.deepcopy(self.annotation_save_boutlist_fields(
                match_fields, camera_payload['camera_enabled']))
            QApplication.processEvents()
            save_gate.check()
            self._review_submission = None
        except SaveCancelled:
            self.annotation_save_snapshot_pending = False
            remove_save_filter()
            show_save_cancelled()
            if self.session.dirty:
                self.schedule_recovery_snapshot()
            return
        except Exception as exc:
            remove_save_filter()
            self.annotation_save_snapshot_pending = False
            self.set_background_progress(progress_key)
            if self.session.dirty:
                self.schedule_recovery_snapshot()
            self.statusBar().showMessage(tr('Save failed'), 8000)
            QMessageBox.critical(self, tr("Save failed"), tr(str(exc)))
            return

        session_snapshot, save_token = None, None

        def prepare_snapshot():
            nonlocal session_snapshot, save_token
            from matching.manual_binding_model import encode_ignored_frame_ranges
            save_gate.check()
            session_snapshot, save_token = save_source.prepare_save(
                Path(out_path), history_entries=history_entries, force_full=provisional or target_only or csv_export,
                compact=compact_save, retain_commands=False,
            )
            save_gate.check()
            if provisional:
                session_snapshot.working_df.drop(columns=['_picture_refs'], errors='ignore', inplace=True)
            session_snapshot._verification_fields = verification_fields
            if undo_state is not None:
                cow = int(pd.__version__.split('.')[0]) >= 3 or pd.options.mode.copy_on_write is True
                undo_state['working_df'] = undo_state['working_df'].copy(deep=not cow)
                session_snapshot.undo_state = undo_state
            project_bindings(session_snapshot.working_df, binding_model, persist_ranges=session_snapshot.save_mode != 'delta')
            session_snapshot.store_metadata = {
                'manual_binding_ignored_ranges': json.loads(encode_ignored_frame_ranges(binding_model.ignored_frames) or '{}'),
                'manual_binding_manual_only_ranges': json.loads(encode_ignored_frame_ranges(binding_model.manual_only_frames) or '{}'),
                'event_types': event_types,
                **match_fields,
                **source_clock_fields,
                'camera_motion': int(camera_payload['camera_enabled']),
            }
            session_snapshot.metadata.update(raw_choice)
            return session_snapshot

        thread = QThread(self)
        worker = AnnotationSaveWorker(
            None,
            Path(out_path),
            history_entries,
            compact_metadata_text,
            info_events_text,
            scale_calibration_text,
            camera_payload,
            frame_range=frame_range,
            replace_existing=replace_existing,
            save_gate=save_gate,
            prepare_snapshot=prepare_snapshot,
            registered_csv=registered_csv,
        )
        worker.moveToThread(thread)
        relay = AnnotationSaveGuiRelay(self)
        self.annotation_save_thread = thread
        from ui.reviewer_workflows import job_start, job_end
        job = job_start(self, 'csv' if csv_export else 'save', cancel_save, out_path)
        self.annotation_save_worker = worker
        self.annotation_save_gui_relay = relay
        self.annotation_save_revision = save_revision
        self.annotation_save_snapshot_pending = True
        self.save_btn.setEnabled(False)
        self.save_current_btn.setEnabled(False)
        post_save: dict[str, object | None] = {
            "result": None,
            "error": None,
            "ui_finished": False,
            "dialogs_scheduled": False,
        }

        def snapshot_ready() -> None:
            self.annotation_save_snapshot_pending = False

        def show_saved(title, paths, note='') -> None:
            if not isValid(self) or getattr(self, '_closing', False):
                return
            self.set_background_progress(progress_key)
            if destination is None:
                QMessageBox.information(self, tr(title), note or tr("Saved"), paths=paths)
            else:
                self.statusBar().showMessage(' · '.join(filter(None, [tr(title), *map(str, paths), note])), 8000)

        def show_post_save_dialogs() -> None:
            if not isValid(self) or getattr(self, '_closing', False):
                return
            error = post_save.get("error")
            if error:
                self.set_background_progress(progress_key)
                QMessageBox.critical(self, tr("Save failed"), tr(str(error)))
                return
            result = post_save.get("result")
            if not result:
                return
            csv_out, log_out, metadata_out = result
            paths = [p for p in (csv_out, log_out) if p]
            if provisional:
                show_saved("Saved", paths, tr("Estimated copy saved. Save again after indexing to keep corrected frames."))
                return
            if (not target_only and review_submission and getattr(self.session, 'review_queue_target', None) is review_target
                    and self._annotation_revision == save_revision == review_submission[5]):
                self.prompt_update_boutlist_fields(review_submission[4], reason="Saved verification",
                                                   include_empty=True, saved_review=review_submission)
            if csv_export:
                if metadata_out:
                    paths.append(metadata_out)
                show_saved("CSV exported", paths, tr("The current working file is unchanged. Use Save to persist the complete SQLite project."))
                return
            if target_only:
                show_saved("Saved", paths)
                return
            if self.session is not saving_session or getattr(self.session, '_document_generation', 0) != saving_document:
                show_saved("Saved", paths)
                return
            if review_target is not None:
                current_target = getattr(self.session, 'review_queue_target', None)
                if not save_as and current_target is review_target and review_target[1] is not None:
                    prior = getattr(saving_session, 'review_queue_saved_points', {})
                    snapshot = self.selected_boutlist_row_snapshot or {}
                    changed = {key: value for key, value in saved_point_fields.items()
                               if key in snapshot and key in prior
                               and not boutlist_values_equal(key, prior[key], value, review_target[1])}
                    if not changed or self.prompt_update_boutlist_fields(
                            changed, reason="Saved review points", include_empty=True, sync_review_points=True):
                        saving_session.review_queue_saved_points = saved_point_fields
                show_saved("Saved", paths)
                return

            if destination is not None and not self.selected_boutlist_row_snapshot:
                show_saved("Saved", paths)
                return
            annotation = {"annotation_file": str(Path(csv_out).resolve())}
            reason = tr("The edited annotation database was saved. Use it as this bout's annotation_file?")
            if self.selected_boutlist_row_snapshot:
                prompts = [lambda: self.prompt_update_boutlist_fields(
                    {**annotation, **saved_point_fields}, reason=reason, include_empty=True)]
            else:
                prompts = [
                    lambda: self.prompt_update_boutlist_fields(annotation, reason=reason),
                    lambda: self.prompt_update_boutlist_fields(saved_point_fields,
                        reason="The saved annotation metadata differs from the Boutlist. Update it?", include_empty=True),
                ]

            def run_prompt(index: int = 0) -> None:
                if not isValid(self) or getattr(self, '_closing', False):
                    return
                if (self.session is not saving_session
                        or getattr(self.session, '_document_generation', 0) != saving_document
                        or getattr(self.session, 'review_queue_target', None) is not review_target
                        or index >= len(prompts)):
                    show_saved("Saved", paths)
                    return
                self.raise_()
                self.activateWindow()
                prompts[index]()
                # Return through the event loop between modal dialogs.  This
                # prevents the mouse/key release that closes one dialog from
                # immediately accepting or rejecting the next one.
                defer_open_window_callback(self, 150, lambda: run_prompt(index + 1))

            # Ask about the first boutlist update immediately. Showing the
            # generic Saved dialog first made all useful follow-up questions
            # appear delayed and could leave them behind the main window.
            run_prompt()

        def schedule_post_save_dialogs() -> None:
            if bool(post_save.get("dialogs_scheduled")):
                return
            if post_save.get("result") is None and post_save.get("error") is None:
                return
            post_save["dialogs_scheduled"] = True
            defer_open_window_callback(self, 0, show_post_save_dialogs)

        def finish_save_ui() -> None:
            if not bool(post_save.get("ui_finished")):
                post_save["ui_finished"] = True
                remove_save_filter()
                self.annotation_save_snapshot_pending = False
                self.save_btn.setEnabled(True)
                self.save_current_btn.setEnabled(True)
                if self.session.dirty:
                    self.schedule_recovery_snapshot()
            schedule_post_save_dialogs()

        def cleanup_save() -> None:
            # finished is emitted before QThread has completed all deferred
            # deletions. Join that final teardown before dropping its worker's
            # Python wrapper on the GUI thread.
            if not thread.wait(100):
                QTimer.singleShot(10, self, cleanup_save)
                return
            # File completion and the follow-up dialogs must not depend on the
            # worker event loop reaching QThread.finished.  Some large saves
            # finished writing successfully but left the command tabs disabled
            # while Qt waited for thread teardown.
            finish_save_ui()
            self.annotation_save_thread = None
            self.annotation_save_worker = None
            self.annotation_save_gui_relay = None
            self.annotation_save_revision = -1
            relay.deleteLater()
            thread.deleteLater()

        def on_finished(result: object) -> None:
            job_end(self, job, 'completed')
            post_save["result"] = result
            if (not provisional and not target_only and not csv_export and not (review_target is not None and save_as)
                    and self.session is saving_session and getattr(self.session, '_document_generation', 0) == saving_document):
                self.last_annotation_save_path = Path(result[0])
                saving_session._save_command_signatures[save_token] = save_source._save_command_signatures[save_token]
                saving_session.mark_saved(save_token, session_snapshot.saved_store_revision, Path(result[0]))
                saving_session._inference_source = None
                saving_session.adopt_saved_camera_solution(
                    session_snapshot, current_camera=self.compact_camera_state())
                saving_session.metadata.update(raw_choice)
                if not saving_session.dirty:
                    saving_session.metadata.update(match_fields)
                    saving_session.metadata.update(source_clock_fields)
                saving_session.metadata['export_frame_range'] = list(frame_range) if frame_range else None
                if raw_choice.get('raw_cache'):
                    saving_session.metadata.update(raw_cache=str(Path(result[0]).resolve()), raw_storage='embedded')
                saving_session._saved_project_state = saved_project_state
                saving_session._inherited_style_values = {
                    k: v for k, v in display_styles['global'].items()
                    if compact_save or k not in sqlite_styles.get('global', {})}
                if self._current_project_display_styles == display_styles:
                    saving_session.metadata[PROJECT_DISPLAY_STYLE_KEY] = display_styles
                self.refresh_settings_dirty_state()
            self.update_window_title()
            finish_save_ui()
            thread.quit()

        def on_failed(message: str) -> None:
            job_end(self, job, 'failed', message)
            post_save["error"] = str(message)
            self.statusBar().showMessage(help_message('file.save_failed', v0=message))
            finish_save_ui()
            thread.quit()

        def on_cancelled() -> None:
            job_end(self, job, 'cancelled')
            finish_save_ui()
            show_save_cancelled()
            thread.quit()

        # PySide can dispatch the overridden run slot through the GUI
        # thread with AutoConnection. QThread emits started on its own thread.
        thread.started.connect(worker.run, Qt.ConnectionType.DirectConnection)
        worker.stageChanged.connect(relay.accept_stage, Qt.ConnectionType.QueuedConnection)
        worker.cancelled.connect(relay.accept_cancelled, Qt.ConnectionType.QueuedConnection)
        relay.stageChanged.connect(show_save_stage)
        relay.cancelled.connect(on_cancelled)
        # These callbacks mutate Qt widgets and must run on the GUI thread.
        # Explicit queued connections also ensure the save worker has returned
        # from its signal emission before thread shutdown starts.
        worker.snapshotReady.connect(
            relay.accept_snapshot_ready,
            Qt.ConnectionType.QueuedConnection,
        )
        worker.finished.connect(
            relay.accept_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        worker.failed.connect(
            relay.accept_failed,
            Qt.ConnectionType.QueuedConnection,
        )
        relay.snapshotReady.connect(snapshot_ready)
        relay.finished.connect(on_finished)
        relay.failed.connect(on_failed)
        # Retain the worker until its event loop finishes. Deleting it on the
        # result signal races GUI cleanup of the Python wrapper in PySide.
        # As for video export, route final cleanup through a GUI-owned slot.
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(relay.accept_thread_finished, Qt.ConnectionType.QueuedConnection)
        relay.threadFinished.connect(cleanup_save)
        # CSV conversion still contains GIL-heavy pandas/string work. Running
        # it at low OS priority keeps repaint and dialog delivery responsive
        # without changing the immutable snapshot or file contents.
        thread.start(QThread.Priority.LowPriority)

    def video_export_ranges(self, text):
        # The export dialog covers the entire video, including the lead-in before any boxes.
        return parse_frame_ranges(text, min_frame=1, max_frame=self.session.max_frame)

    def _start_video_export(self, *, destination=None) -> None:
        if self.defer_until_picture_index("_start_video_export"):
            return
        options, self._export_request = self._export_request, None
        if not options or not self.finish_tracking():
            return
        if self.session.working_df.empty:
            QMessageBox.warning(self, tr("Cannot export"), tr("Open or create annotations first."))
            return
        if self.export_thread is not None and self.export_thread.isRunning():
            QMessageBox.information(self, tr("Export running"), tr("An export is already running."))
            return
        stamp = time.strftime("%Y%m%d_%H%M%S")
        csv_stamp = self.current_annotation_timestamp() or stamp
        default_name = f"{self.clean_annotation_save_stem()}_annotations_{csv_stamp}_{stamp}.mp4"
        source_path = self.session.video_path or self.session.annotation_path
        fallback_export_dir = source_path.parent if source_path else SCRIPT_DIR
        export_dir = Path(self.remembered_dir("paths/last_export_dir", fallback_export_dir))
        if destination is not None:
            if destination.exists() or destination.is_symlink():
                raise ValueError('Choose a new MP4 filename.')
            out_path = str(destination)
        else:
            out_path, _ = QFileDialog.getSaveFileName(self, tr("Export annotated video"), str(export_dir / default_name), tr("MP4 files (*.mp4);;All files (*.*)"))
        if not out_path:
            return
        self.remember_dir("paths/last_export_dir", out_path)
        encoder, preset = options['encoder'], options['preset']
        quality, render_workers = options['quality'], options['render_workers']
        ffmpeg_path = options['ffmpeg_path']
        ffmpeg_executable = resolve_ffmpeg_executable(ffmpeg_path)
        if not ffmpeg_executable:
            QMessageBox.critical(
                self,
                tr("FFmpeg unavailable"),
                tr('FFmpeg could not be found from: {v0}', v0=(ffmpeg_path)),
            )
            return
        encoders, encoder_probe_error = probe_ffmpeg_encoders(ffmpeg_executable)
        if not encoders:
            QMessageBox.critical(
                self,
                tr("FFmpeg inspection failed"),
                tr(encoder_probe_error or "FFmpeg did not report any usable encoders."),
            )
            return
        if encoder not in encoders:
            if "libx264" not in encoders:
                QMessageBox.critical(
                    self,
                    tr("Export encoder unavailable"),
                    tr("Encoder '{v0}' is not provided by this FFmpeg build, and libx264 is also unavailable.", v0=(encoder)),
                )
                return
            answer = QMessageBox.question(
                self,
                tr("Export encoder unavailable"),
                tr("Encoder '{v0}' is not provided by this FFmpeg build.\n\nUse libx264 for this export?", v0=(encoder)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            encoder = "libx264"
            if preset not in ExportSettingsDialog.PRESETS[encoder]:
                preset = "veryfast"
        ffmpeg_path = ffmpeg_executable
        allowed_presets = ExportSettingsDialog.PRESETS.get(encoder)
        if allowed_presets is not None and preset not in allowed_presets:
            QMessageBox.warning(
                self,
                tr("Invalid export preset"),
                tr("Preset '{v0}' is not valid for encoder '{v1}'. Open File > Export Settings and choose one of: {v2}", v0=(preset), v1=(encoder), v2=(', '.join(p or '(blank)' for p in allowed_presets))),
            )
            return
        export_range_text = options['range_text']
        try:
            frame_ranges = self.video_export_ranges(export_range_text)
        except Exception as exc:
            QMessageBox.warning(self, tr("Invalid export range"), tr(str(exc)))
            return
        if not frame_ranges:
            QMessageBox.warning(self, tr("Invalid export range"), tr("The export range contains no frames."))
            return
        try:
            trail_options = self.export_trail_options()
            display_options = self.export_display_options()
            display_options['frame_rect'] = options['frame_rect']
            records = display_options.get('camera_motion_by_frame', {})
            bad = [fid for start, end in frame_ranges for fid in range(start, end+1)
                   if records.get(fid, {}).get('camera_status') in ('source_fallback', 'unregistered', 'review_unresolved')]
            total = sum(end-start+1 for start, end in frame_ranges)
            if bad and (len(bad) > total * .05 or any(b-a == 2 for a, b in zip(bad, bad[2:]))):
                reply = QMessageBox.question(self, tr('Camera'), tr('Keep source frames where registration failed?')
                    + f' ({len(bad)}/{total})', QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel)
                if reply != QMessageBox.Yes:
                    return
        except Exception as exc:
            QMessageBox.information(self, tr("Export canceled"), tr(str(exc)))
            return
        output_path = Path(out_path)
        progress = ExportProgressWindow(output_path, self)
        progress.show()

        def on_progress(frame: int, total: int) -> None:
            job.update(frame=frame, total=total)
            if self.export_progress_dialog is not None:
                self.export_progress_dialog.set_progress(frame, total)
        time_policy = options['time_policy']
        speed = options['export_speed']
        fixed_fps = options['cfr_fps']
        kwargs = {
            "encoder": encoder,
            "quality": quality,
            "preset": preset,
            "render_workers": render_workers,
            "trail_options": trail_options,
            "display_options": display_options,
            "ffmpeg_path": ffmpeg_path,
            "frame_ranges": frame_ranges,
            "playback_speed": speed,
            "time_policy": time_policy,
            "cfr_fps": fixed_fps if time_policy == 'cfr' else None,
            "cfr_resample": time_policy == 'cfr' and fixed_fps is not None,
            "scan_mode": options['scan_mode'],
            "keep_audio": options['keep_audio'],
            "loudness": options['loudness'] if options.get('normalize_audio') and options['keep_audio'] else None,
            "_run_in_process": True,
            "_trail_alpha_bucket_step": int(self.trail_alpha_bucket_spin.value()) if hasattr(self, "trail_alpha_bucket_spin") else 16,
            "_trail_color_bucket_step": int(self.trail_color_bucket_spin.value()) if hasattr(self, "trail_color_bucket_spin") else 16,
            "_gpu_layer_cache_limit": int(self.gpu_layer_cache_limit_spin.value()) if hasattr(self, "gpu_layer_cache_limit_spin") else 32,
        }
        thread = QThread(self)
        relay = VideoExportGuiRelay(self)
        export_video_info = self.session.video_info()
        if self.session.video_path is None:
            export_video_info["width"], export_video_info["height"] = self.session.annotation_view_size()
            export_video_info["total_frames"] = self.session.max_frame
        export_video_info["frame_markers"] = self.frame_hud_markers()
        export_video_info["info_events"] = self.compact_session_events()
        export_video_info["event_types"] = self.event_type_map()
        worker = VideoExportWorker(
            self.session.video_path,
            self.session.working_df,
            export_video_info,
            output_path,
            kwargs,
        )
        worker.moveToThread(thread)
        self.export_thread = thread
        from ui.reviewer_workflows import job_start, job_end
        job = job_start(self, 'video', worker.cancel, out_path)
        self.export_worker = worker
        self.export_gui_relay = relay
        self.export_progress_dialog = progress

        def cleanup_export() -> None:
            # Retain the Python wrapper until Qt has deleted the worker and
            # completed the thread teardown.
            thread.wait()
            self.export_thread = None
            self.export_worker = None
            self.export_gui_relay = None
            relay.deleteLater()
            thread.deleteLater()

        def on_finished(path_text: str) -> None:
            job_end(self, job, 'completed')
            self.last_export_path = Path(path_text)
            self.update_file_panel()
            elapsed = format_elapsed(time.perf_counter() - progress.started_at)
            progress.mark_finished(path_text)
            self.statusBar().showMessage(tr('Export complete in {v0}: {v1}', v0=(elapsed), v1=(path_text)), 10000)

        def on_failed(message: str) -> None:
            canceled = "canceled by user" in str(message).lower()
            job_end(self, job, 'cancelled' if canceled else 'failed', message)
            if self.export_progress_dialog is not None:
                if canceled:
                    self.export_progress_dialog.mark_canceled()
                else:
                    self.export_progress_dialog.mark_failed(str(message))
            if canceled:
                self.statusBar().showMessage(tr("Export canceled."), 5000)
            else:
                QMessageBox.critical(self, tr("Export failed"), tr(str(message)))
                lowered = str(message).lower()
                if (
                    "opengl export" in lowered
                    or "offscreen opengl" in lowered
                    or "opengl context" in lowered
                    or "shader" in lowered
                ) and hasattr(self, "overlay_export_backend_combo"):
                    answer = QMessageBox.question(
                        self,
                        tr("Use Qt raster renderer?"),
                        tr("The OpenGL export backend failed.\n\n"
                        "Switch Overlay renderer to Qt raster for preview and the next export?\n"
                        "The failed export is not restarted automatically."),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if answer == QMessageBox.StandardButton.Yes:
                        self.overlay_preview_backend_combo.setCurrentText("Qt raster")
                        self.statusBar().showMessage(
                            tr("Overlay renderer changed to Qt raster. Start Export again when ready."),
                            8000,
                        )
                elif (
                    "cuda" in lowered
                    or "gpu overlay" in lowered
                    or "gpu export" in lowered
                ) and hasattr(self, "overlay_export_backend_combo"):
                    answer = QMessageBox.question(
                        self,
                        tr("Use Qt raster renderer?"),
                        tr("The CUDA export backend failed.\n\n"
                        "Switch Overlay renderer to Qt raster for preview and the next export?\n"
                        "The failed export is not restarted automatically."),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.Yes,
                    )
                    if answer == QMessageBox.StandardButton.Yes:
                        self.overlay_preview_backend_combo.setCurrentText("Qt raster")
                        self.statusBar().showMessage(
                            tr("Overlay renderer changed to Qt raster. Start Export again when ready."),
                            8000,
                        )

        thread.started.connect(worker.run)
        progress.cancelRequested.connect(worker.cancel, Qt.ConnectionType.DirectConnection)
        worker.warning.connect(self.report_video_export_warning, Qt.ConnectionType.QueuedConnection)
        worker.progress.connect(
            relay.accept_progress,
            Qt.ConnectionType.QueuedConnection,
        )
        worker.finished.connect(
            relay.accept_finished,
            Qt.ConnectionType.QueuedConnection,
        )
        worker.failed.connect(
            relay.accept_failed,
            Qt.ConnectionType.QueuedConnection,
        )
        relay.progress.connect(on_progress)
        relay.finished.connect(on_finished)
        relay.failed.connect(on_failed)
        relay.finished.connect(thread.quit)
        relay.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(relay.accept_thread_finished, Qt.ConnectionType.QueuedConnection)
        relay.threadFinished.connect(cleanup_export)
        thread.start()

    @Slot(str)
    def report_video_export_warning(self, message: str) -> None:
        if message.startswith("NVENC "):
            self.statusBar().showMessage(tr(message), 10000)
            if self.export_progress_dialog is not None:
                self.export_progress_dialog.title_label.setText(tr(message))
        else:
            self.report_trail_shader_status(message)
