from __future__ import annotations
from app.i18n import tr
from ui.help_text import help_message, set_help
from PySide6.QtCore import QSignalBlocker, QThread
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtCore import Slot
from PySide6.QtWidgets import QAbstractItemView
from PySide6.QtWidgets import QApplication
from ui.widgets import QCheckBox
from ui.widgets import QDialog
from ui.widgets import QDialogButtonBox
from PySide6.QtWidgets import QGridLayout
from PySide6.QtWidgets import QHBoxLayout
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from ui.widgets import QPushButton
from ui.widgets import QTabWidget
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from core.scale_calibration import calibration_to_json_value, declared_uniform_scale
from matching.manual_track_matching import ManualAlignment
from matching.manual_track_matching import ManualTrackBundle
from matching.manual_track_matching import manual_points_by_frame
from matching.manual_track_matching import DEFAULT_VIDEO_REFERENCE, normalize_video_reference, prepare_manual_tracks, resolve_video_alignment_frame
from pathlib import Path
from core.markers import FRAME_MARKERS, marker_input_kind, reference_key
from core.reviewer_core import EditCommand
from core.reviewer_core import bool_keep_mask
from core.reviewer_core import display_track_id
from core.reviewer_core import parse_frame_ranges
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
import math
import numpy as np
import pandas as pd
import traceback
from ui.tables import TABLE_ROW_PAYLOAD_ROLE, apply_table_item_alignment, configure_table_headers
from ui.widgets import QComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit
from workers.matching import ManualLocalMatchWorker, ManualMatchWorker, ManualPrepareWorker


class VideoReferenceEdit(QLineEdit):
    def __init__(self, resolve):
        super().__init__()
        self._resolve = resolve
        self.reference = DEFAULT_VIDEO_REFERENCE
        self.textChanged.connect(self._remember_reference)

    def _remember_reference(self, text):
        self.reference = text

    def _show_text(self, text):
        if self.text() != text:
            with QSignalBlocker(self):
                self.setText(text)

    def set_reference(self, text):
        self.reference = text
        self._show_text(text if self.hasFocus() else self._resolve(text))

    def refresh_display(self):
        if not self.hasFocus() and reference_key(self.reference):
            self._show_text(self._resolve(self.reference))

    def focusInEvent(self, event):
        self._show_text(self.reference)
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.refresh_display()


class OperationsMatchMixin:
    def _build_match_panel(self) -> QWidget:
        panel = QWidget()
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(4, 1, 2, 0)
        outer.setSpacing(2)
        self.match_subtabs = QTabWidget()
        self.match_subtabs.setMaximumHeight(160)
        alignment_page = QWidget()
        alignment_layout = QGridLayout(alignment_page)
        alignment_layout.setContentsMargins(3, 2, 3, 2)
        alignment_layout.setHorizontalSpacing(5)
        alignment_layout.setVerticalSpacing(3)
        binding_page = QWidget()
        binding_layout = QGridLayout(binding_page)
        binding_layout.setContentsMargins(3, 2, 3, 2)
        binding_layout.setHorizontalSpacing(5)
        binding_layout.setVerticalSpacing(3)
        self.match_subtabs.addTab(alignment_page, tr("Alignment"))
        self.match_subtabs.addTab(binding_page, tr("Binding"))
        outer.addWidget(self.match_subtabs)
        outer.addSpacing(5)

        self.match_video_reference_edit = VideoReferenceEdit(self.video_reference_display)
        self.match_trk_capture_spin = SimpleFloatEdit()
        self.match_trk_capture_spin.setRange(-10000000, 10000000)
        self.match_trk_capture_spin.setDecimals(6)
        self.match_trk_capture_spin.setDisplayDecimals(6)
        self.match_trk_capture_spin.clear()
        self.match_trk_first_spin = SimpleIntEdit()
        self.match_trk_last_spin = SimpleIntEdit()
        for widget in [self.match_trk_first_spin, self.match_trk_last_spin]:
            widget.setRange(0, 10000000)
            widget.setSpecialValueText("")
        self.match_trk_fps_spin = SimpleFloatEdit()
        self.match_trk_fps_spin.setRange(0.0, 1000.0)
        self.match_trk_fps_spin.setDecimals(3)
        self.match_trk_fps_spin.setSingleStep(1.0)
        self.match_trk_fps_spin.setBaseMinimumWidth(54)
        self.match_trk_reverse_check = QCheckBox(tr("reversed"))
        self.match_video_reference_edit.editingFinished.connect(self.match_video_reference_edited)

        self.match_shift_spin = SimpleIntEdit()
        self.match_shift_spin.setRange(-10000, 10000)
        self.match_dx_spin = SimpleIntEdit()
        self.match_dy_spin = SimpleIntEdit()
        for widget in [self.match_dx_spin, self.match_dy_spin]:
            widget.setRange(-100000, 100000)
            widget.setSingleStep(1)
        for widget in (self.match_trk_capture_spin, self.match_trk_first_spin, self.match_trk_last_spin,
                       self.match_trk_fps_spin, self.match_shift_spin, self.match_dx_spin, self.match_dy_spin):
            widget.textEdited.connect(self.mark_match_metadata_edited)
        self.match_trk_reverse_check.clicked.connect(self.mark_match_metadata_edited)

        self.match_reprepare_btn = QPushButton(tr("Auto set offset"))
        self.match_apply_offset_btn = QPushButton(tr("Preview"))
        self.match_run_btn = QPushButton(tr("Match"))
        self.match_run_btn.setCheckable(True)
        self.match_confirm_btn = QPushButton(tr("Finalize"))
        self.match_confirm_btn.setCheckable(True)
        self.match_reopen_btn = QPushButton(tr("Reopen"))
        self.match_finalize_track_combo = QComboBox()
        self.match_finalize_track_combo.setPlaceholderText(tr("Manual track"))
        self.match_finalize_track_combo.currentTextChanged.connect(
            self.finalize_track_combo_changed
        )
        self.match_sync_from_boutlist_btn = QPushButton(tr("Sync from"))
        self.match_sync_to_boutlist_btn = QPushButton(tr("Sync to"))
        self.match_summary_label = QLabel(tr("No manual track loaded"))
        self.match_binding_label = QLabel(tr("Binding: automatic nearest-box path matching plus editable frame/segment overrides"))
        self.match_bind_ids_edit = QLineEdit(comma_separated=True)
        self.match_bind_range_edit = QLineEdit(comma_separated=True)
        self.match_bind_range_edit.setPlaceholderText(tr("current frame"))
        self.match_bind_ids_edit.textEdited.connect(self.release_binding_table_field_source)
        self.match_bind_range_edit.textEdited.connect(self.release_binding_table_field_source)
        self.bind_frame_btn = QPushButton(tr("Bind"))
        self.reject_manual_btn = QPushButton(tr("Reject"))
        self.unbind_manual_btn = QPushButton(tr("Unbind"))
        self.ignore_manual_btn = QPushButton(tr("Ignore"))
        self.match_position_source_combo = QComboBox()
        self.match_position_source_combo.addItem("Detected", "auto")
        self.match_position_source_combo.addItem("Mix", "mix")
        self.match_position_source_combo.addItem("Manual", "manual")
        self.match_transition_frames_spin = SimpleIntEdit()
        self.match_transition_frames_spin.setRange(0, 120)
        self.match_transition_frames_spin.setValue(3)
        self.match_reprepare_btn.clicked.connect(self.reprepare_manual_tracks_from_controls_confirmed)
        self.match_apply_offset_btn.clicked.connect(self.preview_manual_alignment_from_controls)
        self.match_run_btn.clicked.connect(self.toggle_manual_match_run)
        self.match_confirm_btn.clicked.connect(self.confirm_manual_merge)
        self.match_reopen_btn.clicked.connect(self.reopen_manual_binding_review)
        self.match_sync_from_boutlist_btn.clicked.connect(
            self.sync_manual_metadata_from_boutlist
        )
        self.match_sync_to_boutlist_btn.clicked.connect(self.sync_manual_metadata_to_boutlist)
        self.bind_frame_btn.clicked.connect(self.bind_selected_manual_to_active_auto)
        self.reject_manual_btn.clicked.connect(
            lambda: self.update_manual_binding_state("reject")
        )
        self.unbind_manual_btn.clicked.connect(
            lambda: self.update_manual_binding_state("unbind")
        )
        self.ignore_manual_btn.clicked.connect(
            self.toggle_manual_ignore_state
        )
        self.match_position_source_combo.activated.connect(lambda _index: self.apply_match_position_policy())
        self.match_transition_frames_spin.editingFinished.connect(self.apply_match_position_policy)
        self.match_bind_ids_edit.textChanged.connect(self.update_match_binding_action_state)
        self.match_bind_range_edit.textChanged.connect(self.update_match_binding_action_state)
        self.match_bind_range_edit.editingFinished.connect(self.invalidate_trail_preview_cache)
        self.match_confirm_btn.setEnabled(False)
        self.match_run_btn.setEnabled(False)
        self.match_link_selection_check = QCheckBox(tr("Link selection"))
        self.match_link_selection_check.setChecked(
            self.edit_link_selection_check.isChecked()
        )
        self.match_link_selection_check.toggled.connect(self.match_link_selection_changed)

        alignment_layout.addWidget(QLabel(tr("Start - End range in trk:")), 0, 0, 1, 2)
        alignment_layout.addWidget(self.match_trk_first_spin, 0, 2)
        alignment_layout.addWidget(self.match_trk_last_spin, 0, 3)
        alignment_layout.addWidget(QLabel(tr("Fps of trk:")), 0, 4, alignment=Qt.AlignRight)
        alignment_layout.addWidget(self.match_trk_fps_spin, 0, 5)

        alignment_layout.addWidget(QLabel(tr("Calibration frame in trk:")), 1, 0, 1, 2)
        alignment_layout.addWidget(self.match_trk_capture_spin, 1, 2)
        alignment_layout.addWidget(QLabel(tr("align to video")), 1, 3, alignment=Qt.AlignCenter)
        alignment_layout.addWidget(self.match_video_reference_edit, 1, 4)
        alignment_layout.addWidget(self.match_trk_reverse_check, 1, 5)

        alignment_layout.addWidget(QLabel(tr("x/y offset:")), 2, 0)
        alignment_layout.addWidget(self.match_dx_spin, 2, 1)
        alignment_layout.addWidget(self.match_dy_spin, 2, 2)
        alignment_layout.addWidget(QLabel(tr("Frame offset:")), 2, 3, alignment=Qt.AlignRight)
        alignment_layout.addWidget(self.match_shift_spin, 2, 4)
        alignment_layout.addWidget(self.match_apply_offset_btn, 2, 5, 1, 1)
        alignment_layout.addWidget(QLabel(tr("Boutlist:")), 3, 0)
        alignment_layout.addWidget(self.match_sync_from_boutlist_btn, 3, 1)
        alignment_layout.addWidget(self.match_sync_to_boutlist_btn, 3, 2)
        alignment_layout.addWidget(self.match_reprepare_btn, 3, 3, 1, 2)

        binding_layout.addWidget(self.match_run_btn, 0, 0, 1, 2)
        #binding_layout.addWidget(QLabel("Track:"), 0, 2)
        binding_layout.addWidget(self.match_finalize_track_combo, 0, 2, 1, 2)
        binding_layout.addWidget(self.match_confirm_btn, 0, 4)
        binding_layout.addWidget(self.match_reopen_btn, 0, 5)

        binding_layout.addWidget(QLabel(tr("Involved:  ID:")), 1, 0)
        binding_layout.addWidget(self.match_bind_ids_edit, 1, 1, 1, 2)
        binding_layout.addWidget(QLabel(tr("Range:")), 1, 3, alignment=Qt.AlignCenter)
        binding_layout.addWidget(self.match_bind_range_edit, 1, 4, 1, 2)

        binding_layout.addWidget(self.bind_frame_btn, 2, 0)
        binding_layout.addWidget(self.reject_manual_btn, 2, 1)
        binding_layout.addWidget(self.unbind_manual_btn, 2, 2)
        binding_layout.addWidget(self.ignore_manual_btn, 2, 3)
        binding_layout.addWidget(self.match_link_selection_check, 2, 4, 1, 2)

        binding_layout.addWidget(QLabel(tr("Position when conflicting:")), 3, 0, 1, 2)
        binding_layout.addWidget(self.match_position_source_combo, 3, 2)
        binding_layout.addWidget(QLabel(tr("Transition:")), 3, 3, 1, 1, alignment=Qt.AlignRight)
        binding_layout.addWidget(self.match_transition_frames_spin, 3, 4)
        binding_layout.addWidget(QLabel(tr("frames.")), 3, 5)

        binding_layout.setColumnStretch(5, 1)
        outer.addWidget(self.match_binding_label)
        outer.addWidget(self.match_summary_label)
        self.update_match_position_controls_from_binding_selection()
        self.update_match_binding_action_state()
        for widget in [
            self.match_trk_capture_spin,
            self.match_trk_first_spin,
            self.match_trk_last_spin,
            self.match_trk_fps_spin,
            self.match_trk_reverse_check,
            self.match_shift_spin,
            self.match_dx_spin,
            self.match_dy_spin,
        ]:
            self.register_focus_undo_widget(widget, "match")
        for widget in (self.match_bind_range_edit, self.match_bind_ids_edit):
            self.register_focus_undo_widget(widget, "manual")
        return panel

    def mark_match_metadata_edited(self, *_args) -> None:
        if self.session.annotation_path or not self.session.working_df.empty:
            self.session.mark_metadata_dirty()
            self.update_window_title()

    def current_manual_alignment(self) -> ManualAlignment:
        return ManualAlignment(
            frame_shift=int(self.match_shift_spin.value()) if hasattr(self, "match_shift_spin") else 0,
            dx_px=float(self.match_dx_spin.value()) if hasattr(self, "match_dx_spin") else 0.0,
            dy_px=float(self.match_dy_spin.value()) if hasattr(self, "match_dy_spin") else 0.0,
            corrected_median_px=(self.manual_bundle.alignment.corrected_median_px if self.manual_bundle else math.nan),
            matched_points=(self.manual_bundle.alignment.matched_points if self.manual_bundle else 0),
        )

    def manual_alignment_with_metadata_overrides(
        self,
        alignment: ManualAlignment,
        metadata: dict[str, Any] | None,
    ) -> ManualAlignment:
        meta = dict(metadata or {})

        def override(name: str, fallback: float) -> float:
            if name not in meta or not str(meta.get(name, "")).strip():
                return fallback
            value = safe_float(meta.get(name), math.nan)
            return float(value) if math.isfinite(value) else fallback

        return ManualAlignment(
            frame_shift=int(round(override("frame_offset", float(alignment.frame_shift)))),
            dx_px=float(override("x_offset", float(alignment.dx_px))),
            dy_px=float(override("y_offset", float(alignment.dy_px))),
            corrected_median_px=float(alignment.corrected_median_px),
            matched_points=int(alignment.matched_points),
        )

    def store_manual_alignment_metadata(self, alignment: ManualAlignment) -> None:
        self.manual_metadata["frame_offset"] = int(alignment.frame_shift)
        self.manual_metadata["x_offset"] = int(round(alignment.dx_px))
        self.manual_metadata["y_offset"] = int(round(alignment.dy_px))

    def set_manual_alignment_controls(self, alignment: ManualAlignment) -> None:
        if not hasattr(self, "match_shift_spin"):
            return
        self.match_shift_spin.blockSignals(True)
        self.match_dx_spin.blockSignals(True)
        self.match_dy_spin.blockSignals(True)
        self.match_shift_spin.setValue(int(alignment.frame_shift))
        self.match_dx_spin.setValue(int(round(alignment.dx_px)))
        self.match_dy_spin.setValue(int(round(alignment.dy_px)))
        self.match_shift_spin.blockSignals(False)
        self.match_dx_spin.blockSignals(False)
        self.match_dy_spin.blockSignals(False)

    def set_spin_from_metadata(self, widget: SimpleIntEdit | SimpleFloatEdit, metadata: dict[str, Any], key: str, default: float = 0.0) -> None:
        value = safe_float(metadata.get(key), default)
        if not math.isfinite(value) or value < 0:
            value = default
        widget.blockSignals(True)
        if isinstance(widget, SimpleIntEdit):
            widget.setValue(int(round(value)))
        else:
            widget.setValue(float(value))
        widget.blockSignals(False)

    def metadata_bool(self, value: Any) -> bool:
        if isinstance(value, (bool, np.bool_)):
            return bool(value)
        numeric = safe_float(value, math.nan)
        if math.isfinite(numeric):
            return bool(int(round(numeric)))
        return str(value).strip().lower() in {"1", "true", "yes", "y", "reverse", "reversed"}

    def set_manual_metadata_controls(self, metadata: dict[str, Any] | None = None) -> None:
        if not hasattr(self, "match_video_reference_edit"):
            return
        meta = dict(metadata or {})
        self.match_video_reference_edit.set_reference(str(meta.get('trk_video_reference') or DEFAULT_VIDEO_REFERENCE))
        self.match_trk_capture_spin.blockSignals(True)
        trk_capture=safe_float(meta.get("trk_capture_frame"),math.nan)
        if math.isfinite(trk_capture):self.match_trk_capture_spin.setValue(trk_capture)
        else:self.match_trk_capture_spin.clear()
        self.match_trk_capture_spin.blockSignals(False)
        self.set_spin_from_metadata(self.match_trk_first_spin, meta, "trk_align_first_frame", 0.0)
        self.set_spin_from_metadata(self.match_trk_last_spin, meta, "trk_align_last_frame", 0.0)
        self.set_spin_from_metadata(self.match_trk_fps_spin, meta, "trk_fps", 0.0)
        self.match_trk_reverse_check.blockSignals(True)
        self.match_trk_reverse_check.setChecked(self.metadata_bool(meta.get("trk_reverse", 0)))
        self.match_trk_reverse_check.blockSignals(False)

    def manual_metadata_from_controls(
        self,
        base: dict[str, Any] | None = None,
        *,
        include_alignment: bool = True,
    ) -> dict[str, Any]:
        meta = self.live_manual_marker_metadata(base)
        if hasattr(self, "match_video_reference_edit"):
            meta["trk_video_reference"] = self.match_video_reference_edit.reference.strip() or DEFAULT_VIDEO_REFERENCE
            values = {
                "trk_align_first_frame": int(self.match_trk_first_spin.value()),
                "trk_align_last_frame": int(self.match_trk_last_spin.value()),
            }
            for key, value in values.items():
                if int(value) > 0:
                    meta[key] = int(value)
                else:
                    meta.pop(key, None)
            if self.match_trk_capture_spin.text().strip():
                meta["trk_capture_frame"]=float(self.match_trk_capture_spin.value())
            else:
                meta.pop("trk_capture_frame",None)
            trk_fps = float(self.match_trk_fps_spin.value())
            if trk_fps > 0:
                meta["trk_fps"] = trk_fps
            else:
                meta.pop("trk_fps", None)
            meta["trk_reverse"] = int(self.match_trk_reverse_check.isChecked())
        if include_alignment and hasattr(self, "match_shift_spin"):
            meta["frame_offset"] = int(self.match_shift_spin.value())
            meta["x_offset"] = int(self.match_dx_spin.value())
            meta["y_offset"] = int(self.match_dy_spin.value())
        return meta

    def live_manual_marker_metadata(self, base):
        meta = dict(base or {})
        for key, (attribute, _, _) in FRAME_MARKERS.items():
            meta[key] = getattr(self.session, attribute)
        meta['markers'] = self.session.working_info_points.get('markers') or {}
        meta['marker_types'] = self.marker_definitions()
        return meta

    def apply_manual_spatial_metadata(self, meta: dict[str, Any]) -> None:
        scale = safe_float(meta.get("scale_px_per_cm"), math.nan)
        if (
            math.isfinite(scale)
            and scale > 0
            and not (math.isfinite(float(self.session.scale_px_per_cm or 0.0)) and float(self.session.scale_px_per_cm or 0.0) > 0)
        ):
            self.session.base_scale_px_per_cm = float(scale)
            self.session.scale_px_per_cm = float(scale)
            calibration = calibration_to_json_value(declared_uniform_scale(scale))
            self.session.base_scale_calibration = calibration
            self.session.scale_calibration = calibration.copy()
            self.session.metadata["scale_calibration"] = calibration
            self.session.metadata["scale_px_per_cm"] = float(scale)
            if hasattr(self, "point_scale_edit"):
                self.set_scale_field_text(float(scale))
        hx = safe_float(meta.get("nest_x_px", meta.get("hive_x_px")), math.nan)
        hy = safe_float(meta.get("nest_y_px", meta.get("hive_y_px")), math.nan)
        if math.isfinite(hx) and math.isfinite(hy):
            hive_x = int(round(hx))
            hive_y = int(round(hy))
            if self.session.working_hive_x_px is None and self.session.working_hive_y_px is None:
                self.session.working_hive_x_px = hive_x
                self.session.working_hive_y_px = hive_y

    def preserve_manual_capture_alignment(self, previous_capture_frame):
        """Move both calibration references without moving prepared manual points."""
        meta=self.manual_metadata_from_controls(self.manual_metadata)
        previous=safe_int(previous_capture_frame,None)
        current=safe_int(self.session.working_capture_frame,None)
        if previous is None:meta.pop('capture_frame',None)
        else:meta['capture_frame']=previous
        old_key=self.manual_metadata_key(meta)
        trk_capture=safe_float(meta.get('trk_capture_frame'),math.nan)
        preserved = (reference_key(meta['trk_video_reference']) == 'capture_frame'
                     and marker_input_kind('capture_frame', meta['marker_types']) == 'frame'
                     and previous is not None and current is not None and math.isfinite(trk_capture))
        if preserved:
            video_fps=safe_float(self.session.fps,25.)
            if not math.isfinite(video_fps) or video_fps<=0:video_fps=25.
            trk_fps=safe_float(meta.get('trk_fps'),math.nan)
            if not math.isfinite(trk_fps) or trk_fps<=0:
                trk_fps=safe_float(meta.get('fps'),video_fps)
            if not math.isfinite(trk_fps) or trk_fps<=0:trk_fps=video_fps
            sign=-1 if self.metadata_bool(meta.get('trk_reverse')) else 1
            meta['trk_capture_frame']=trk_capture+sign*(current-previous)*trk_fps/video_fps
        if current is None:meta.pop('capture_frame',None)
        else:meta['capture_frame']=current
        self.manual_metadata=meta
        self.set_manual_metadata_controls(meta)
        if preserved and self.manual_bundle is not None and self._manual_bundle_metadata_key==old_key:
            self._manual_bundle_metadata_key=self.manual_metadata_key(meta)

    def video_reference_display(self, reference):
        if not reference_key(reference):
            return reference
        try:
            frame = resolve_video_alignment_frame(
                self.live_manual_marker_metadata({'trk_video_reference': reference}))
        except ValueError:
            frame = None
        return str(frame) if frame is not None else ''

    def match_video_reference_edited(self) -> None:
        edit = self.match_video_reference_edit
        try:
            reference = normalize_video_reference(edit.reference)
        except ValueError as exc:
            edit.set_reference(str(self.manual_metadata.get('trk_video_reference') or DEFAULT_VIDEO_REFERENCE))
            QMessageBox.warning(self, tr('Video alignment reference'), tr(str(exc)))
            return
        edit.set_reference(reference)
        stored = self.session.working_info_points.get('trk_video_reference', DEFAULT_VIDEO_REFERENCE)
        if reference != stored and (self.session.annotation_path or self.session.video_path):
            if not self.commit_info_points({'trk_video_reference': reference}, note='Set video alignment reference', sync=False):
                edit.set_reference(stored)
                return
        self.manual_metadata['trk_video_reference'] = reference

    def manual_worker_running(self) -> bool:
        return self.manual_worker_thread is not None and self.manual_worker_thread.isRunning()

    def sync_manual_match_button_state(self) -> None:
        if not hasattr(self, "match_run_btn"):
            return
        busy = self.manual_worker_running()
        has_match = not self.manual_match_df.empty
        self.sync_finalize_track_combo()
        track_name = self.current_finalize_track_name()
        locked = bool(
            track_name
            and self.manual_binding_model.is_track_finalized(track_name)
        )
        modified = bool(
            track_name
            and self.manual_binding_model.is_track_modified(track_name)
        )
        alignment_locked = bool(self.manual_binding_model.finalized_tracks)
        self.match_run_btn.blockSignals(True)
        self.match_run_btn.setChecked(
            bool(self.manual_match_enabled and has_match)
        )
        self.match_run_btn.blockSignals(False)
        self.match_run_btn.setEnabled(
            bool(self.manual_bundle is not None and not locked and not busy)
        )
        if hasattr(self, "manual_show_matches_check"):
            self.manual_show_matches_check.setEnabled(
                bool(self.manual_bundle is not None)
            )
        self.match_confirm_btn.setChecked(locked)
        self.match_confirm_btn.setText(
            tr("Recheck" if modified else ("Finalized" if locked else "Finalize"))
        )
        self.match_confirm_btn.setEnabled(
            bool(track_name and ((locked and modified) or (not locked and has_match and not busy)))
        )
        if hasattr(self, "match_reopen_btn"):
            self.match_reopen_btn.setEnabled(bool(locked and not busy))
        names = self.manual_track_names()
        finalized_count = sum(
            self.manual_binding_model.is_track_finalized(name) for name in names
        )
        if names and finalized_count == len(names):
            self.match_binding_label.setText(tr("All tracks finalized"))
        else:
            self.match_binding_label.setText(
                tr("Binding: automatic nearest-box path matching plus editable "
                "frame/range overrides")
            )

        for widget in [
            self.bind_frame_btn,
            self.reject_manual_btn,
            self.unbind_manual_btn,
            self.ignore_manual_btn,
            self.match_position_source_combo,
            self.match_transition_frames_spin,
        ]:
            widget.setEnabled(not locked and not busy)
        for widget in [
            self.match_video_reference_edit,
            self.match_trk_capture_spin,
            self.match_trk_first_spin,
            self.match_trk_last_spin,
            self.match_trk_fps_spin,
            self.match_trk_reverse_check,
            self.match_dx_spin,
            self.match_dy_spin,
            self.match_shift_spin,
            self.match_sync_from_boutlist_btn,
            self.match_sync_to_boutlist_btn,
            self.match_reprepare_btn,
            self.match_apply_offset_btn,
        ]:
            widget.setEnabled(not alignment_locked and not busy)
            if alignment_locked:
                set_help(widget, help_message('operations.match.widget'))
            else:
                widget.setToolTip(tr(""))
        self.update_match_binding_action_state()

    def manual_track_names(self) -> list[str]:
        names: set[str] = set()
        rows = self.manual_track_rows()
        if not rows.empty and "manual_track_name" in rows.columns:
            names.update(
                str(value).strip()
                for value in rows["manual_track_name"].dropna().tolist()
                if str(value).strip()
            )
        if self.manual_bundle is not None:
            for track in self.manual_bundle.tracks:
                if track.empty or "manual_track_name" not in track.columns:
                    continue
                names.update(
                    str(value).strip()
                    for value in track["manual_track_name"].dropna().tolist()
                    if str(value).strip()
                )
        candidates = self.manual_binding_model.candidates
        if not candidates.empty and "manual_track_name" in candidates.columns:
            names.update(
                str(value).strip()
                for value in candidates["manual_track_name"].dropna().tolist()
                if str(value).strip()
            )
        names.update(
            str(value).strip()
            for value in self.manual_binding_model.final_id_by_manual
            if str(value).strip()
        )
        names.update(
            str(value).strip()
            for value in self.manual_binding_model.finalized_tracks
            if str(value).strip()
        )
        return sorted(names)

    def current_finalize_track_name(self) -> str:
        if hasattr(self, "match_finalize_track_combo"):
            value = self.match_finalize_track_combo.currentText().strip()
            if value:
                return value
        return str(self.active_manual_track_name or "").strip()

    def sync_finalize_track_combo(self, preferred: str | None = None) -> None:
        if not hasattr(self, "match_finalize_track_combo"):
            return
        combo = self.match_finalize_track_combo
        names = self.manual_track_names()
        target = str(
            preferred or self.active_manual_track_name or combo.currentText() or ""
        ).strip()
        combo.blockSignals(True)
        try:
            existing = [combo.itemText(index) for index in range(combo.count())]
            if existing != names:
                combo.clear()
                combo.addItems(names)
            if target in names:
                combo.setCurrentText(target)
            elif names and combo.currentIndex() < 0:
                combo.setCurrentIndex(0)
        finally:
            combo.blockSignals(False)

    def finalize_track_combo_changed(self, track_name: str) -> None:
        started_loading = int(getattr(self, "_loading_depth", 0)) == 0
        if started_loading:
            self.begin_loading("Selecting manual track...")
            QApplication.processEvents()
        try:
            self._finalize_track_combo_changed_impl(track_name)
        finally:
            if started_loading:
                self.end_loading()

    def _finalize_track_combo_changed_impl(self, track_name: str) -> None:
        name = str(track_name).strip()
        if not name or name == str(self.active_manual_track_name or ""):
            self.sync_manual_match_button_state()
            return
        rows = self.manual_track_rows(name)
        self.active_manual_track_name = name
        self.selected_track_ids = set()
        self.selected_uids = set()
        self.active_track_id = None
        self.active_uid = None
        self.selected_manual_keys = self.manual_keys_for_names({name})
        self.selected_manual_whole_track_names = {name}
        frames = (
            pd.to_numeric(rows.get("manual_frame_aligned"), errors="coerce")
            .dropna()
            .round()
            .astype(int)
            .tolist()
            if not rows.empty
            else []
        )
        target = self.nearest_frame_value(frames, self.current_frame)
        self.active_manual_frame = int(target) if target is not None else None
        self.selection_indicator_prefer_manual = True
        self.set_manual_id_edit_text()
        self.sync_range_after_id_selection()
        self.update_manual_tables()
        self.update_slider_marks()
        if target is not None and int(target) != int(self.current_frame):
            self.sync_video_to_frame(int(target), update_panels=True)
        else:
            self.refresh_display()
        self.sync_manual_match_button_state()

    def toggle_manual_match_diagnostics(self, checked: bool | None = None) -> None:
        if self.manual_match_df.empty:
            self.clear_manual_match_preview_index()
            return
        enabled = bool(checked) if checked is not None else not self.manual_match_preview_active
        self.manual_match_preview_active = enabled
        if enabled:
            self.rebuild_manual_match_preview_index(active=True)
            self.rebuild_consumed_source_preview_index()
        else:
            self.clear_manual_match_preview_index()
            self.consumed_source_preview_rows_by_frame = {}
        self.invalidate_manual_overlay_caches(refresh=False)
        self.update_slider_marks()
        self.refresh_display()
        self.sync_manual_match_button_state()

    def manual_prepare_scale(self, meta: dict[str, Any]) -> float:
        scale = safe_float(meta.get("scale_px_per_cm"), self.session.scale_px_per_cm)
        if not math.isfinite(scale) or scale <= 0:
            scale = self.session.scale_px_per_cm or 0.0
        return float(scale or 0.0)

    def manual_timing_key(self, meta):
        try:
            reference = resolve_video_alignment_frame(meta)
        except ValueError:
            reference = meta.get('trk_video_reference')
        trk_capture = safe_float(meta.get("trk_capture_frame"), math.nan)
        return (
            reference,
            round(trk_capture,6) if math.isfinite(trk_capture) else None,
            int(self.metadata_bool(meta.get("trk_reverse", 0))),
            round(safe_float(meta.get("trk_fps"), 0.0), 6),
            safe_int(meta.get("trk_align_first_frame"), None),
            safe_int(meta.get("trk_align_last_frame"), None),
        )

    def manual_metadata_key(self, meta: dict[str, Any]) -> tuple[Any, ...]:
        return (
            self.manual_timing_key(meta),
            safe_int(meta.get("frame_offset"), 0),
            safe_int(meta.get("x_offset"), 0),
            safe_int(meta.get("y_offset"), 0),
            round(self.manual_prepare_scale(meta), 6),
            safe_int(meta.get("target_width", meta.get("video_width", meta.get("resolution_width"))), None),
            safe_int(meta.get("target_height", meta.get("video_height", meta.get("resolution_height"))), None),
        )

    def cancel_manual_tasks(self) -> bool:
        worker = getattr(self, 'manual_worker', None)
        local = getattr(self, 'manual_local_match_worker', None)
        active = self.manual_worker_running()
        local_active = self.manual_local_match_running()
        pending = bool(self._manual_local_match_pending_frames)
        if not (active or local_active or pending):
            return False
        if active:
            worker.cancel()
            self._manual_prepare_context = self._manual_match_context = None
            if not getattr(self, '_manual_loading_released', False):
                self._manual_loading_released = True
                self.end_loading()
        if local_active:
            local.cancel()
        self._manual_local_match_generation += 1
        self._manual_local_match_pending_frames.clear()
        self._manual_local_match_pending_names.clear()
        if self._manual_local_match_loading:
            self._manual_local_match_loading = False
            self.end_loading()
        self.statusBar().showMessage(tr('Operation canceled.'), 8000)
        return True

    def cleanup_manual_worker(self) -> None:
        self.manual_worker = None
        self.manual_worker_thread = None
        self.sync_manual_match_button_state()
        self.update_file_panel()
        if not getattr(self,'_manual_loading_released',False):
            self.end_loading()
        self._manual_loading_released=False

    def manual_match_detection_df(self) -> pd.DataFrame:
        work = self.session.working_df
        if work.empty:
            return work.copy()
        # Final rows remain eligible only for their owning manual track. The
        # matcher enforces that ownership and gives a reasonable same-owner
        # Final row priority over ordinary candidates.
        return self.manual_binding_model.ensure_working_columns(work)

    def manual_local_match_running(self) -> bool:
        return (
            self.manual_local_match_thread is not None
            and self.manual_local_match_thread.isRunning()
        )

    def schedule_local_manual_match(
        self,
        *,
        frames: set[int],
        source_uids: set[str] | None = None,
        manual_track_names: set[str] | None = None,
    ) -> None:
        if (
            self.manual_bundle is None
            or self.manual_binding_model.candidates.empty
            or not frames
        ):
            return
        source_uids = {str(value) for value in (source_uids or set()) if str(value)}
        candidates = self.manual_binding_model.candidates
        candidate_frames = pd.to_numeric(
            candidates.get("manual_frame_aligned"),
            errors="coerce",
        ).round().astype("Int64")
        frame_window = {
            frame
            for value in frames
            for frame in range(
                max(int(self.session.min_frame or 1), int(value) - 3),
                min(int(self.session.max_frame or int(value)), int(value) + 3) + 1,
            )
        }
        mask = candidate_frames.isin(sorted(frame_window))
        if source_uids:
            mask |= candidates.get(
                "source_uid",
                pd.Series("", index=candidates.index),
            ).fillna("").astype(str).isin(source_uids)
        requested_names = {
            str(value).strip()
            for value in (manual_track_names or set())
            if str(value).strip()
        }
        names = requested_names or {
            str(value)
            for value in candidates.loc[mask, "manual_track_name"].dropna().tolist()
            if str(value).strip()
        }
        if not names:
            alignment = self.current_manual_alignment()
            for track in self.manual_bundle.tracks:
                if track.empty:
                    continue
                raw_frames = pd.to_numeric(
                    track.get("manual_frame_in_video"),
                    errors="coerce",
                ).round().astype("Int64")
                if not bool(
                    (raw_frames + int(alignment.frame_shift)).isin(
                        sorted(frame_window)
                    ).any()
                ):
                    continue
                names.update(
                    str(value).strip()
                    for value in track.get(
                        "manual_track_name",
                        pd.Series("", index=track.index),
                    ).dropna().tolist()
                    if str(value).strip()
                )
        if not names:
            return
        names = {
            name
            for name in names
            if not self.manual_binding_model.is_track_finalized(name)
        }
        if not names:
            return
        self._manual_local_match_pending_frames.update(frame_window)
        self._manual_local_match_pending_names.update(names)
        self._manual_local_match_generation += 1
        generation = int(self._manual_local_match_generation)
        QTimer.singleShot(160, lambda value=generation: self.start_local_manual_match(value))

    def start_local_manual_match(self, generation: int) -> None:
        if generation != self._manual_local_match_generation:
            return
        if self.manual_local_match_running() or self.manual_worker_running():
            QTimer.singleShot(200, lambda value=generation: self.start_local_manual_match(value))
            return
        if self.manual_bundle is None:
            return
        names = set(self._manual_local_match_pending_names)
        frames = set(self._manual_local_match_pending_frames)
        self._manual_local_match_pending_names.clear()
        self._manual_local_match_pending_frames.clear()
        if not names or not frames:
            return
        if not self._manual_local_match_loading:
            self.begin_loading("Refreshing Match candidates...")
            self._manual_local_match_loading = True
        self._manual_local_match_source_revision = int(self._annotation_revision)
        self._manual_local_match_start_revisions = (
            int(generation),
            int(self.manual_binding_model.candidate_revision),
            int(self.manual_binding_model.binding_revision),
        )
        # A local refresh only needs automatic rows in its small frame window.
        # Normalising the full annotation table here used to copy a long bout on
        # the GUI thread after every Edit.
        source_df = self.session.working_df
        if source_df.empty:
            detection_df = source_df.copy()
        else:
            source_frames = pd.to_numeric(
                source_df.get(
                    "frame",
                    pd.Series(np.nan, index=source_df.index),
                ),
                errors="coerce",
            ).round().astype("Int64")
            detection_df = self.manual_binding_model.ensure_working_columns(
                source_df.loc[source_frames.isin(sorted(frames))].copy()
            )
        if not detection_df.empty and "_review_uid" in detection_df.columns:
            rejected_source_uids = {
                str(source_uid)
                for name in names
                for frame in frames
                for source_uid in self.manual_binding_model.rejected_for(name, frame)
                if str(source_uid).strip()
            }
            if rejected_source_uids:
                detection_df = detection_df.loc[
                    ~detection_df["_review_uid"]
                    .fillna("")
                    .astype(str)
                    .isin(rejected_source_uids)
                ].copy()
        if not detection_df.empty and {"frame", "track_id"}.issubset(detection_df.columns):
            detection_frames = pd.to_numeric(
                detection_df["frame"], errors="coerce"
            ).round().astype("Int64")
            detection_track_ids = pd.to_numeric(
                detection_df["track_id"], errors="coerce"
            ).round().astype("Int64")
            rejected_auto_mask = pd.Series(False, index=detection_df.index)
            for name in names:
                for frame in frames:
                    rejected_auto_ids = self.manual_binding_model.rejected_auto_ids_for(
                        name,
                        frame,
                    )
                    if rejected_auto_ids:
                        rejected_auto_mask |= (
                            detection_frames.eq(int(frame))
                            & detection_track_ids.isin(sorted(rejected_auto_ids))
                        )
            if bool(rejected_auto_mask.any()):
                detection_df = detection_df.loc[~rejected_auto_mask].copy()
        worker = ManualLocalMatchWorker(
            generation,
            detection_df,
            self.manual_bundle.tracks,
            self.current_manual_alignment(),
            self.manual_prepare_scale(self.manual_metadata),
            names,
            frames,
        )
        thread = QThread(self)
        self.manual_local_match_worker = worker
        self.manual_local_match_thread = thread
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(lambda generation, matches, names, frames: QTimer.singleShot(
            0, self, lambda: self.handle_local_manual_match_finished(generation, matches, names, frames)))
        worker.failed.connect(lambda generation, message: QTimer.singleShot(
            0, self, lambda: self.handle_local_manual_match_failed(generation, message)))
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.canceled.connect(thread.quit)
        worker.canceled.connect(worker.deleteLater)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(lambda: QTimer.singleShot(0, self, self.cleanup_local_manual_match))
        thread.finished.connect(thread.deleteLater)
        thread.start()

    @Slot(int, object, object, object)
    def handle_local_manual_match_finished(
        self,
        generation: int,
        match_df: pd.DataFrame,
        names: set[str],
        frames: set[int],
    ) -> None:
        if int(generation) != self._manual_local_match_generation:
            return
        expected_revisions = (
            int(generation),
            int(self.manual_binding_model.candidate_revision),
            int(self.manual_binding_model.binding_revision),
        )
        if (
            self._manual_local_match_source_revision != self._annotation_revision
            or self._manual_local_match_start_revisions != expected_revisions
        ):
            # The edit/binding state changed while this worker was running.
            # Keep the affected scope pending instead of silently leaving stale
            # candidate rows and mismatched overlays behind.
            self._manual_local_match_pending_names.update(
                str(name) for name in names if str(name).strip()
            )
            self._manual_local_match_pending_frames.update(
                int(frame) for frame in frames
            )
            self._manual_local_match_generation += 1
            retry_generation = int(self._manual_local_match_generation)
            QTimer.singleShot(
                0,
                lambda value=retry_generation: self.start_local_manual_match(value),
            )
            return
        match_df = self.apply_manual_match_overrides(match_df)
        self.manual_match_df = self.manual_binding_model.replace_unbound_candidates(
            match_df,
            self.session.working_df,
            manual_track_names=names,
            frames=frames,
        )
        self._manual_match_source_revision = int(self._annotation_revision)
        if self.manual_match_preview_active:
            self.rebuild_manual_match_preview_index(active=True)
            self.rebuild_consumed_source_preview_index()
        self.invalidate_binding_overlay_caches(refresh=False)
        self.update_manual_match_summary()
        if (
            hasattr(self, "manual_table_widget")
            and self.tabs.currentWidget() is self.manual_table_widget
        ):
            self.update_manual_tables()
        self.update_slider_marks()
        self.refresh_display()
        self.refresh_manual_binding_audit_dialog()
        self.statusBar().showMessage(
            tr('Refreshed Match candidates for {v0} manual track(s), {v1} nearby frame(s).', v0=(len(names)), v1=(len(frames))),
            4000,
        )

    @Slot(int, str)
    def handle_local_manual_match_failed(self, generation: int, message: str) -> None:
        if int(generation) != self._manual_local_match_generation:
            return
        self.statusBar().showMessage(
            tr('Local Match refresh failed; affected candidates remain Stale: {v0}', v0=(message)),
            8000,
        )

    def cleanup_local_manual_match(self) -> None:
        self.manual_local_match_worker = None
        self.manual_local_match_thread = None
        self._manual_local_match_start_revisions = None
        if self._manual_local_match_pending_frames:
            generation = int(self._manual_local_match_generation)
            QTimer.singleShot(0, lambda value=generation: self.start_local_manual_match(value))
        elif self._manual_local_match_loading:
            self._manual_local_match_loading = False
            self.end_loading()

    def start_manual_prepare_worker(self, path: Path, meta: dict[str, Any], *, update_alignment: bool, quiet: bool) -> None:
        if self.manual_worker_running():
            QMessageBox.information(self, tr("Manual task running"), tr("Wait for the current manual track task to finish first."))
            return
        self.begin_loading("Loading manual track...",prominent=True)
        worker = ManualPrepareWorker(
            Path(path),
            self.session.working_df.copy(),
            dict(meta),
            self.manual_prepare_scale(meta),
            float(self.session.fps or 25.0),
        )
        thread = QThread(self)
        self.manual_worker = worker
        self.manual_worker_thread = thread
        self._manual_prepare_context = (Path(path), dict(meta), bool(quiet), bool(update_alignment))
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        # Use the window as the Qt context: the handlers are defined on a
        # Python mixin, and PySide may otherwise dispatch them on the worker.
        worker.finished.connect(lambda bundle: QTimer.singleShot(
            0, self, lambda: self.handle_manual_prepare_finished(bundle)))
        worker.failed.connect(lambda message: QTimer.singleShot(
            0, self, lambda: self.handle_manual_prepare_failed(message)))
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.canceled.connect(thread.quit)
        worker.canceled.connect(worker.deleteLater)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(lambda: QTimer.singleShot(0, self, self.cleanup_manual_worker))
        thread.finished.connect(thread.deleteLater)
        thread.start()
        self.sync_manual_match_button_state()

    @Slot(object)
    def handle_manual_prepare_finished(self, bundle: ManualTrackBundle) -> None:
        context = self._manual_prepare_context
        self._manual_prepare_context = None
        if context is None:
            return
        path, meta, quiet, update_alignment = context
        self.finish_manual_prepare(path, meta, bundle, quiet=quiet, update_alignment=update_alignment)

    @Slot(str)
    def handle_manual_prepare_failed(self, message: str) -> None:
        if self._manual_prepare_context is None:
            return
        self._manual_prepare_context = None
        QMessageBox.critical(self, tr("Manual track load failed"), tr(str(message)))

    def finish_manual_prepare(self, path: Path, meta: dict[str, Any], bundle: ManualTrackBundle, *, quiet: bool, update_alignment: bool) -> None:
        effective_alignment = self.manual_alignment_with_metadata_overrides(bundle.alignment, meta)
        bundle.alignment = effective_alignment
        bundle.manual_points_by_frame = manual_points_by_frame(bundle.tracks, effective_alignment)
        self.pose_panel.detach()
        self.manual_track_path = Path(path)
        self.manual_metadata = dict(meta)
        self.store_manual_alignment_metadata(effective_alignment)
        self.manual_bundle = bundle
        self._manual_bundle_metadata_key = self.manual_metadata_key(self.manual_metadata)
        self.manual_match_df = pd.DataFrame()
        self.manual_summary_df = pd.DataFrame()
        self.manual_binding_model.clear()
        self.manual_binding_model.ignored_frames = {
            name: set(frames)
            for name, frames in getattr(
                self,
                "_persisted_manual_ignored_frames",
                {},
            ).items()
        }
        self.manual_binding_model.manual_only_frames = {
            name: set(frames)
            for name, frames in getattr(
                self,
                "_persisted_manual_only_frames",
                {},
            ).items()
        }
        if not self.session.working_df.empty:
            self.manual_binding_model.reconcile_working_state(
                self.session.working_df
            )
        self.manual_points_by_frame = bundle.manual_points_by_frame
        self.clear_manual_match_preview_index()
        self.manual_match_overrides = {}
        self.manual_match_enabled = False
        self._manual_match_source_revision = -1
        self.invalidate_manual_overlay_caches(refresh=False)
        if update_alignment:
            self.set_manual_alignment_controls(effective_alignment)
        self.update_manual_match_summary()
        self.sync_manual_match_button_state()
        self.update_manual_tables()
        self.persistent_trails_text_changed(None)
        self.refresh_display()
        self.update_window_title()
        msg = (
            f"Loaded manual tracks: {Path(path).name}; "
            f"raw points shown; shift={bundle.alignment.frame_shift}, dx={bundle.alignment.dx_px:.1f}, dy={bundle.alignment.dy_px:.1f}. Run Match to bind boxes."
        )
        self.statusBar().showMessage(tr(msg))
        QTimer.singleShot(250, lambda: self.schedule_recovery_snapshot("manual-loaded"))

    def start_manual_match_worker(self, meta: dict[str, Any], alignment: ManualAlignment, *, bundle: ManualTrackBundle | None = None) -> None:
        if self.manual_worker_running():
            QMessageBox.information(self, tr("Manual task running"), tr("Wait for the current manual track task to finish first."))
            return
        if self.manual_track_path is None:
            QMessageBox.information(self, tr("No manual track"), tr("Load a manual track file first."))
            return
        self.begin_loading("Matching manual track...")
        self._manual_local_match_generation += 1
        self._manual_local_match_pending_frames.clear()
        self._manual_local_match_pending_names.clear()
        worker = ManualMatchWorker(
            Path(self.manual_track_path),
            self.manual_match_detection_df(),
            dict(meta),
            self.manual_prepare_scale(meta),
            float(self.session.fps or 25.0),
            alignment,
            bundle=bundle,
        )
        thread = QThread(self)
        self.manual_worker = worker
        self.manual_worker_thread = thread
        self._manual_match_context = dict(meta)
        self._manual_match_context["_source_annotation_revision"] = int(self._annotation_revision)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(lambda bundle, matches, points: QTimer.singleShot(
            0, self, lambda: self.handle_manual_match_finished(bundle, matches, points)))
        worker.failed.connect(lambda message: QTimer.singleShot(
            0, self, lambda: self.handle_manual_match_failed(message)))
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.canceled.connect(thread.quit)
        worker.canceled.connect(worker.deleteLater)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(lambda: QTimer.singleShot(0, self, self.cleanup_manual_worker))
        thread.finished.connect(thread.deleteLater)
        thread.start()

        self.sync_manual_match_button_state()

    @Slot(object, object, object)
    def handle_manual_match_finished(self, bundle: ManualTrackBundle, match_df: pd.DataFrame, points: dict[int, list[dict[str, Any]]]) -> None:
        if self._manual_match_context is None:
            return
        meta = dict(self._manual_match_context)
        self._manual_match_context = None
        source_revision = int(meta.pop("_source_annotation_revision", -1))
        if source_revision != self._annotation_revision:
            self.manual_match_enabled = False
            self.statusBar().showMessage(
                tr("Match result discarded because annotations changed while matching. Run Preview matches again."),
                8000,
            )
            self.clear_manual_match_preview_index()
            self.sync_manual_match_button_state()
            return
        self.finish_manual_match(meta, bundle, match_df, points)

    @Slot(str)
    def handle_manual_match_failed(self, message: str) -> None:
        if self._manual_match_context is None:
            return
        self._manual_match_context = None
        self.manual_match_enabled = False
        self.sync_manual_match_button_state()
        QMessageBox.critical(self, tr("Manual match failed"), tr(str(message)))

    def finish_manual_match(self, meta: dict[str, Any], bundle: ManualTrackBundle, match_df: pd.DataFrame, points: dict[int, list[dict[str, Any]]]) -> None:
        show_diagnostics = bool(
            getattr(self, "manual_show_matches_check", None)
            and self.manual_show_matches_check.isChecked()
        )
        match_df = self.extend_manual_matches_over_auto_gaps(match_df)
        match_df = self.apply_manual_match_overrides(match_df)
        self.manual_metadata = dict(meta)
        self.manual_bundle = bundle
        self._manual_bundle_metadata_key = self.manual_metadata_key(meta)
        # Loading a saved CSV deliberately strips private Binding columns.
        # Reconcile its restored Final rows before installing fresh candidates,
        # otherwise the next Bind allocates a duplicate Final ID.
        self.manual_binding_model.reconcile_working_state(
            self.session.working_df
        )
        if (
            self.manual_binding_model.transactions
            and not self.manual_binding_model.candidates.empty
            and not match_df.empty
        ):
            incoming_names = {
                str(value)
                for value in match_df.get(
                    "manual_track_name",
                    pd.Series(dtype=str),
                ).dropna().tolist()
                if str(value).strip()
            }
            incoming_frames = {
                int(value)
                for value in pd.to_numeric(
                    match_df.get("manual_frame_aligned"),
                    errors="coerce",
                ).dropna().round().astype(int).tolist()
            }
            self.manual_match_df = self.manual_binding_model.replace_unbound_candidates(
                match_df,
                self.session.working_df,
                manual_track_names=incoming_names,
                frames=incoming_frames,
            )
        else:
            self.manual_match_df = self.manual_binding_model.set_candidates(
                match_df,
                self.session.working_df,
            )
        self.manual_summary_df = pd.DataFrame()
        self.manual_points_by_frame = points
        self.manual_match_enabled = True
        self.rebuild_manual_match_preview_index(active=show_diagnostics)
        if show_diagnostics:
            self.rebuild_consumed_source_preview_index()
        self._manual_match_source_revision = int(self._annotation_revision)
        self.invalidate_manual_overlay_caches(refresh=False)
        self.sync_manual_match_button_state()
        self.update_manual_match_summary()
        self.update_manual_tables()
        self.update_slider_marks()
        self.slider.update()
        self.refresh_display()

    def reprepare_manual_tracks_from_controls(self, *, update_alignment: bool) -> bool:
        if self.manual_track_path is None or self.session.working_df.empty:
            return False
        meta = dict(self.session.metadata)
        meta.update(self.manual_metadata)
        meta = self.manual_metadata_from_controls(meta)
        scale = safe_float(meta.get("scale_px_per_cm"), self.session.scale_px_per_cm)
        if not math.isfinite(scale) or scale <= 0:
            scale = self.session.scale_px_per_cm or 0.0
        try:
            bundle = prepare_manual_tracks(
                Path(self.manual_track_path),
                self.session.working_df,
                meta,
                scale_px_per_cm=float(scale or 0.0),
                detection_fps=float(self.session.fps or 25.0),
            )
        except Exception as exc:
            QMessageBox.critical(self, tr("Manual track reload failed"), tr(str(exc)))
            return False
        self.manual_metadata = meta
        self.manual_bundle = bundle
        self.manual_points_by_frame = bundle.manual_points_by_frame
        self.invalidate_manual_overlay_caches(refresh=False)
        if update_alignment:
            self.set_manual_alignment_controls(bundle.alignment)
        return True

    def manual_prepare_metadata_from_controls(self) -> dict[str, Any] | None:
        if self.manual_track_path is None:
            QMessageBox.information(self, tr("No manual track"), tr("Load a manual track file first."))
            return None
        meta = dict(self.session.metadata)
        meta.update(self.manual_metadata)
        meta = self.manual_metadata_from_controls(meta)
        try:
            frame = resolve_video_alignment_frame(meta)
            if frame is not None and getattr(self.session, 'video_frame_count_verified', False) and frame > self.session.total_frames:
                raise ValueError('The marker frame is outside the video.')
        except ValueError as exc:
            QMessageBox.warning(self, tr('Video alignment reference'), tr(str(exc)))
            return None
        return meta

    def reprepare_manual_tracks_from_controls_confirmed(self) -> None:
        meta = self.manual_prepare_metadata_from_controls()
        if meta is None:
            return
        answer = QMessageBox.question(
            self,
            tr("Auto-align manual tracks"),
            tr("Auto-alignment will reload the manual track timing metadata and replace the currently frame/x/y offset.\n\nContinue?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        for key in ("frame_offset", "x_offset", "y_offset"):
            meta.pop(key, None)
        self.push_manual_undo()
        self.manual_metadata = dict(meta)
        self.start_manual_prepare_worker(Path(self.manual_track_path), meta, update_alignment=True, quiet=False)

    def load_manual_track(self, path: Path, *, metadata_override: dict[str, Any] | None = None, quiet: bool = False) -> None:
        try:
            meta = dict(self.session.metadata)
            if 'trk_video_reference' in self.session.working_info_points:
                meta['trk_video_reference'] = self.session.working_info_points['trk_video_reference']
            if metadata_override:
                meta.update({str(k): v for k, v in metadata_override.items()})
            if safe_int(self.session.width, None):
                meta.setdefault("target_width", int(self.session.width))
                meta.setdefault("resolution_width", int(self.session.width))
                meta.setdefault("video_width", int(self.session.width))
            if safe_int(self.session.height, None):
                meta.setdefault("target_height", int(self.session.height))
                meta.setdefault("resolution_height", int(self.session.height))
                meta.setdefault("video_height", int(self.session.height))
            self.manual_metadata = dict(meta)
            self.set_manual_metadata_controls(self.manual_metadata)
            # Preserve any Boutlist alignment fields in ``meta``. The current
            # offset widgets may still contain values from the previous load;
            # finish_manual_prepare() updates them from the effective result.
            meta = self.manual_metadata_from_controls(meta, include_alignment=False)
            self.manual_metadata = dict(meta)
            self.apply_manual_spatial_metadata(meta)
            self.start_manual_prepare_worker(Path(path), meta, update_alignment=True, quiet=quiet)
        except Exception as exc:
            QMessageBox.critical(self, tr("Manual track load failed"), tr(str(exc)))

    def update_manual_match_summary(self) -> None:
        if not hasattr(self, "match_summary_label"):
            return
        if self.manual_bundle is None:
            self.match_summary_label.setText(tr("No manual track loaded"))
            self.update_match_binding_action_state()
            return
        n_tracks = len(self.manual_bundle.tracks)
        n_rows = int(len(self.manual_bundle.raw_df))
        n_matched = int(self.manual_match_df.get("match_status", pd.Series(dtype=str)).astype(str).str.lower().str.startswith("matched").sum()) if not self.manual_match_df.empty else 0
        n_total = int(len(self.manual_match_df))
        align = self.current_manual_alignment()
        self.match_summary_label.setText(
            tr('{v0} | tracks={v1}, raw points={v2}, matched={v3}/{v4}, shift={v5}, dx={v6:.2f}, dy={v7:.2f}', v0=(self.manual_track_path.name if self.manual_track_path else 'manual tracks'), v1=(n_tracks), v2=(n_rows), v3=(n_matched), v4=(n_total), v5=(align.frame_shift), v6=(align.dx_px), v7=(align.dy_px))
        )
        self.update_match_binding_action_state()

    def build_manual_match_preview_index(
        self,
        match_df: pd.DataFrame | None = None,
    ) -> tuple[set[str], dict[str, str], dict[int, tuple[str, ...]]]:
        match_df = self.manual_match_df if match_df is None else match_df
        if match_df is None or match_df.empty or self.session.working_df.empty:
            return set(), {}, {}
        uid_set: set[str] = set()
        names_by_uid: dict[str, str] = {}
        uids_by_frame: dict[int, set[str]] = {}
        snapshot = self.manual_binding_model.view_snapshot
        working_uid_values: pd.Series | None = None
        for (name, aligned_frame), state in snapshot.frames.items():
            if (
                str(state.review_state).strip()
                not in {"Candidate", "Stale", "Conflict"}
                or str(state.mode).strip() != "candidate"
            ):
                continue
            uid = str(state.source_uid or "").strip()
            source_index = self.session.uid_index.get(uid)
            if source_index is None and uid:
                if working_uid_values is None:
                    working_uid_values = self.session.working_df.get(
                        "_review_uid",
                        pd.Series("", index=self.session.working_df.index),
                    ).fillna("").astype(str)
                matches = working_uid_values[working_uid_values.eq(uid)].index
                source_index = matches[0] if len(matches) else None
            if not uid or source_index is None:
                continue
            source = self.session.working_df.loc[source_index]
            frame = safe_int(source.get("frame"), None)
            if frame is None:
                continue
            uid_set.add(uid)
            uids_by_frame.setdefault(int(frame), set()).add(uid)
            if name and (uid not in names_by_uid or name < names_by_uid[uid]):
                names_by_uid[uid] = str(name)
        return (
            uid_set,
            names_by_uid,
            {
                int(frame): tuple(sorted(values))
                for frame, values in uids_by_frame.items()
            },
        )

    def rebuild_manual_match_preview_index(self, *, active: bool | None = None) -> None:
        if active is not None:
            self.manual_match_preview_active = bool(active)
        if not self.manual_match_preview_active:
            self.clear_manual_match_preview_index()
            return
        uids, names_by_uid, uids_by_frame = self.build_manual_match_preview_index(
            self.manual_match_df
        )
        self._manual_match_name_by_uid_cache = names_by_uid
        self.manual_match_preview_uids = uids
        self._manual_match_preview_uids_by_frame = uids_by_frame
        self.manual_candidate_preview_rows_by_frame = (
            self.build_manual_candidate_preview_rows()
        )
        self._manual_match_preview_revision += 1

    def clear_manual_match_preview_index(self) -> None:
        self.manual_match_preview_uids = set()
        self._manual_match_name_by_uid_cache = {}
        self._manual_match_preview_uids_by_frame = {}
        self.manual_candidate_preview_rows_by_frame = {}
        self._manual_match_preview_revision += 1
        self.manual_match_preview_active = False

    def build_manual_candidate_preview_rows(
        self,
    ) -> dict[int, list[dict[str, Any]]]:
        """Create diagnostic candidate geometry at aligned video frames.

        A candidate can refer to a detection at another frame (notably in
        resolution gaps), or its original UID may already have been consumed
        by a neighbouring confirmed range. The Binding snapshot still owns
        that candidate state, so render a non-persistent copy at the aligned
        frame instead of silently dropping its diagonal marker.
        """
        snapshot = self.manual_binding_model.view_snapshot
        if self.session.working_df.empty or not snapshot.frames:
            return {}
        candidate_keys = {
            (int(frame), int(auto_id))
            for (_name, frame), state in snapshot.frames.items()
            for auto_id in [safe_int(state.candidate_auto_id, None)]
            if state.mode == "candidate" and auto_id is not None
        }
        if not candidate_keys:
            return {}
        preview: dict[int, list[dict[str, Any]]] = {}
        working_uid_values: pd.Series | None = None
        working = self.session.working_df
        working_frames = pd.to_numeric(
            working.get("frame"),
            errors="coerce",
        ).round().astype("Int64")
        working_tracks = pd.to_numeric(
            working.get("track_id"),
            errors="coerce",
        ).round().astype("Int64")
        working_derived = working.get(
            "_bind_derived",
            pd.Series(False, index=working.index),
        ).fillna(False).astype(bool)
        candidate_frame_values = {key[0] for key in candidate_keys}
        candidate_track_values = {key[1] for key in candidate_keys}
        candidate_mask = (
            working_frames.isin(candidate_frame_values)
            & working_tracks.isin(candidate_track_values)
            & bool_keep_mask(working)
        ).fillna(False)
        current_rows: dict[tuple[int, int], Any] = {}
        for index in working.index[candidate_mask]:
            key = (
                int(working_frames.loc[index]),
                int(working_tracks.loc[index]),
            )
            if key not in candidate_keys:
                continue
            previous = current_rows.get(key)
            if previous is None or (
                bool(working_derived.loc[previous])
                and not bool(working_derived.loc[index])
            ):
                current_rows[key] = index

        preview_uids = set(self.manual_match_preview_uids)
        names_by_uid = dict(self._manual_match_name_by_uid_cache)
        uids_by_frame = {
            int(frame): set(values)
            for frame, values in self._manual_match_preview_uids_by_frame.items()
        }

        def register_preview_uid(raw_uid: str, frame: int, name: str) -> None:
            uid = str(raw_uid or "").strip()
            if not uid:
                return
            preview_uids.add(uid)
            names_by_uid[uid] = str(name)
            uids_by_frame.setdefault(int(frame), set()).add(uid)

        for (name, frame), state in snapshot.frames.items():
            auto_id = safe_int(state.candidate_auto_id, None)
            if state.mode != "candidate" or auto_id is None:
                continue
            current_index = current_rows.get((int(frame), int(auto_id)))
            if current_index is not None:
                current_uid = str(
                    working.loc[current_index].get("_review_uid", "") or ""
                ).strip()
                if current_uid:
                    register_preview_uid(current_uid, int(frame), str(name))
                    continue
            source_uid = str(state.source_uid or "").strip()
            source_index = self.session.uid_index.get(source_uid)
            if source_index is None and source_uid:
                if working_uid_values is None:
                    working_uid_values = self.session.working_df.get(
                        "_review_uid",
                        pd.Series("", index=self.session.working_df.index),
                    ).fillna("").astype(str)
                matches = working_uid_values[
                    working_uid_values.eq(source_uid)
                ].index
                source_index = matches[0] if len(matches) else None
            source = (
                self.session.working_df.loc[source_index]
                if source_index is not None
                else None
            )
            source_frame = (
                safe_int(source.get("frame"), None)
                if source is not None
                else safe_int(state.candidate_frame, None)
            )
            if (
                source_frame == int(frame)
                and source_uid
                and source_index is not None
            ):
                # The retained/current-frame row is marked through
                # _manual_match_preview_uids_by_frame; do not draw it twice.
                register_preview_uid(source_uid, int(frame), str(name))
                continue
            item = source.to_dict() if source is not None else {}
            x = safe_float(state.candidate_x, math.nan)
            y = safe_float(state.candidate_y, math.nan)
            if math.isfinite(x):
                item["x"] = float(x)
            if math.isfinite(y):
                item["y"] = float(y)
            width = safe_float(state.candidate_w, math.nan)
            height = safe_float(state.candidate_h, math.nan)
            if math.isfinite(width) and width > 0:
                item["w"] = float(width)
            if math.isfinite(height) and height > 0:
                item["h"] = float(height)
            confidence = safe_float(state.candidate_confidence, math.nan)
            if math.isfinite(confidence):
                item["confidence"] = float(confidence)
            if not (
                math.isfinite(safe_float(item.get("x"), math.nan))
                and math.isfinite(safe_float(item.get("y"), math.nan))
            ):
                continue
            item["frame"] = int(frame)
            item["track_id"] = int(auto_id)
            item["class"] = str(state.matched_class or item.get("class", ""))
            item["_review_uid"] = (
                f"candidate-preview:{name}:{int(frame)}:"
                f"{source_uid or int(auto_id)}"
            )
            # Candidate preview rows are diagnostic geometry, never persisted
            # Final rows. A copied source may itself be a reused Final row, so
            # explicitly clear every Final/derived style bit before packing.
            item["_bind_derived"] = False
            item["_bind_manual_only"] = False
            item["_bind_transaction_id"] = ""
            item["_bind_manual_track"] = ""
            item["_bind_source_uid"] = ""
            item["_bind_source_track_id"] = np.nan
            item["_bind_modified"] = False
            item["manual_binding_state"] = ""
            item["manual_binding_finalized"] = 0
            item["manual_binding_manual_only"] = 0
            item["merge_final_preview"] = False
            item["merge_original_preview"] = False
            item["manual_match_status"] = "matched_preview"
            item["_binding_candidate_preview"] = True
            item["manual_identity"] = str(name)
            item["_candidate_preview_only"] = True
            register_preview_uid(
                str(item["_review_uid"]),
                int(frame),
                str(name),
            )
            preview.setdefault(int(frame), []).append(item)
        self.manual_match_preview_uids = preview_uids
        self._manual_match_name_by_uid_cache = names_by_uid
        self._manual_match_preview_uids_by_frame = {
            int(frame): tuple(sorted(values))
            for frame, values in uids_by_frame.items()
        }
        return preview

    def manual_match_uid_set(self, match_df: pd.DataFrame | None = None) -> set[str]:
        return self.build_manual_match_preview_index(match_df)[0]

    def manual_match_name_by_uid(self, match_df: pd.DataFrame | None = None) -> dict[str, str]:
        return self.build_manual_match_preview_index(match_df)[1]

    def toggle_manual_match_run(self, checked: bool) -> None:
        """Toggle Match display without discarding reviewed binding decisions."""
        if bool(checked):
            self.manual_match_enabled = True
            self.run_manual_match_preview()
            return
        self.manual_match_enabled = False
        self.clear_manual_match_preview_index()
        self.consumed_source_preview_rows_by_frame = {}
        self.invalidate_manual_overlay_caches(refresh=False)
        self.sync_manual_match_button_state()
        self.update_manual_match_summary()
        self.update_manual_tables()
        self.update_slider_marks()
        self.slider.update()
        self.refresh_display()
        self.schedule_recovery_snapshot("manual-match-disabled")

    def run_manual_match_preview(self, *, record_undo: bool = True) -> None:
        if self.annotation_commit_busy():
            return
        if self.manual_bundle is None:
            self.manual_match_enabled = False
            self.sync_manual_match_button_state()
            QMessageBox.information(self, tr("No manual track"), tr("Load a manual track file first."))
            return
        if self.manual_track_path is None or self.session.working_df.empty:
            self.manual_match_enabled = False
            self.sync_manual_match_button_state()
            return
        meta = self.manual_prepare_metadata_from_controls()
        if meta is None:
            self.manual_match_enabled = False
            self.sync_manual_match_button_state()
            return
        self.manual_metadata = dict(meta)
        alignment = self.current_manual_alignment()
        self.store_manual_alignment_metadata(alignment)
        meta.update(
            {
                "frame_offset": int(alignment.frame_shift),
                "x_offset": int(round(alignment.dx_px)),
                "y_offset": int(round(alignment.dy_px)),
            }
        )
        if record_undo:
            self.push_manual_undo()
        bundle = self.manual_bundle if self._manual_bundle_metadata_key == self.manual_metadata_key(meta) else None
        self.start_manual_match_worker(meta, alignment, bundle=bundle)

    def toggle_manual_match_preview(self) -> None:
        self.toggle_manual_match_diagnostics()

    def clear_manual_match_preview(self, *, preserve_binding: bool = True) -> None:
        self.push_manual_undo()
        self.manual_match_enabled = False
        self.clear_manual_match_preview_index()
        self.manual_match_preview_active = False
        if not preserve_binding:
            self.manual_match_df = pd.DataFrame()
            self.manual_match_overrides = {}
        self.sync_manual_match_button_state()
        self.update_manual_match_summary()
        self.update_manual_tables()
        self.update_slider_marks()
        self.slider.update()
        self.refresh_display()

    def rebuild_consumed_source_preview_index(self) -> None:
        """Expose consumed source snapshots only in the optional diagnostic layer."""
        self.consumed_source_preview_rows_by_frame = {}
        consumed = self.manual_binding_model.consumed_sources
        if consumed.empty:
            return
        for _, source in consumed.iterrows():
            row = source.drop(
                labels=[
                    "_consumed_transaction_id",
                    "_consumed_manual_track",
                    "_consumed_frame",
                ],
                errors="ignore",
            ).to_dict()
            frame = safe_int(row.get("frame"), None)
            if frame is None:
                continue
            source_uid = str(row.get("_review_uid", "")).strip()
            row["_review_uid"] = (
                f"consumed:{source_uid or len(self.consumed_source_preview_rows_by_frame)}"
            )
            # A consumed source is diagnostic pre-Bind geometry.  It may have
            # originated from a reused Final row, but must never inherit that
            # row's authoritative Final styling in the preview layer.
            row["_bind_derived"] = False
            row["merge_final_preview"] = False
            row["merge_original_preview"] = True
            row["is_first_frame"] = False
            row["is_last_frame"] = False
            self.consumed_source_preview_rows_by_frame.setdefault(
                int(frame),
                [],
            ).append(row)

    def apply_manual_match_overrides(self, match_df: pd.DataFrame) -> pd.DataFrame:
        if match_df.empty or not self.manual_match_overrides:
            return match_df
        out = match_df.copy()
        for (track_name, frame), override in self.manual_match_overrides.items():
            mask = out["manual_track_name"].astype(str).eq(str(track_name)) & pd.to_numeric(out["manual_frame_aligned"], errors="coerce").round().astype("Int64").eq(int(frame)).fillna(False)
            if not mask.any():
                continue
            if "position_source_policy" in override:
                out.loc[mask, "position_source_policy"] = str(override.get("position_source_policy", "auto")).strip().lower()
            if "transition_frames" in override:
                out.loc[mask, "transition_frames"] = max(0, safe_int(override.get("transition_frames"), 3) or 0)
        return out

    def selected_manual_key(self) -> tuple[str, int] | None:
        if self.active_manual_track_name and self.active_manual_frame is not None:
            return str(self.active_manual_track_name), int(self.active_manual_frame)
        return None

    def current_manual_binding_track_name(self) -> str | None:
        if hasattr(self, "match_finalize_track_combo"):
            name = self.match_finalize_track_combo.currentText().strip()
            return name or None
        if self.active_manual_track_name:
            return str(self.active_manual_track_name)
        names = self.selected_manual_names()
        return str(names[0]) if names else None

    def current_auto_binding_track_id(self) -> int | None:
        if hasattr(self, "match_bind_ids_edit"):
            ids = sorted(self.parse_id_text(self.match_bind_ids_edit.text()) & self.all_track_ids())
            if len(ids) == 1:
                return int(ids[0])
        return None

    def manual_binding_keys_from_range(self, track_name: str | None = None) -> list[tuple[str, int]]:
        track_name = str(track_name or self.current_manual_binding_track_name() or "").strip()
        if not track_name:
            return []
        frame = int(self.active_manual_frame or self.current_frame)
        text = self.match_bind_range_edit.text().strip() if hasattr(self, "match_bind_range_edit") else ""
        if not text:
            return [(track_name, int(frame))]
        try:
            ranges = parse_frame_ranges(
                text,
                min_frame=int(self.session.min_frame or 1),
                max_frame=int(self.session.max_frame or max(1, frame)),
                default_start=int(frame),
                default_end=int(frame),
            )
        except ValueError as exc:
            QMessageBox.warning(self, tr("Invalid Match Range"), tr('{v0}\n\nUsing current manual frame only.', v0=(exc)))
            return [(track_name, int(frame))]
        frames: list[int] = []
        for start, end in ranges:
            frames.extend(range(int(start), int(end) + 1))
        return [(track_name, int(f)) for f in frames] or [(track_name, int(frame))]

    def binding_segment_for_table_row(self, row: int) -> dict[str, Any] | None:
        if not hasattr(self, "manual_binding_table") or row < 0 or row >= self.manual_binding_table.rowCount():
            return None
        item = self.manual_binding_table.item(int(row), 0)
        payload = item.data(TABLE_ROW_PAYLOAD_ROLE) if item is not None else None
        if isinstance(payload, dict):
            return payload
        rows = list(getattr(self, "_manual_binding_rows", []))
        return rows[int(row)] if 0 <= int(row) < len(rows) else None

    def selected_binding_segments(self) -> list[dict[str, Any]]:
        if not hasattr(self, "manual_binding_table"):
            return []
        indices = sorted({index.row() for index in self.manual_binding_table.selectionModel().selectedRows()})
        return [
            segment
            for index in indices
            if (segment := self.binding_segment_for_table_row(index)) is not None
        ]

    def preview_manual_alignment_from_controls(self) -> None:
        if self.manual_bundle is None:
            QMessageBox.information(self, tr("No manual track"), tr("Load a manual track file first."))
            return
        meta = self.manual_prepare_metadata_from_controls()
        if meta is None:
            return
        key = self._manual_bundle_metadata_key
        if key is None or key[0] != self.manual_timing_key(meta):
            self.push_manual_undo()
            self.start_manual_prepare_worker(Path(self.manual_track_path), meta, update_alignment=True, quiet=True)
            return
        self.manual_metadata = meta
        self.begin_loading("Updating manual preview...")
        QApplication.processEvents()
        snapshot = self.manual_state_snapshot()
        self.manual_undo_stack.append(snapshot)
        self.manual_redo_stack.clear()
        try:
            self.refresh_history_table()
            alignment = self.current_manual_alignment()
            self.store_manual_alignment_metadata(alignment)
            self._manual_rows_cache_key = None
            self._manual_rows_cache = pd.DataFrame()
            self.manual_points_by_frame = manual_points_by_frame(self.manual_bundle.tracks, alignment)
            self.invalidate_manual_overlay_caches(refresh=False)
            self.clear_manual_match_preview_index()
            self.manual_match_df = pd.DataFrame()
            self.manual_match_enabled = False
            self.manual_match_preview_active = False
            self._manual_match_source_revision = -1
            self.match_confirm_btn.setChecked(False)
            self.match_confirm_btn.setEnabled(False)
            self.update_manual_match_summary()
            self.update_manual_tables()
            self.refresh_display()
            self.add_history_event(
                "manual_preview",
                f"Preview manual offset: frame_shift={alignment.frame_shift}, dx={alignment.dx_px:.1f}, dy={alignment.dy_px:.1f}",
                frames="manual",
            )
            self.statusBar().showMessage(
                tr('Manual preview offset applied: shift={v0}, dx={v1:.1f}, dy={v2:.1f}.', v0=(alignment.frame_shift), v1=(alignment.dx_px), v2=(alignment.dy_px))
            )
        finally:
            self.end_loading()

    def refresh_manual_binding_audit_dialog(self) -> None:
        refresh = getattr(self, "_binding_audit_refresh", None)
        dialog = getattr(self, "_binding_audit_dialog", None)
        if callable(refresh) and dialog is not None and dialog.isVisible():
            refresh()

    def manual_binding_required_review_frames(
        self,
        manual_track_name: str,
    ) -> set[int]:
        """Return Finalize-required frames; Before/After are deliberately optional."""
        name = str(manual_track_name).strip()
        if not name:
            return set()
        required: set[int] = set()
        for segment in self.binding_segments_from_match_df({name}):
            if str(segment.get("kind", "")).strip().lower() in {
                "before",
                "after",
            }:
                continue
            required.update(
                int(value)
                for value in segment.get("frames", ())
                if safe_int(value, None) is not None
            )
        return required

    def manual_binding_audit_issues(
        self,
        manual_track_name: str,
    ) -> list[Any]:
        name = str(manual_track_name).strip()
        return self.manual_binding_model.audit(
            self.session.working_df,
            name or None,
            required_frames=(
                self.manual_binding_required_review_frames(name)
                if name
                else None
            ),
        )

    @staticmethod
    def blocking_manual_binding_audit_issues(
        issues: Iterable[Any],
    ) -> list[Any]:
        return [
            issue
            for issue in issues
            if str(getattr(issue, "severity", "error")).strip().lower()
            == "error"
        ]

    def show_manual_binding_audit_issues(
        self,
        issues: list[Any],
        *,
        title: str = "Binding review needs attention",
    ) -> None:
        existing = getattr(self, "_binding_audit_dialog", None)
        if existing is not None:
            existing.close()
        dialog = QDialog(None)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.setWindowFlag(Qt.WindowType.Window, True)
        dialog.setWindowTitle(tr(title))
        dialog.resize(900, 420)
        layout = QVBoxLayout(dialog)
        track_row = QHBoxLayout()
        track_row.addWidget(QLabel(tr("Manual track:")))
        track_combo = QComboBox(dialog)
        track_combo.addItems(self.manual_track_names())
        current_track = self.current_finalize_track_name()
        if current_track:
            track_combo.setCurrentText(current_track)
        track_row.addWidget(track_combo, 1)
        refresh_btn = QPushButton(tr("Refresh"), dialog)
        track_row.addWidget(refresh_btn)
        layout.addLayout(track_row)
        summary = QLabel(dialog)
        layout.addWidget(summary)
        table = QTableWidget(0, 5, dialog)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        columns = ["severity", "code", "manual track", "frames", "message"]
        table.setHorizontalHeaderLabels(columns)
        configure_table_headers(table)
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dialog)
        jump_btn = buttons.addButton(tr("Jump"), QDialogButtonBox.ButtonRole.ActionRole)
        bind_btn = buttons.addButton(tr("Bind"), QDialogButtonBox.ButtonRole.ActionRole)
        reject_btn = buttons.addButton(tr("Reject"), QDialogButtonBox.ButtonRole.ActionRole)
        ignore_btn = buttons.addButton(tr("Ignore"), QDialogButtonBox.ButtonRole.ActionRole)
        buttons.setProperty("reviewerChoices", True)

        def sorted_issues(values: list[Any]) -> list[Any]:
            return sorted(
                values,
                key=lambda issue: (
                    min(
                        (
                            int(start)
                            for start, _end in (
                                getattr(issue, "frame_ranges", []) or []
                            )
                        ),
                        default=int(self.session.max_frame or 0) + 1,
                    ),
                    max(
                        (
                            int(end)
                            for _start, end in (
                                getattr(issue, "frame_ranges", []) or []
                            )
                        ),
                        default=int(self.session.max_frame or 0) + 1,
                    ),
                    str(getattr(issue, "manual_track_name", "")),
                    str(getattr(issue, "code", "")),
                ),
            )

        initial_issues = list(issues)
        initial_issues_pending = True

        def populate(*_args: Any, force_model: bool = False) -> None:
            nonlocal initial_issues_pending
            name = track_combo.currentText().strip()
            if initial_issues_pending and not force_model:
                current_issues = list(initial_issues)
            else:
                current_issues = self.manual_binding_audit_issues(name)
            initial_issues_pending = False
            current_issues = sorted_issues(current_issues)
            table.setRowCount(len(current_issues))
            for row_index, issue in enumerate(current_issues):
                values = [
                    str(getattr(issue, "severity", "error")),
                    str(getattr(issue, "code", "")),
                    str(getattr(issue, "manual_track_name", "")),
                    ranges_to_text(getattr(issue, "frame_ranges", [])),
                    str(getattr(issue, "message", "")),
                ]
                frame_ranges = list(getattr(issue, "frame_ranges", []) or [])
                target_frame = int(frame_ranges[0][0]) if frame_ranges else None
                for column_index, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setData(Qt.ItemDataRole.UserRole, target_frame)
                    item.setData(Qt.ItemDataRole.UserRole + 1, frame_ranges)
                    item.setData(Qt.ItemDataRole.UserRole + 2, issue)
                    apply_table_item_alignment(item, columns[column_index])
                    table.setItem(row_index, column_index, item)
            table.resizeColumnsToContents()
            summary.setText(
                tr('{v0} issue(s) for {v1}.', v0=(len(current_issues)), v1=(name or 'the selected track'))
            )
            update_action_state()

        def populate_current(*_args: Any) -> None:
            populate(force_model=True)

        def selected_issue_code() -> str:
            row = table.currentRow()
            item = table.item(row, 1) if row >= 0 else None
            return item.text().strip().lower() if item is not None else ""

        def update_action_state() -> None:
            code = selected_issue_code()
            has_issue = bool(code)
            jump_btn.setEnabled(has_issue)
            bind_btn.setEnabled(has_issue)
            reject_btn.setEnabled(code in {"candidate", "stale", "conflict"})
            ignore_btn.setEnabled(has_issue)

        def selected_issues() -> list[Any]:
            rows = sorted(
                {index.row() for index in table.selectionModel().selectedRows()}
            )
            result: list[Any] = []
            for row in rows:
                item = table.item(row, 0)
                issue = (
                    item.data(Qt.ItemDataRole.UserRole + 2)
                    if item is not None
                    else None
                )
                if issue is not None:
                    result.append(issue)
            return result

        def selected_issue() -> Any | None:
            issues = selected_issues()
            return issues[0] if issues else None

        def select_issue_in_main_window(*, navigate: bool) -> None:
            issue = selected_issue()
            if issue is None:
                return
            name = str(getattr(issue, "manual_track_name", "") or "").strip()
            ranges = list(getattr(issue, "frame_ranges", []) or [])
            auto_id = safe_int(getattr(issue, "auto_track_id", None), None)
            frames = {
                int(frame)
                for start, end in ranges
                for frame in range(int(start), int(end) + 1)
            }
            if name:
                active_changed = name != str(self.active_manual_track_name or "")
                self.active_manual_track_name = name
                self.sync_finalize_track_combo(name)
                if active_changed:
                    self.update_manual_binding_table()
            self.set_match_binding_fields_exact(
                {int(auto_id)} if auto_id is not None else set(),
                {name} if name else set(),
                frames,
            )
            matching_rows: list[int] = []
            for row_index in range(self.manual_binding_table.rowCount()):
                segment = self.binding_segment_for_table_row(row_index)
                if segment is None:
                    continue
                if name and str(segment.get("manual_track_name", "")).strip() != name:
                    continue
                segment_auto = safe_int(segment.get("matched_auto_id"), None)
                if auto_id is not None and segment_auto != auto_id:
                    continue
                segment_frames = {
                    int(value)
                    for value in segment.get("frames", [])
                    if safe_int(value, None) is not None
                }
                if not segment_frames:
                    segment_frames = {
                        int(frame)
                        for start, end in segment.get("frame_ranges", [])
                        for frame in range(int(start), int(end) + 1)
                    }
                if frames & segment_frames:
                    matching_rows.append(row_index)
            previous_guard = self._binding_table_selection_active
            self._binding_table_selection_active = True
            try:
                self.manual_binding_table.clearSelection()
                if matching_rows:
                    self.select_table_rows(self.manual_binding_table, matching_rows)
            finally:
                self._binding_table_selection_active = previous_guard
            if navigate:
                if hasattr(self, "manual_table_widget"):
                    self.tabs.setCurrentWidget(self.manual_table_widget)
                target = self.nearest_frame_value(frames, self.current_frame)
                if target is not None:
                    self.sync_video_to_frame(int(target), update_panels=True)

        def apply_issue_action(action: str) -> None:
            requests: list[dict[str, Any]] = []
            for issue in selected_issues():
                ranges = list(getattr(issue, "frame_ranges", []) or [])
                name = str(
                    getattr(issue, "manual_track_name", "") or ""
                ).strip()
                auto_id = safe_int(
                    getattr(issue, "auto_track_id", None),
                    None,
                )
                frames = {
                    int(frame)
                    for start, end in ranges
                    for frame in range(int(start), int(end) + 1)
                }
                if name and frames:
                    requests.append(
                        {
                            "manual_track_name": name,
                            "auto_track_id": auto_id,
                            "frames": tuple(sorted(frames)),
                        }
                    )
            if not requests:
                return
            self._binding_action_requests_override = requests
            if action == "bind":
                self.bind_selected_manual_to_active_auto()
            else:
                self.update_manual_binding_state(action)
            QTimer.singleShot(0, populate_current)

        def jump_to_selected_issue(*_args: Any) -> None:
            select_issue_in_main_window(navigate=True)

        jump_btn.clicked.connect(jump_to_selected_issue)
        table.cellDoubleClicked.connect(jump_to_selected_issue)
        bind_btn.clicked.connect(lambda: apply_issue_action("bind"))
        reject_btn.clicked.connect(lambda: apply_issue_action("reject"))
        ignore_btn.clicked.connect(lambda: apply_issue_action("ignore"))
        refresh_btn.clicked.connect(populate_current)
        track_combo.currentTextChanged.connect(populate_current)
        track_combo.currentTextChanged.connect(self.finalize_track_combo_changed)
        table.itemSelectionChanged.connect(update_action_state)
        table.itemSelectionChanged.connect(
            lambda: select_issue_in_main_window(navigate=False)
        )
        buttons.rejected.connect(dialog.close)
        layout.addWidget(buttons)
        def audit_dialog_destroyed(*_args: Any) -> None:
            if getattr(self, "_binding_audit_dialog", None) is dialog:
                self._binding_audit_dialog = None
                self._binding_audit_refresh = None

        dialog.destroyed.connect(audit_dialog_destroyed)
        self._binding_audit_dialog = dialog
        self._binding_audit_refresh = populate_current
        populate()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def confirm_manual_merge(self) -> None:
        started_loading = int(getattr(self, "_loading_depth", 0)) == 0
        if started_loading:
            self.begin_loading("Finalizing manual track...")
            QApplication.processEvents()
        try:
            self._confirm_manual_merge_impl()
        except Exception as exc:
            try:
                self.sync_manual_match_button_state()
            except Exception:
                pass
            self.statusBar().showMessage(tr('Finalize failed: {v0}', v0=(exc)))
            QMessageBox.critical(
                self,
                tr("Finalize failed"),
                (
                    tr('{v0}\n\nThe track was not finalized. No review state was locked.', v0=(exc))
                ),
            )
            traceback.print_exc()
        finally:
            if started_loading:
                self.end_loading()

    def _confirm_manual_merge_impl(self) -> None:
        # A checkable status button must always reflect the authoritative model,
        # not the transient state applied by the click itself.
        self.sync_manual_match_button_state()
        if self.manual_bundle is None:
            QMessageBox.information(self, tr("No manual track"), tr("Load a manual track file first."))
            return
        track_name = self.current_finalize_track_name()
        if not track_name:
            QMessageBox.information(
                self, tr("No manual track"), tr("Choose one manual track to finalize.")
            )
            return
        if self.manual_binding_model.is_track_finalized(track_name):
            if self.manual_binding_model.is_track_modified(track_name):
                issues = self.manual_binding_audit_issues(track_name)
                if self.blocking_manual_binding_audit_issues(issues):
                    self.show_manual_binding_audit_issues(issues)
                    return
                self.push_manual_undo(
                    include_session_replay_state=True,
                    binding_only=True,
                )
                self.manual_binding_model.finalize(
                    self.session.working_df,
                    track_name,
                    allow_warnings=True,
                    required_frames=self.manual_binding_required_review_frames(
                        track_name
                    ),
                )
                self.sync_persisted_manual_binding_state()
                self.add_history_event(
                    "manual_recheck",
                    f"Rechecked modified Final rows for {track_name}.",
                    ids=track_name,
                )
                self.sync_manual_match_button_state()
                self.update_manual_tables()
                self.update_slider_marks()
                self.refresh_display()
                self.schedule_recovery_snapshot("manual-recheck")
                self.refresh_manual_binding_audit_dialog()
                QMessageBox.information(
                    self,
                    tr("Track rechecked"),
                    tr('{v0} passed the binding audit and is finalized.', v0=(track_name)),
                )
                return
            QMessageBox.information(
                self,
                tr("Track already finalized"),
                tr('{v0} is already finalized and has no newer edits.', v0=(track_name)),
            )
            return
        issues = self.manual_binding_audit_issues(track_name)
        if self.blocking_manual_binding_audit_issues(issues):
            self.show_manual_binding_audit_issues(issues)
            return
        self.push_manual_undo(
            include_session_replay_state=True,
            binding_only=True,
        )
        self.manual_binding_model.finalize(
            self.session.working_df,
            track_name,
            allow_warnings=True,
            required_frames=self.manual_binding_required_review_frames(
                track_name
            ),
        )
        self.sync_persisted_manual_binding_state()
        self.active_manual_track_name = track_name
        track_transactions = [
            transaction
            for transaction in self.manual_binding_model.transactions.values()
            if transaction.effective
            and transaction.manual_track_name == track_name
        ]
        self.add_history_event(
            "manual_finalize",
            f"Finalized {track_name}: {len(track_transactions)} binding transaction(s).",
            ids=", ".join(
                value
                for value in (
                    track_name,
                    display_track_id(
                        self.manual_binding_model.final_id_by_manual.get(track_name)
                    )
                    if track_name in self.manual_binding_model.final_id_by_manual
                    else "",
                )
                if value
            ),
        )
        self.sync_manual_match_button_state()
        self.sync_finalize_track_combo(track_name)
        self.update_manual_tables()
        self.update_slider_marks()
        self.refresh_display()
        self.schedule_recovery_snapshot("manual-finalize")
        self.refresh_manual_binding_audit_dialog()
        QMessageBox.information(
            self,
            tr("Track finalized"),
            tr('{v0} passed the binding audit and is now finalized.', v0=(track_name)),
        )

    def reopen_manual_binding_review(self) -> None:
        track_name = self.current_finalize_track_name()
        if not track_name or not self.manual_binding_model.is_track_finalized(track_name):
            return
        answer = QMessageBox.question(
            self,
            tr("Reopen binding review?"),
            (
                tr('Reopen {v0} for Match, Bind, Reject, Unbind and Ignore?\n\nExisting Final IDs and binding transactions will be preserved.', v0=(track_name))
            ),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.push_manual_undo(
            include_session_replay_state=True,
            binding_only=True,
        )
        self.manual_binding_model.reopen(track_name)
        self.sync_persisted_manual_binding_state()
        self.add_history_event(
            "manual_reopen",
            f"Reopened {track_name}; existing Final IDs were preserved.",
            ids=track_name,
        )
        self.sync_manual_match_button_state()
        self.update_manual_tables()
        self.update_slider_marks()
        self.refresh_display()
        self.schedule_recovery_snapshot("manual-reopen")
        self.refresh_manual_binding_audit_dialog()
