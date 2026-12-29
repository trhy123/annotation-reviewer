from __future__ import annotations
from app.i18n import bound_text, join_text, tr
from ui.help_text import help_message, set_help
from PySide6.QtCore import QSignalBlocker, QTimer
from PySide6.QtCore import Qt
from ui.widgets import QAction
from PySide6.QtGui import QColor
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QAbstractItemView
from PySide6.QtWidgets import QApplication, QInputDialog
from ui.widgets import QCheckBox
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QSizePolicy
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from ui.widgets import QProgressDialog
from ui.widgets import QPushButton
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QWidget
from bisect import bisect_left, bisect_right
from core.camera_geometry import (
    INTEGER_CAMERA, FLOAT_CAMERA,
    CAMERA_MODE_MIN_POINTS, CAMERA_REVIEW_POLICY, KEYFRAME_REVIEW_POLICIES,
    camera_anchor_references, camera_motion_from_anchors, normalize_camera_review,
    expanded_motion_bounds, interpolate_available_camera_points, interpolate_camera_points, inverse_camera_matrices,
    projection_domain_mask,
    transform_points_homography, transform_trail_polylines, translation_matrices,
)
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from media.video_frame_reader import OrdinalVideoCapture
from media.video_timeline import get_video_timeline
import copy
import cv2
import json
import math
import numpy as np
import pandas as pd
import re
from ui.tables import HorizontalScrollTable, TABLE_ANCHOR_ROW_ROLE, apply_table_item_alignment, configure_table_headers
from ui.widgets import CompactTextButton, CyclicTriStateCheckBox, QComboBox, ResolvedComboBox, SimpleFloatEdit, SimpleIntEdit


CAMERA_MODEL_TIPS = {
    'auto': 'Choose the simplest model supported by independent checks over the measurement area.',
    'translation': 'Shift the image horizontally and vertically. Requires one anchor.',
    'similarity': 'Shift, rotate and scale uniformly. Requires two distinct anchors.',
    'affine': 'Also allows shear and different horizontal and vertical scales. Requires three non-collinear anchors.',
    'perspective': 'Correct perspective on a plane. Requires four well-spaced anchors.',
}


def camera_model_resolution_text(motion, *, enabled=True, frame=None, reference_frame=None):
    """Distinguish an unavailable registration from a measured stationary frame."""
    if not enabled:
        return tr('Off')
    raw = motion.get('homography')
    try:
        matrix = np.asarray(raw, dtype=float).reshape(3, 3) if raw is not None else None
    except (TypeError, ValueError):
        matrix = None
    if (motion.get('camera_status') in {'review_unresolved', 'missing_connected_reference', 'source_fallback', 'unregistered'}
            or raw is not None and (matrix is None or not np.isfinite(matrix).all())):
        return tr('Unresolved')
    stationary = matrix is not None and np.allclose(matrix, np.eye(3), atol=1e-9, rtol=0.)
    if stationary and frame is not None and frame == reference_frame:
        return tr('Reference frame')
    model = motion.get('model')
    if model in CAMERA_MODE_MIN_POINTS:
        return tr(model.capitalize())
    if model == 'mixed':
        return tr('Mixed')
    if stationary:
        return tr('No motion')
    return tr('Unresolved')


class _CameraPanel(QWidget):
    def size_anchor_rows(self):
        table = self.table
        header = table.horizontalHeader()
        header.setFixedHeight(header.fontMetrics().height() + 6)
        row = table.fontMetrics().height() + (1 if self.styleSheet() else 2)
        table.verticalHeader().setMinimumSectionSize(row)
        table.verticalHeader().setDefaultSectionSize(row)
        needed = header.height() + 4 * row + 2 * table.frameWidth() + table.horizontalScrollBar().sizeHint().height()
        table.setMaximumHeight(max(118, needed))
        return needed

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().height() == event.oldSize().height():
            return
        # Reserve two anchor/delta pairs, even when the horizontal scrollbar appears.
        self.setStyleSheet("")
        self.layout().setVerticalSpacing(2)
        pixels = self.font().pixelSize()
        if pixels < 0:
            pixels = round(self.font().pointSizeF() * self.logicalDpiY() / 72)
        while True:
            needed = self.size_anchor_rows()
            controls = self.layout().minimumSize().height() - self.table.minimumSizeHint().height()
            if controls + needed <= self.height():
                break
            if pixels <= 11:
                self.layout().setVerticalSpacing(0)
                break
            pixels -= 1
            self.setStyleSheet(f"QWidget {{ font-size: {pixels}px; }}")


class _CameraReviewHeader(QWidget):
    def sizeHint(self):
        hint = super().sizeHint()
        tabs = self.parentWidget()
        if tabs is not None:
            hint.setWidth(max(hint.width(), tabs.width() - tabs.tabBar().sizeHint().width() - 8))
        return hint


class OperationsCameraMixin:
    def _build_camera_motion_panel(self) -> QWidget:
        panel = _CameraPanel()
        layout = QGridLayout(panel)
        layout.setContentsMargins(4, 1, 2, 0)
        layout.setHorizontalSpacing(4)
        layout.setVerticalSpacing(2)

        self.camera_motion_enable_check = QCheckBox(tr("Enable"))
        self.camera_motion_hud_check = QCheckBox(tr("HUD"))
        self.camera_motion_marker_check = CyclicTriStateCheckBox(tr("Anchor"))
        self.camera_motion_hud_check.setChecked(True)
        self.camera_motion_marker_check.setCheckState(Qt.CheckState.PartiallyChecked)
        self.camera_anchor_count_combo = QComboBox()
        self.camera_anchor_count_combo.addItems(["1", "2", "3", "4", "5", "6", "7", "8"])
        self.camera_anchor_count_combo.setCurrentText("1")
        self.camera_active_anchor_combo = QComboBox()
        self.camera_active_anchor_combo.addItem("")
        self.camera_active_anchor_combo.addItem("1")
        self.camera_anchor_lock_check = QCheckBox(tr("Lock"))
        self.camera_motion_threshold_spin = SimpleIntEdit()
        self.camera_motion_threshold_spin.setRange(0, 100000)
        self.camera_motion_threshold_spin.setValue(1)
        self.camera_motion_hud_scale_spin = SimpleFloatEdit()
        self.camera_motion_hud_scale_spin.setRange(0.001, 1000)
        self.camera_motion_hud_scale_spin.setDecimals(3)
        self.camera_motion_hud_scale_spin.setValue(1.0)
        self.camera_motion_add_frame_btn = QPushButton(tr("Add"))
        self.camera_motion_clear_frame_btn = QPushButton(tr("Delete"))
        self.camera_motion_clear_all_btn = QPushButton(tr("Clear"))
        self.camera_motion_auto_btn = QPushButton(tr("Estimate"))
        self.camera_motion_status_label = QLabel(tr("No camera motion keyframes"))
        self.camera_motion_status_label.setWordWrap(False)
        self.camera_motion_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.load_camera_settings_from_ini()

        self.camera_motion_add_frame_btn.clicked.connect(self.add_camera_motion_keyframe)
        self.camera_motion_clear_frame_btn.clicked.connect(self.delete_camera_table_selection)
        self.camera_motion_clear_all_btn.clicked.connect(self.clear_camera_motion_all)
        self.camera_motion_auto_btn.clicked.connect(self.auto_prefill_camera_motion_from_video)
        self.camera_anchor_count_combo.currentTextChanged.connect(self.set_camera_anchor_count_from_ui)
        self.camera_active_anchor_combo.currentTextChanged.connect(self.set_active_camera_anchor_from_ui)
        self.camera_anchor_lock_check.stateChanged.connect(self.camera_anchor_lock_changed)
        self.camera_motion_enable_check.stateChanged.connect(self.camera_motion_enable_changed)
        self.camera_motion_hud_check.stateChanged.connect(lambda _state: self.camera_settings_changed(recompute=False))
        self.camera_motion_hud_check.toggled.connect(self.hud_checks['camera'].setChecked)
        self.hud_checks['camera'].toggled.connect(self.camera_motion_hud_check.setChecked)
        self.camera_motion_marker_check.stateChanged.connect(self.camera_anchor_display_changed)
        self.camera_motion_threshold_spin.valueChanged.connect(lambda _value: self.camera_settings_changed(recompute=True))
        self.camera_motion_hud_scale_spin.valueChanged.connect(lambda _value: self.camera_settings_changed(recompute=False))
        self.camera_motion_threshold_spin.textEdited.connect(lambda: self.mark_camera_motion_modified("Camera threshold changed", geometry=False))
        self.camera_motion_hud_scale_spin.textEdited.connect(lambda: self.mark_camera_motion_modified("Camera HUD scale changed", geometry=False))

        layout.addWidget(self.camera_motion_enable_check, 0, 0)
        layout.addWidget(self.camera_motion_marker_check, 0, 1)
        layout.addWidget(self.camera_motion_hud_check, 0, 2)
        layout.addWidget(QLabel(tr("HUD scale:")), 0, 3, alignment=Qt.AlignRight)
        layout.addWidget(self.camera_motion_hud_scale_spin, 0, 4)
        self.camera_motion_threshold_btn = QPushButton(tr("Threshold:"))
        self.camera_motion_threshold_btn.setFlat(True)
        self.camera_motion_threshold_btn.clicked.connect(self.prune_camera_motion_anchors)
        layout.addWidget(self.camera_motion_threshold_btn, 0, 5, alignment=Qt.AlignRight)
        layout.addWidget(self.camera_motion_threshold_spin, 0, 6)

        layout.addWidget(QLabel(tr("Set anchor:")), 1, 0, alignment=Qt.AlignRight)
        layout.addWidget(self.camera_active_anchor_combo, 1, 1, 1, 2)
        layout.addWidget(self.camera_anchor_lock_check, 1, 3)
        layout.addWidget(self.camera_motion_add_frame_btn, 1, 4)
        layout.addWidget(self.camera_motion_clear_frame_btn, 1, 5)
        layout.addWidget(self.camera_motion_clear_all_btn, 1, 6)

        layout.addWidget(QLabel(tr("Enabled slots:")), 2, 0, 1, 1)
        set_help(self.camera_anchor_count_combo, tr('Enabled anchor slots. Extra stored observations can be re-enabled.'))
        layout.addWidget(self.camera_anchor_count_combo, 2, 1)
        self.camera_motion_model_combo = ResolvedComboBox()
        for model in ("auto", *CAMERA_MODE_MIN_POINTS):
            self.camera_motion_model_combo.addItem(model.capitalize(), model)
            self.camera_motion_model_combo.setItemData(
                self.camera_motion_model_combo.count() - 1, CAMERA_MODEL_TIPS[model], Qt.ItemDataRole.ToolTipRole)
        self.camera_motion_model_combo.currentIndexChanged.connect(self.set_camera_motion_model_from_ui)
        layout.addWidget(self.camera_motion_model_combo, 2, 2, 1, 2)
        self.camera_track_anchor_btn = QPushButton(tr("Track"))
        set_help(self.camera_track_anchor_btn, help_message('operations.camera.camera_track_anchor_btn'))
        self.camera_track_anchor_btn.clicked.connect(self.start_camera_anchor_tracking)
        layout.addWidget(self.camera_track_anchor_btn, 2, 4)
        layout.addWidget(self.camera_motion_auto_btn, 2, 5)
        # Allow the short buttons to share space with the translated slot label.
        for button in (self.camera_motion_add_frame_btn, self.camera_track_anchor_btn, self.camera_motion_clear_all_btn):
            button.setMinimumWidth(48)

        self.camera_motion_table = panel.table = HorizontalScrollTable(0, 0)
        self.camera_motion_table.scroll_vertically_with_alt = True
        configure_table_headers(self.camera_motion_table, enable_sort=False)
        self.camera_motion_table.horizontalHeader().setSortIndicatorShown(False)
        self.camera_motion_table.horizontalHeader().setDefaultSectionSize(132)
        self.camera_motion_table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.camera_motion_table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        panel.size_anchor_rows()
        row_header = self.camera_motion_table.verticalHeader()
        row_header.setSectionsClickable(True)
        row_header.sectionClicked.connect(self.camera_motion_table_anchor_clicked)
        self.camera_motion_table.horizontalHeader().sectionResized.connect(self.sync_camera_column_widths)
        self.camera_motion_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        self.camera_motion_table.cellClicked.connect(self.camera_motion_table_clicked)
        self.camera_motion_table.itemChanged.connect(self.camera_motion_table_item_changed)
        self.camera_motion_table.horizontalHeader().sectionClicked.connect(self.camera_motion_table_header_clicked)
        self.camera_motion_table.horizontalHeader().sectionDoubleClicked.connect(self.edit_camera_keyframe_number)
        self.camera_motion_table.itemSelectionChanged.connect(self.clear_camera_anchor_row_selection)
        self.camera_clear_selected_deltas_action = QAction(self.camera_motion_table)
        self.camera_clear_selected_deltas_action.setShortcut(QKeySequence("Delete"))
        self.camera_clear_selected_deltas_action.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.camera_clear_selected_deltas_action.triggered.connect(
            self.delete_camera_table_selection
        )
        self.camera_motion_table.addAction(self.camera_clear_selected_deltas_action)
        layout.addWidget(self.camera_motion_table, 3, 0, 1, 7)
        self.camera_review_button = CompactTextButton(tr('Review Camera'))
        set_help(self.camera_review_button, tr('Camera review settings'))
        self.camera_review_button.clicked.connect(self.edit_camera_review)
        self.camera_motion_model_combo.setToolTip(tr('Highest allowed model complexity. Auto checks simpler models first.'))
        self.camera_motion_status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.camera_review_header = _CameraReviewHeader()
        review_layout = QHBoxLayout(self.camera_review_header)
        review_layout.setContentsMargins(4, 0, 2, 0)
        review_layout.setSpacing(5)
        review_layout.addWidget(self.camera_motion_status_label, 1)
        review_layout.addWidget(self.camera_review_button)
        layout.setColumnStretch(6, 1)
        for widget in [
            self.camera_motion_hud_check,
            self.camera_motion_marker_check,
            self.camera_anchor_count_combo,
            self.camera_motion_model_combo,
            self.camera_active_anchor_combo,
            self.camera_anchor_lock_check,
            self.camera_motion_threshold_spin,
            self.camera_motion_hud_scale_spin,
        ]:
            self.register_focus_undo_widget(widget, "camera")
        self.sync_camera_motion_controls()
        self.update_camera_motion_table()
        return panel

    def load_camera_settings_from_ini(self) -> None:
        if not hasattr(self, "camera_motion_enable_check"):
            return
        self._loading_camera_settings = True
        try:
            self.set_widget_value_quietly(self.camera_motion_enable_check, self.setting_bool("camera/enabled", False))
            self.set_camera_marker_state(self.settings.value("camera/show_anchor", 1))
            hud = self.setting_bool("display/hud_camera", self.setting_bool("camera/show_hud", True))
            self.set_widget_value_quietly(self.camera_motion_hud_check, hud)
            self.set_widget_value_quietly(self.hud_checks['camera'], hud)
            count = max(1, min(8, safe_int(self.settings.value("camera/anchor_count", "1"), 1) or 1))
            if self.camera_anchor_count_combo.findText(str(count)) < 0:
                self.camera_anchor_count_combo.addItem(str(count))
            self.set_widget_value_quietly(self.camera_anchor_count_combo, str(count))
            self.camera_anchor_count = int(count)
            self.active_camera_anchor_index = 0
            self.selected_camera_anchor_index = None
            self.set_widget_value_quietly(self.camera_active_anchor_combo, "")
            self.load_camera_numeric_defaults()
        finally:
            self._loading_camera_settings = False
        self._camera_enable_committed_state = bool(
            self.camera_motion_enable_check.isChecked()
        )

    def load_camera_numeric_defaults(self):
        self.set_widget_value_quietly(self.camera_motion_threshold_spin,
                                     safe_int(self.settings.value("camera/threshold_px", "1"), 1))
        self.set_widget_value_quietly(self.camera_motion_hud_scale_spin,
                                     safe_float(self.settings.value("camera/hud_scale", "1.0"), 1.0))

    def reset_project_camera_controls(self):
        self.load_camera_numeric_defaults()
        self.set_widget_value_quietly(self.camera_motion_enable_check, False)
        self._camera_enable_committed_state = False
        self.camera_motion_keyframes = {}
        self.camera_motion_by_frame = {}
        self.camera_anchor_names = []
        self.camera_motion_model = "auto"
        self._camera_geometry_version = FLOAT_CAMERA
        self._camera_review_settings = {}
        self._camera_geometry_reference_frame = None
        self._camera_picture_refs = {}
        self._camera_timeline_base = {}
        self._camera_timeline_last = {}
        self.camera_anchor_count = max(1, min(8, safe_int(self.settings.value("camera/anchor_count", 1), 1) or 1))
        self.active_camera_anchor_index = 0
        self.selected_camera_anchor_index = None
        self.set_widget_value_quietly(self.camera_anchor_count_combo, str(self.camera_anchor_count))
        self.set_widget_value_quietly(self.camera_active_anchor_combo, "")
        self.set_widget_value_quietly(self.camera_anchor_lock_check, False)
        self.canvas.set_camera_anchor_lock(False)
        self.invalidate_camera_motion_interpolator(invalidate_canvas=True)

    def set_camera_marker_state(self, value) -> None:
        value = str(value).strip().lower()
        state = Qt.CheckState.PartiallyChecked
        if value == "2":
            state = Qt.CheckState.Checked
        elif value in ("0", "false", "off", "no"):
            state = Qt.CheckState.Unchecked
        with QSignalBlocker(self.camera_motion_marker_check):
            self.camera_motion_marker_check.setCheckState(state)

    def camera_anchor_display_changed(self, _state: int) -> None:
        self.update_camera_keyframe_marks()
        self.refresh_display()

    def camera_keyframe_marks_visible(self) -> bool:
        marker = getattr(self, "camera_motion_marker_check", None)
        tabs = getattr(self, 'calibrate_tab_widget', None)
        return ((tabs is not None and self.command_mode_tabs.currentWidget() is tabs)
                or (marker is not None and marker.checkState() == Qt.CheckState.Checked))

    def camera_settings_changed(self, *, recompute: bool = False) -> None:
        if getattr(self, "_loading_camera_settings", False):
            return
        self.sync_camera_motion_controls()
        if recompute:
            self.invalidate_camera_motion_interpolator()
        self.refresh_display()

    def camera_motion_enable_changed(self, _state: int) -> None:
        if getattr(self, "_loading_camera_settings", False):
            return
        enabled = bool(self.camera_motion_enable_check.isChecked())
        previous = bool(
            getattr(self, "_camera_enable_committed_state", not enabled)
        )
        if enabled != previous and (self.session.annotation_path or not self.session.working_df.empty):
            snapshot = self.camera_state_snapshot(include_session_df=False)
            snapshot.setdefault("camera_controls", {})["enabled"] = previous
            self.camera_undo_stack.append(snapshot)
            self.camera_redo_stack.clear()
            self.add_history_event(
                "camera_control",
                f"Camera motion enabled: {int(previous)} -> {int(enabled)}",
                kind="camera",
            )
            self.mark_camera_motion_modified(
                "Camera compensation enabled state changed"
            )
        self._camera_enable_committed_state = enabled
        if enabled != previous and getattr(self, 'scale_edit_active', False):
            self.scale_evidence_changed(record=False)
        self.camera_settings_changed(recompute=False)
        controller = getattr(self,'filter_controller',None)
        if controller and controller.query is not None and controller.query.get('coordinates') == 'Camera':
            controller.invalidate()

    def apply_loaded_camera_enable_state(
        self,
        enabled: bool,
        *,
        record_change: bool,
        reason: str,
        previous_enabled: bool | None = None,
    ) -> None:
        """Apply bout-owned Camera enable state without leaking prior-bout settings."""
        target = bool(enabled)
        current = bool(self.camera_motion_enable_check.isChecked())
        previous = current if previous_enabled is None else bool(previous_enabled)
        record_change = record_change and bool(self.session.annotation_path or not self.session.working_df.empty)
        if target == current and not record_change:
            self._camera_enable_committed_state = target
            self.sync_camera_motion_controls()
            return
        if record_change:
            snapshot = self.camera_state_snapshot(include_session_df=False)
            snapshot.setdefault("camera_controls", {})["enabled"] = previous
            self.camera_undo_stack.append(snapshot)
            self.camera_redo_stack.clear()
        self.set_widget_value_quietly(self.camera_motion_enable_check, target)
        self._camera_enable_committed_state = target
        self.sync_camera_motion_controls()
        self.refresh_display()
        if record_change:
            self.add_history_event(
                "camera_control",
                f"Camera motion enabled: {int(previous)} -> {int(target)} ({reason})",
                kind="camera",
            )
            self.mark_camera_motion_modified(reason)

    def mark_camera_motion_modified(self, reason: str = "Camera anchors changed", *, geometry: bool = True) -> None:
        """Mark camera data dirty without rewriting the full annotation table."""
        book = get_video_timeline(self.session.video_path)
        if book is not None and not book.active and hasattr(self, '_camera_timeline_last'):
            for frame, points in self.camera_motion_keyframes.items():
                if points != self._camera_timeline_last.get(frame):
                    self._camera_picture_refs[frame] = book.reference(frame)
            self._camera_timeline_last = copy.deepcopy(self.camera_motion_keyframes)
        if not (self.session.video_path or self.session.annotation_path) and self.session.working_df.empty:
            return
        if geometry:
            self.session.invalidate_incremental_save()
        else:
            self.session.mark_metadata_dirty()
        self.update_window_title()
        message = tr('{v0}. Save annotations to persist it.', v0=tr(reason)) if self.session.dirty else tr(reason)
        self.statusBar().showMessage(message, 4000)
        QTimer.singleShot(400, self, lambda: self.schedule_recovery_snapshot("camera-changed"))

    def camera_anchor_colors(self) -> list[tuple[int, int, int]]:
        return [
            (0, 255, 255),
            (255, 220, 0),
            (255, 80, 220),
            (80, 180, 255),
            (140, 255, 80),
            (255, 140, 60),
            (180, 140, 255),
            (255, 255, 255),
        ]

    def camera_motion_threshold(self) -> int:
        if hasattr(self, "camera_motion_threshold_spin"):
            return max(0, int(self.camera_motion_threshold_spin.value()))
        return 1

    def camera_motion_hud_scale(self) -> float:
        if hasattr(self, "camera_motion_hud_scale_spin"):
            value = safe_float(self.camera_motion_hud_scale_spin.value(), 1.0)
            return float(value if math.isfinite(value) and value > 0 else 1.0)
        return 1.0

    def camera_motion_model_name(self) -> str:
        return getattr(self, "camera_motion_model", "auto")

    def update_camera_auto_model(self):
        combo = self.camera_motion_model_combo
        requested = combo.currentData()
        enabled = self.camera_motion_enable_check.isChecked()
        motion = self.camera_motion_for_frame(self.current_frame) if enabled else {}
        reference = self.camera_geometry_reference_frame()
        resolved = camera_model_resolution_text(motion, enabled=enabled, frame=self.current_frame,
                                               reference_frame=reference)
        # A manual Camera choice is a complexity cap under the existing
        # policies. Show an actual lower-order fit without changing the stored
        # choice, item data, or the historical solver used to replay a project.
        for index in range(combo.count()):
            mode = combo.itemData(index)
            detail = ''
            if mode == requested:
                if mode == 'auto':
                    detail = resolved
                elif resolved != tr(str(mode).capitalize()):
                    detail = (tr('Actual: {model}', model=resolved)
                              if motion.get('model') in CAMERA_MODE_MIN_POINTS
                              and resolved == tr(motion['model'].capitalize()) else resolved)
            combo.setResolution(str(mode).capitalize(), detail)
        combo.setItemData(combo.findData('auto'), tr(CAMERA_MODEL_TIPS['auto']), Qt.ItemDataRole.ToolTipRole)
        if hasattr(self, 'camera_motion_status_label'):
            self.camera_motion_status_label.setStyleSheet('color: #d83b3b;' if enabled and resolved == tr('Unresolved') else '')
        if self.camera_review_options() is not None and enabled:
            camera = self.trail_camera_motion()
            if camera is not None and camera.samples:
                review = camera.review_for_frame(self.current_frame)
                model = camera.reviewed_frame_matrix(self.current_frame)[1]
                lines = [tr('Used model') + ' ' + (tr(model.capitalize()) if model else tr('Unresolved')),
                         f"{tr('ROI model disagreement')}: {review.get('eligible_roi_disagreement_px', review.get('max_roi_disagreement_px', math.nan)):.2f} px"]
                slots = review.get('anchor_slots', [])
                for name, candidate in review['candidates'].items():
                    reasons = candidate.get('rejection_reasons') or [candidate['status']]
                    lines.append(f"{tr(name.capitalize())} · " + ', '.join(tr(reason) for reason in reasons)
                                 + f" · {candidate.get('inlier_count', 0)} " + tr('inlier anchors')
                                 + (' ✓' if name in review['eligible'] else ''))
                    residuals = candidate.get('residuals_px', [])
                    if residuals:
                        ranked = sorted(enumerate(residuals), key=lambda item: item[1], reverse=True)
                        labels = [f"{self.camera_anchor_name(slots[index] if index < len(slots) else index)}: {error:.2f} px"
                                  for index, error in ranked]
                        lines.append(tr('Anchor residuals') + ': ' + '; '.join(labels))
                        lines.append(f"{tr('Holdout residual / ROI change')}: {candidate.get('holdout_max_px', 0.):.2f} / "
                                     f"{candidate.get('holdout_roi_spread_px', 0.):.2f} px")
                diagnostics = '\n'.join(lines)
                set_help(self.camera_review_button, diagnostics)
        else:
            set_help(self.camera_review_button, tr('Camera review settings'))

        if hasattr(self, 'camera_motion_status_label'):
            text = self.camera_status_summary(resolved, reference)
            self.camera_motion_status_label.setText(text)
            tip = bound_text(self.camera_review_button, 'toolTip', self.camera_review_button.toolTip())
            slots = self.camera_point_slots(self.camera_motion_keyframes.get(int(self.current_frame)))
            observed = sum(point is not None for point in slots[:self.camera_anchor_count])
            frame = tr('Frame {frame} · observed slots {observed}/{enabled}', frame=self.current_frame,
                       observed=observed, enabled=self.camera_anchor_count)
            set_help(self.camera_motion_status_label, join_text('\n\n', [text, frame, tip]))

    def camera_status_summary(self, resolved, reference):
        count = len(self.camera_motion_keyframes)
        configured = tr(self.camera_motion_model_name().capitalize())
        if count:
            evidence = tr('Ref F{ref} · {count} keys', ref=reference if reference is not None else '—', count=count)
        elif self.camera_motion_by_frame:
            evidence = tr('{v0} frame motion vector(s) loaded/estimated; no anchor keyframes.', v0=len(self.camera_motion_by_frame))
        else:
            evidence = tr('No camera motion keyframes')
        return tr('Actual: {actual} · Configured: {saved}', actual=resolved, saved=join_text(' · ', [configured, evidence]))

    def set_camera_motion_model_from_ui(self, _index: int) -> None:
        model = self.camera_motion_model_combo.currentData()
        if model == self.camera_motion_model_name():
            return
        self.push_camera_undo()
        self.camera_motion_model = model
        self.add_history_event("camera_model", f"Camera compensation: {model}", kind="camera")
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera compensation changed")

    def camera_geometry_version(self):
        return getattr(self, '_camera_geometry_version', INTEGER_CAMERA)

    def geometry_timeline(self):
        index = getattr(self, 'video_pts_index', None)
        fps = safe_float(self.session.fps, 0.)
        width, height = self.session.annotation_view_size()
        key = (id(index), self.session.video_path, width, height, fps)
        if getattr(self, '_geometry_time_key', None) != key:
            from pathlib import Path
            from media.analysis_clock import decoded_clock, source_video_fingerprint
            video_path = self.session.video_path
            same_source = index and video_path and Path(index.video_path).resolve() == Path(video_path).resolve()
            times = [round(t * 1e6) for t in index.pts] if same_source and index.exact and index.seekable else []
            if any(b <= a for a, b in zip(times, times[1:])):
                times = []
            timeline = dict(pts_us=times, fps=fps if math.isfinite(fps) and fps > 0 else 0.,
                            timestamp_source='pts' if times else 'fps_derived' if fps > 0 else 'frame_index',
                            width=width, height=height)
            if times:
                timeline.update(decoded_clock(times, getattr(index, 'stream_clock', None) or {},
                                              fps, index.raw_pts[0]))
            if video_path and Path(video_path).is_file():
                timeline['fingerprint_algorithm'] = 'sha256-size-and-three-64KiB-samples'
                timeline['video_sample_sha256'] = source_video_fingerprint(video_path)
            self._geometry_time_key, self._geometry_time = key, timeline
        return self._geometry_time

    def geometry_observation(self, point, frame=None):
        frame = int(frame or self.current_frame)
        timeline = self.geometry_timeline()
        times, fps = timeline['pts_us'], timeline['fps']
        timestamp = (times[frame-1] if 1 <= frame <= len(times) else
                     round((frame-1)*1e6/fps) if not times and fps else None)
        return dict(frame=frame, source_px=list(map(float, point)), source_observation_frame=frame,
                    source_observation_pts=timestamp, **{k: v for k, v in timeline.items() if k != 'pts_us'})

    def camera_review_options(self):
        review = getattr(self, '_camera_review_settings', None)
        if review is None or self.camera_geometry_version() != FLOAT_CAMERA:
            return None
        if review and review['policy'] != CAMERA_REVIEW_POLICY:
            return review
        width, height = self.session.annotation_view_size()
        result = dict(review or dict(policy=CAMERA_REVIEW_POLICY,
                      roi_px=[[0., 0.], [width, 0.], [width, height], [0., height]],
                      observation_sigma_px=1., max_disagreement_px=2.))
        result.setdefault('timeline', self.geometry_timeline())
        result['empty_frames'] = [int(k) for k, slots in self.camera_motion_keyframes.items()
                                  if not any(p is not None for p in slots[:self.camera_anchor_count])]
        return result

    def edit_camera_review(self):
        current = self.camera_review_options() or {}
        rect, _ = self.scale_review_rectangle()
        if current:
            roi = np.asarray(current['roi_px'])
            rect = [*roi.min(axis=0), *roi.max(axis=0)]
        options = self.scale_review_options('Camera review settings',
            'Apply reviewed subpixel registration to this revision.',
            [('roi', 'Measurement rectangle left, top, right, bottom', ', '.join(map(str, rect))),
             ('sigma', 'Click uncertainty (px)', current.get('observation_sigma_px', 1.)),
             ('limit', 'ROI disagreement (px)', current.get('max_disagreement_px', 2.)),
             ('reference_frame', 'Geometry reference keyframe', self.camera_geometry_reference_frame() or '')])
        if options is None:
            return
        try:
            revised = normalize_camera_review(dict(policy=CAMERA_REVIEW_POLICY,
                roi_px=self.scale_review_rectangle(options['roi'])[1], observation_sigma_px=float(options['sigma']),
                max_disagreement_px=float(options['limit']), timeline=self.geometry_timeline()))
            reference = int(options['reference_frame']) if options.get('reference_frame') else None
            if self.camera_motion_keyframes and not any(
                    p is not None for p in self.camera_motion_keyframes.get(reference, ())):
                raise ValueError('Choose a keyframe with saved Camera anchors.')
        except ValueError as exc:
            QMessageBox.warning(self, tr('Camera review settings'), str(exc))
            return
        self.push_camera_undo()
        self._camera_geometry_version = FLOAT_CAMERA
        self._camera_review_settings = revised
        self._camera_geometry_reference_frame = reference
        self.add_history_event("camera_review", "Camera review settings", frames=str(reference or ""), kind="camera")
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified('Camera model review changed')
        self.sync_camera_motion_controls()

    def camera_geometry_point(self, x, y):
        if self.camera_geometry_version() == FLOAT_CAMERA:
            return float(x), float(y)
        return int(round(float(x))), int(round(float(y)))

    def camera_anchor_labels(self, minimum: int = 0) -> list[str]:
        names = list(getattr(self, "camera_anchor_names", ()))
        count = max(int(self.camera_anchor_count), minimum)
        used = {int(match[1]) for name in names if (match := re.fullmatch(r"Anchor (\d+)", name))}
        number = max(used, default=0) + 1
        names.extend(f"Anchor {number + offset}" for offset in range(count - len(names)))
        self.camera_anchor_names = names
        return names

    def camera_anchor_name(self, slot: int) -> str:
        return self.camera_anchor_labels(slot + 1)[slot]

    def set_camera_anchor_count_from_ui(self, text: str) -> None:
        count = max(1, min(8, safe_int(text, 1) or 1))
        if count == self.camera_anchor_count:
            return
        self.push_camera_undo()
        self.camera_anchor_labels(count)
        self.camera_anchor_count = count
        self.active_camera_anchor_index = min(max(0, int(self.active_camera_anchor_index)), count - 1)
        if self.selected_camera_anchor_index is not None and int(self.selected_camera_anchor_index) >= count:
            self.selected_camera_anchor_index = None
        self.sync_camera_motion_controls()
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera anchor count changed")

    def set_active_camera_anchor_from_ui(self, text: str) -> None:
        value = str(text or "").strip()
        if not value:
            self.clear_camera_anchor_selection(refresh=True)
            return
        if hasattr(self, "camera_anchor_lock_check") and self.camera_anchor_lock_check.isChecked():
            self.camera_anchor_lock_check.blockSignals(True)
            self.camera_anchor_lock_check.setChecked(False)
            self.camera_anchor_lock_check.blockSignals(False)
            if hasattr(self, "canvas"):
                self.canvas.set_camera_anchor_lock(False)
        idx = self.camera_active_anchor_combo.currentData()
        if idx is not None:
            self.select_camera_anchor(int(idx), refresh=True)

    def camera_anchor_lock_changed(self, state: int) -> None:
        locked = bool(state)
        if locked:
            self.clear_camera_anchor_selection(refresh=False)
        if hasattr(self, "canvas"):
            self.canvas.set_camera_anchor_lock(locked)
        if hasattr(self, "camera_active_anchor_combo"):
            self.camera_active_anchor_combo.blockSignals(True)
            if locked:
                self.camera_active_anchor_combo.setCurrentText("")
            self.camera_active_anchor_combo.blockSignals(False)
        self.refresh_display()

    def sync_camera_motion_controls(self) -> None:
        if not hasattr(self, "camera_motion_enable_check"):
            return
        enabled = bool(self.camera_motion_enable_check.isChecked())
        for widget in [
            self.camera_motion_clear_frame_btn,
            self.camera_motion_auto_btn,
            self.camera_motion_threshold_btn,
            self.camera_motion_threshold_spin,
            self.camera_motion_hud_scale_spin,
            self.camera_anchor_count_combo,
            self.camera_active_anchor_combo,
            self.camera_motion_add_frame_btn,
            self.camera_anchor_lock_check,
        ]:
            widget.setEnabled(enabled)
        self.camera_motion_clear_all_btn.setEnabled(
            bool(self.camera_motion_keyframes or self.camera_motion_by_frame)
        )
        if not enabled:
            self.clear_camera_anchor_selection(refresh=False)
        locked = enabled and hasattr(self, "camera_anchor_lock_check") and self.camera_anchor_lock_check.isChecked()
        self.camera_active_anchor_combo.blockSignals(True)
        self.camera_active_anchor_combo.clear()
        self.camera_active_anchor_combo.addItem("")
        for idx, name in enumerate(self.camera_anchor_labels()):
            self.camera_active_anchor_combo.addItem(name, idx)
            self.camera_active_anchor_combo.model().item(idx + 1).setEnabled(idx < self.camera_anchor_count)
        if locked:
            self.camera_active_anchor_combo.setCurrentText("")
        elif self.selected_camera_anchor_index is None:
            self.camera_active_anchor_combo.setCurrentText("")
        else:
            self.camera_active_anchor_combo.setCurrentIndex(
                self.camera_active_anchor_combo.findData(int(self.selected_camera_anchor_index)))
        self.camera_active_anchor_combo.blockSignals(False)
        if hasattr(self, "canvas"):
            self.canvas.set_camera_anchor_lock(bool(locked))
            self.canvas.set_selected_camera_anchor(None if locked else (self.selected_camera_anchor_index if enabled else None))
        if hasattr(self, "camera_motion_model_combo"):
            combo = self.camera_motion_model_combo
            with QSignalBlocker(combo):
                combo.setCurrentIndex(combo.findData(self.camera_motion_model_name()))
                for index in range(1, combo.count()):
                    combo.model().item(index).setEnabled(
                        CAMERA_MODE_MIN_POINTS[combo.itemData(index)] <= self.camera_anchor_count)
            combo.setEnabled(enabled)
            self.update_camera_auto_model()
        self.camera_review_button.setEnabled(enabled)
        self.camera_active_anchor_combo.setEnabled(enabled)
        if hasattr(self, "camera_motion_table"):
            self.camera_motion_table.setEnabled(True)

    def default_camera_anchor_points(self) -> list[tuple[int, int]]:
        width = max(1, int(safe_float(getattr(self.session, "width", 0), 0) or 1))
        height = max(1, int(safe_float(getattr(self.session, "height", 0), 0) or 1))
        templates = {
            1: [(0.50, 0.50)],
            2: [(0.33, 0.50), (0.67, 0.50)],
            3: [(0.50, 0.28), (0.30, 0.72), (0.70, 0.72)],
            4: [(0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75)],
            5: [(0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75), (0.50, 0.50)],
            6: [(0.20, 0.25), (0.50, 0.20), (0.80, 0.25), (0.20, 0.75), (0.50, 0.80), (0.80, 0.75)],
            7: [(0.20, 0.20), (0.50, 0.18), (0.80, 0.20), (0.82, 0.50), (0.80, 0.80), (0.20, 0.80), (0.18, 0.50)],
            8: [(0.20, 0.20), (0.50, 0.18), (0.80, 0.20), (0.82, 0.50), (0.80, 0.80), (0.50, 0.82), (0.20, 0.80), (0.18, 0.50)],
        }
        fractions = templates.get(int(self.camera_anchor_count), templates[1])
        points = [(int(round(width * x)), int(round(height * y))) for x, y in fractions]
        while len(points) < int(self.camera_anchor_count):
            points.append(points[-1] if points else (width // 2, height // 2))
        return points[: int(self.camera_anchor_count)]

    def camera_point_slots(self, points: Any) -> list[tuple[int, int] | None]:
        """Preserve anchor-number slots, including explicitly cleared anchors."""
        out: list[tuple[int, int] | None] = []
        if isinstance(points, dict):
            iterable = [points]
        elif isinstance(points, tuple) and len(points) == 2 and math.isfinite(safe_float(points[0], math.nan)) and math.isfinite(safe_float(points[1], math.nan)):
            iterable = [points]
        else:
            iterable = list(points or [])
        for item in iterable[:8]:
            if item is None:
                out.append(None)
                continue
            if isinstance(item, dict):
                x = safe_float(item.get("x"), math.nan)
                y = safe_float(item.get("y"), math.nan)
            else:
                try:
                    x, y = item
                except Exception:
                    x, y = math.nan, math.nan
            if math.isfinite(x) and math.isfinite(y):
                out.append(self.camera_geometry_point(x, y))
            else:
                out.append(None)
        return out

    def normalise_camera_points(self, points: Any) -> list[tuple[int, int]]:
        """Return explicitly supplied anchors in stable anchor-number order."""
        return [point for point in self.camera_point_slots(points) if point is not None]

    def camera_interpolator_signature(self) -> tuple[Any, ...]:
        return (
            getattr(self, "_camera_motion_revision", 0),
            id(self.camera_motion_keyframes),
            len(self.camera_motion_keyframes),
            int(self.camera_anchor_count),
            int(self.camera_motion_threshold()),
            self.camera_motion_model_name(),
            self.camera_geometry_version(),
            id(getattr(self, '_camera_review_settings', None)),
            self.camera_geometry_reference_frame(),
            id(getattr(self, 'video_pts_index', None)),
            self.session.annotation_view_size() if getattr(self, '_camera_review_settings', None) == {} else None,
        )

    def camera_geometry_reference_frame(self):
        frames = self.camera_motion_keyframes
        if not frames:
            return None
        initial = next((k for k in sorted(frames) if any(p is not None for p in frames[k])), None)
        review = getattr(self, '_camera_review_settings', None)
        if review is not None and review.get('policy', CAMERA_REVIEW_POLICY) in KEYFRAME_REVIEW_POLICIES:
            if getattr(self, '_camera_geometry_reference_frame', None) is None:
                self._camera_geometry_reference_frame = initial
            return self._camera_geometry_reference_frame
        return initial

    def invalidate_camera_motion_interpolator(
        self,
        *,
        invalidate_canvas: bool = True,
    ) -> None:
        self._camera_motion_revision = getattr(self, "_camera_motion_revision", 0) + 1
        self._camera_interpolator_signature = None
        self._camera_anchor_samples_cache = []
        self._camera_hud_segments = None
        if (self.camera_motion_keyframes
                or self.camera_motion_by_frame is getattr(self, "_camera_derived_motion", None)):
            self.camera_motion_by_frame = {}
        self._camera_derived_motion = None
        if invalidate_canvas:
            self._camera_canvas_cache = None
            self._camera_canvas_preview = None
        controller = getattr(self,'filter_controller',None)
        if controller and controller.query is not None and controller.query.get('coordinates') == 'Camera':
            controller.invalidate()
        if getattr(self, 'scale_edit_active', False):
            self.scale_evidence_changed(record=False)

    def compile_camera_motion_interpolator(self) -> None:
        signature = self.camera_interpolator_signature()
        if self._camera_interpolator_signature == signature:
            return
        key_frames = sorted(self.camera_motion_keyframes)
        samples = [([], []) for _ in range(int(self.camera_anchor_count))]
        for frame in key_frames:
            for slot, point in enumerate(self.camera_point_slots(self.camera_motion_keyframes[frame])[:len(samples)]):
                if point is not None:
                    samples[slot][0].append(frame)
                    samples[slot][1].append(point)
        self._camera_key_frames = key_frames
        self._camera_anchor_samples_cache = samples
        self._camera_reference_points = camera_anchor_references(
            samples, self.camera_motion_model_name(), self.camera_motion_threshold(),
            floating=self.camera_geometry_version() == FLOAT_CAMERA,
            connected_only=self.camera_geometry_version() == FLOAT_CAMERA, review=self.camera_review_options())
        ranges = [(frames[0], frames[-1]) for frames, _ in samples if frames]
        self._camera_fit_bounds = ((min(a for a, _ in ranges), max(b for _, b in ranges))
                                   if ranges else None)
        self._camera_hud_segments = None
        if key_frames:
            self.camera_motion_by_frame = {}
            self._camera_derived_motion = self.camera_motion_by_frame
        self._camera_interpolator_signature = signature

    def build_camera_hud_segments(
        self, key_frames: list[int]
    ) -> list[tuple[int, int, dict[str, Any]]]:
        """Compile compact movement segments without expanding every frame."""
        if len(key_frames) < 2 or not any(point is not None for point in self._camera_reference_points):
            return []
        threshold = float(self.camera_motion_threshold())
        points = np.stack([
            interpolate_available_camera_points(key_frames, frames, values, floating=self.camera_geometry_version() == FLOAT_CAMERA)
            for frames, values in self._camera_anchor_samples_cache if frames
        ], axis=1)
        changes = np.diff(points, axis=0)
        deltas = np.nansum(changes, axis=1) / np.maximum(np.isfinite(changes[:, :, 0]).sum(axis=1)[:, None], 1)
        segments = []

        def add_segment(start, end, dx, dy):
            movement = math.hypot(dx, dy)
            active = movement >= threshold and movement > 0.0
            segments.append((max(1, start + 1), end, {
                "active": active, "dx": dx if active else 0, "dy": dy if active else 0,
                "source": "keyframe_event_segment", "segment_start": start, "segment_end": end,
                "segment_movement_px": movement,
            }))

        start = key_frames[0]
        sx = sy = 0.0
        for left, right, (dx, dy) in zip(key_frames, key_frames[1:], deltas.tolist()):
            norm = math.hypot(dx, dy) * math.hypot(sx, sy)
            if start < left and norm and (dx*sx + dy*sy) / norm < 0.25:
                add_segment(start, left, sx, sy)
                start, sx, sy = left, 0.0, 0.0
            sx, sy = sx + dx, sy + dy
            if math.hypot(sx, sy) >= threshold:
                add_segment(start, right, sx, sy)
                start, sx, sy = right, 0.0, 0.0
        if start < key_frames[-1]:
            add_segment(start, key_frames[-1], sx, sy)
        return segments

    def camera_hud_for_frame(self, frame_id: int) -> dict[str, Any]:
        self.compile_camera_motion_interpolator()
        if self._camera_hud_segments is None:
            self._camera_hud_segments = self.build_camera_hud_segments(self._camera_key_frames)
            self._camera_hud_starts = [start for start, _, _ in self._camera_hud_segments]
        frame_i = int(frame_id)
        index = bisect_right(self._camera_hud_starts, frame_i) - 1
        if index >= 0:
            _, end, payload = self._camera_hud_segments[index]
            if frame_i <= end:
                return dict(payload)
        return {"active": False, "dx": 0, "dy": 0}

    def _interpolated_camera_anchor_slots_from_cache(
        self, frame_id: int
    ) -> list[tuple[int, int] | None]:
        frame_i = int(frame_id)
        slots: list[tuple[int, int] | None] = []
        for frames, points in self._camera_anchor_samples_cache:
            if not frames or frame_i < frames[0] or frame_i > frames[-1]:
                slots.append(None)
                continue
            pos = bisect_right(frames, frame_i)
            if pos <= 0:
                slots.append(points[0])
                continue
            if pos >= len(frames):
                slots.append(points[-1])
                continue
            left_frame, right_frame = frames[pos - 1], frames[pos]
            left_point, right_point = points[pos - 1], points[pos]
            span = max(1, int(right_frame - left_frame))
            t = float(frame_i - left_frame) / float(span)
            slots.append(self.camera_geometry_point(left_point[0] + (right_point[0] - left_point[0]) * t,
                                                    left_point[1] + (right_point[1] - left_point[1]) * t))
        return slots

    def camera_fit_points(self, frame_id: int):
        """Pair each usable point with the reference for the same anchor."""
        bounds = self._camera_fit_bounds
        if bounds is None:
            return [], []
        frame = min(max(int(frame_id), bounds[0]), bounds[1])
        slots = self._interpolated_camera_anchor_slots_from_cache(frame)
        pairs = [(point, reference) for point, reference in zip(slots, self._camera_reference_points)
                 if point is not None and reference is not None]
        if not pairs:
            return [], []
        current, reference = zip(*pairs)
        return list(current), list(reference)

    def interpolated_camera_anchor_slots(
        self, frame_id: int
    ) -> list[tuple[int, int] | None] | None:
        if not self.camera_motion_keyframes:
            return None
        self.compile_camera_motion_interpolator()
        return self._interpolated_camera_anchor_slots_from_cache(int(frame_id))

    def camera_reference_points(self) -> list[tuple[int, int]] | None:
        if not self.camera_motion_keyframes:
            return None
        self.compile_camera_motion_interpolator()
        return [point for point in self._camera_reference_points if point is not None] or None

    def interpolated_camera_anchors(self, frame_id: int) -> list[tuple[int, int]] | None:
        slots = self.interpolated_camera_anchor_slots(int(frame_id))
        if slots is None:
            return None
        points = [point for point in slots if point is not None]
        return points or None

    def parse_camera_pair(self, text: Any) -> tuple[int, int] | None:
        parts = str(text or '').replace('，', ',').replace(',', ' ').split()
        if len(parts) != 2 or any(re.fullmatch(r'[+-]?\d+', part) is None for part in parts):
            return None
        return int(parts[0]), int(parts[1])

    def camera_motion_for_points(
        self,
        current_points: list[tuple[int, int]],
        reference_points: list[tuple[int, int]],
        activity_points: list[tuple[int, int]] | None = None,
    ) -> dict[str, Any]:
        return camera_motion_from_anchors(current_points, reference_points, activity_points,
                                         threshold=self.camera_motion_threshold(), mode=self.camera_motion_model_name(),
                                         floating=self.camera_geometry_version() == FLOAT_CAMERA)

    def camera_segment_hud_vectors(self, max_frame: int) -> dict[int, dict[str, Any]]:
        if not self.camera_motion_keyframes:
            return {}
        keys = sorted(int(k) for k in self.camera_motion_keyframes)
        if len(keys) < 2:
            return {}
        threshold = float(self.camera_motion_threshold())
        hud: dict[int, dict[str, Any]] = {}
        intervals: list[dict[str, Any]] = []
        for left, right in zip(keys[:-1], keys[1:]):
            left_points = self.interpolated_camera_anchors(left) or []
            right_points = self.interpolated_camera_anchors(right) or []
            count = min(len(left_points), len(right_points))
            if count <= 0:
                continue
            left_array = np.array(left_points[:count], dtype=np.float64)
            right_array = np.array(right_points[:count], dtype=np.float64)
            deltas = right_array - left_array
            movement = float(np.max(np.linalg.norm(deltas, axis=1))) if len(deltas) else 0.0
            centroid_delta = np.mean(deltas, axis=0) if len(deltas) else np.array([0.0, 0.0])
            intervals.append(
                {
                    "start": int(left),
                    "end": int(right),
                    "delta": np.array([float(centroid_delta[0]), float(centroid_delta[1])], dtype=np.float64),
                    "movement": float(movement),
                }
            )

        def flush_segment(pending: list[dict[str, Any]]) -> None:
            if not pending:
                return
            total_delta = np.sum([item["delta"] for item in pending], axis=0)
            movement = float(np.linalg.norm(total_delta))
            active = bool(movement >= threshold and movement > 0.0)
            dx = int(round(float(total_delta[0]))) if active else 0
            dy = int(round(float(total_delta[1]))) if active else 0
            segment = {
                "active": active,
                "dx": dx,
                "dy": dy,
                "source": "keyframe_event_segment",
                "segment_start": int(pending[0]["start"]),
                "segment_end": int(pending[-1]["end"]),
                "segment_movement_px": movement,
            }
            for frame in range(max(1, int(segment["segment_start"]) + 1), min(int(max_frame), int(segment["segment_end"])) + 1):
                hud[int(frame)] = dict(segment)

        pending: list[dict[str, Any]] = []
        pending_delta = np.array([0.0, 0.0], dtype=np.float64)
        for interval in intervals:
            delta = np.array(interval["delta"], dtype=np.float64)
            if pending and np.linalg.norm(delta) > 0 and np.linalg.norm(pending_delta) > 0:
                direction_cos = float(np.dot(delta, pending_delta) / (np.linalg.norm(delta) * np.linalg.norm(pending_delta)))
                if direction_cos < 0.25:
                    flush_segment(pending)
                    pending = []
                    pending_delta = np.array([0.0, 0.0], dtype=np.float64)
            pending.append(interval)
            pending_delta = pending_delta + delta
            if np.linalg.norm(pending_delta) >= threshold:
                flush_segment(pending)
                pending = []
                pending_delta = np.array([0.0, 0.0], dtype=np.float64)
        flush_segment(pending)
        return hud

    def load_camera_motion_from_working_df(
        self,
        boutlist_camera_motion: Any = None,
        compact_override: dict | None = None,
        *,
        resolved_enable: Any = None,
        use_legacy_motion: bool = True,
    ) -> None:
        self.camera_motion_by_frame = {}
        self.camera_motion_keyframes = {}
        self.invalidate_camera_motion_interpolator(invalidate_canvas=True)
        df = self.session.working_df
        required = {"frame", "camera_motion_dx", "camera_motion_dy"}
        has_motion_columns = use_legacy_motion and required.issubset(df.columns)
        h_cols = [f"camera_motion_h{r}{c}" for r in range(3) for c in range(3)]
        has_h = set(h_cols).issubset(set(df.columns))
        keyframe_col = "camera_motion_keyframe"
        anchor_cols = []
        for idx in range(8):
            anchor_cols.extend([f"camera_anchor{idx + 1}_x", f"camera_anchor{idx + 1}_y"])
        compact_keyframes_col = "camera_anchor_keyframes"
        stored_enabled: bool | None = None
        stored_anchor_count: int | None = None
        self.camera_anchor_names = []
        self.camera_motion_model = "auto"
        self._camera_geometry_version = INTEGER_CAMERA
        self._camera_review_settings = None
        self._camera_geometry_reference_frame = None
        compact_values = ([json.dumps(compact_override)] if compact_override is not None else
                          df[compact_keyframes_col].dropna().tolist() if compact_keyframes_col in df.columns else [])
        if compact_values:
            for raw_value in compact_values:
                text = str(raw_value).strip()
                if not text:
                    continue
                try:
                    payload = json.loads(text)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                if "keyframes" in payload:
                    version = payload.get('geometry_engine_version', INTEGER_CAMERA)
                    if version not in (INTEGER_CAMERA, FLOAT_CAMERA):
                        raise ValueError(f'Unsupported saved Camera geometry {version!r}')
                    self._camera_geometry_version = version
                    self._camera_review_settings = normalize_camera_review(payload.get('review'))
                    self._camera_geometry_reference_frame = safe_int(payload.get('geometry_reference_frame'), None)
                    if self._camera_review_settings is not None and version != FLOAT_CAMERA:
                        raise ValueError('Camera review requires subpixel geometry')
                    for key, widget, convert in (
                        ('threshold', self.camera_motion_threshold_spin, safe_int),
                        ('hud_scale', self.camera_motion_hud_scale_spin, safe_float),
                    ):
                        if (value := convert(payload.get(key), None)) is not None:
                            self.set_widget_value_quietly(widget, value)
                    if "enabled" in payload:
                        stored_enabled = bool(payload.get("enabled"))
                    parsed_count = safe_int(payload.get("anchor_count"), None)
                    if parsed_count is not None:
                        stored_anchor_count = max(1, min(8, int(parsed_count)))
                    names = payload.get("anchor_names")
                    if (isinstance(names, list) and len(names) <= 8
                            and all(isinstance(name, str) and name.strip() for name in names)
                            and len(set(names)) == len(names)):
                        self.camera_anchor_names = names
                    candidate = payload.get("model")
                    if isinstance(candidate, str) and candidate in CAMERA_MODE_MIN_POINTS:
                        self.camera_motion_model = candidate
                    keyframe_payload = payload.get("keyframes", {})
                else:
                    # Legacy compact format was the frame mapping itself.
                    keyframe_payload = payload
                if not isinstance(keyframe_payload, dict):
                    continue
                for raw_frame, raw_points in keyframe_payload.items():
                    frame_id = safe_int(raw_frame, None)
                    if frame_id is None or not isinstance(raw_points, list):
                        continue
                    points: list[tuple[int, int] | None] = []
                    for raw_point in raw_points[:8]:
                        if raw_point is None:
                            points.append(None)
                            continue
                        if not isinstance(raw_point, (list, tuple)) or len(raw_point) < 2:
                            points.append(None)
                            continue
                        x = safe_float(raw_point[0], math.nan)
                        y = safe_float(raw_point[1], math.nan)
                        if math.isfinite(x) and math.isfinite(y):
                            points.append(self.camera_geometry_point(x, y))
                        else:
                            points.append(None)
                    self.camera_motion_keyframes[int(frame_id)] = points
                break
        # Compact keyframes are the authoritative representation. Per-frame
        # columns are only loaded for legacy CSVs that have no keyframes.
        motion_columns = ['camera_motion_dx', 'camera_motion_dy', 'camera_motion_model'] + (h_cols if has_h else [])
        motion_source = pd.DataFrame()
        if has_motion_columns and not self.camera_motion_keyframes:
            frame_col = pd.to_numeric(df["frame"], errors="coerce")
            motion_source = df.loc[:, [col for col in motion_columns if col in df]].assign(_frame_num=frame_col)
            motion_source = motion_source.dropna(subset=['_frame_num']).drop_duplicates('_frame_num').sort_values('_frame_num')
        for row in motion_source.to_dict('records'):
            fid = int(round(float(row['_frame_num'])))
            dx = int(round(safe_float(row.get("camera_motion_dx"), 0.0)))
            dy = int(round(safe_float(row.get("camera_motion_dy"), 0.0)))
            motion = {
                "active": False,
                "dx": dx,
                "dy": dy,
                "source": "csv",
                "model": str(row.get("camera_motion_model", "translation") or "translation"),
            }
            if has_h:
                values = [safe_float(row.get(col), math.nan) for col in h_cols]
                if all(math.isfinite(v) for v in values):
                    matrix = np.array(values, dtype=float).reshape(3, 3)
                    scale = matrix[2, 2]
                    if abs(scale) > 1e-9 and np.array_equal(matrix[:, :2], np.eye(3)[:, :2] * scale):
                        matrix /= scale
                        matrix[:2, 2] = np.rint(matrix[:2, 2])
                    motion["homography"] = matrix.tolist()
            else:
                # Minimal CSVs persist absolute translation directly. Keep it
                # usable for expanded-canvas placement without treating the
                # accumulated offset as an active HUD movement segment.
                motion["homography"] = [
                    [1.0, 0.0, float(dx)],
                    [0.0, 1.0, float(dy)],
                    [0.0, 0.0, 1.0],
                ]
            self.camera_motion_by_frame[fid] = motion
        if not motion_source.empty and keyframe_col in df:
            selected = pd.to_numeric(df[keyframe_col], errors='coerce').fillna(0).gt(0)
            keyframes = df.loc[selected, [col for col in anchor_cols if col in df]].assign(_frame_num=frame_col.loc[selected])
            keyframes = keyframes.dropna(subset=['_frame_num']).drop_duplicates('_frame_num').sort_values('_frame_num')
            for krow in keyframes.to_dict('records'):
                fid = int(round(float(krow['_frame_num'])))
                points = []
                for idx in range(8):
                    x = safe_float(krow.get(f"camera_anchor{idx + 1}_x"), math.nan)
                    y = safe_float(krow.get(f"camera_anchor{idx + 1}_y"), math.nan)
                    points.append((int(round(x)), int(round(y))) if math.isfinite(x) and math.isfinite(y) else None)
                while points and points[-1] is None:
                    points.pop()
                if points:
                    self.camera_motion_keyframes[fid] = points
        if not self.camera_motion_keyframes and not self.camera_motion_by_frame and not compact_values:
            self._camera_geometry_version = FLOAT_CAMERA
            self._camera_review_settings = {}
        if stored_anchor_count is not None:
            self.camera_anchor_count = stored_anchor_count
            if hasattr(self, "camera_anchor_count_combo"):
                self.set_widget_value_quietly(self.camera_anchor_count_combo, str(stored_anchor_count))
        if self.camera_motion_keyframes:
            max_count = max((len(points) for points in self.camera_motion_keyframes.values()), default=0)
            self.camera_anchor_labels(max_count)
            desired_count = stored_anchor_count if stored_anchor_count is not None else max_count
            if desired_count > 0:
                self.camera_anchor_count = max(1, min(8, desired_count))
            if hasattr(self, "camera_anchor_count_combo"):
                self.camera_anchor_count_combo.blockSignals(True)
                if str(self.camera_anchor_count) not in [self.camera_anchor_count_combo.itemText(i) for i in range(self.camera_anchor_count_combo.count())]:
                    self.camera_anchor_count_combo.addItem(str(self.camera_anchor_count))
                self.camera_anchor_count_combo.setCurrentText(str(self.camera_anchor_count))
                self.camera_anchor_count_combo.blockSignals(False)
            for frame in list(self.camera_motion_keyframes):
                self.camera_motion_keyframes[frame] = self.camera_point_slots(
                    self.camera_motion_keyframes[frame]
                )
            self.recompute_camera_motion_from_keyframes(refresh=False)
        def optional_bool(value: Any) -> bool | None:
            if value is None or str(value).strip().lower() in {"", "nan", "none"}:
                return None
            if isinstance(value, str):
                return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}
            return bool(safe_int(value, 0) or 0)

        has_motion = bool(self.camera_motion_keyframes or self.camera_motion_by_frame)
        boutlist_enabled = optional_bool(boutlist_camera_motion)
        selected_enabled: bool
        record_enable_change = False
        previous_enable_state: bool | None = None
        reason = "Camera state loaded"
        if resolved_enable is not None:
            selected_enabled = bool(optional_bool(resolved_enable))
        elif has_motion and stored_enabled is not None and boutlist_enabled is not None and stored_enabled != boutlist_enabled:
            answer = QMessageBox.question(
                self,
                tr("Camera motion state conflict"),
                tr('Camera motion enable states differ.\n\nCSV: {v0}\nBoutlist: {v1}\n\nEnable Camera motion?', v0=('enabled' if stored_enabled else 'disabled'), v1=('enabled' if boutlist_enabled else 'disabled')),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes if stored_enabled else QMessageBox.StandardButton.No,
            )
            selected_enabled = answer == QMessageBox.StandardButton.Yes
            record_enable_change = selected_enabled != stored_enabled
            previous_enable_state = stored_enabled
            reason = "Camera enable conflict resolved"
        elif stored_enabled is not None:
            selected_enabled = bool(stored_enabled)
        elif boutlist_enabled is not None:
            selected_enabled = boutlist_enabled
            record_enable_change = selected_enabled
            previous_enable_state = False
            reason = "Camera enable state imported from boutlist"
        else:
            selected_enabled = has_motion and self.setting_bool("camera/enabled", False)
        self.apply_loaded_camera_enable_state(
            selected_enabled,
            record_change=record_enable_change,
            reason=reason,
            previous_enabled=previous_enable_state,
        )
        self.update_camera_motion_table()

    def select_camera_anchor(self, index: int, *, refresh: bool = True) -> None:
        if hasattr(self, "camera_motion_enable_check") and not self.camera_motion_enable_check.isChecked():
            return
        if hasattr(self, "camera_anchor_lock_check") and self.camera_anchor_lock_check.isChecked():
            self.camera_anchor_lock_check.blockSignals(True)
            self.camera_anchor_lock_check.setChecked(False)
            self.camera_anchor_lock_check.blockSignals(False)
            if hasattr(self, "canvas"):
                self.canvas.set_camera_anchor_lock(False)
        idx = max(0, min(int(index), int(self.camera_anchor_count) - 1))
        self.selected_camera_anchor_index = idx
        self.active_camera_anchor_index = idx
        self.setting_camera_motion_anchor = False
        self.canvas.allow_outside_click = False
        self.canvas.set_selected_camera_anchor(idx)
        if hasattr(self, "camera_active_anchor_combo"):
            self.camera_active_anchor_combo.blockSignals(True)
            self.camera_active_anchor_combo.setCurrentIndex(self.camera_active_anchor_combo.findData(idx))
            self.camera_active_anchor_combo.blockSignals(False)
        if refresh:
            self.refresh_display()
        self.statusBar().showMessage(tr('Camera anchor {v0} selected. Drag it, click the image, or use arrow keys to move it.', v0=self.camera_anchor_name(idx)))

    def clear_camera_anchor_selection(self, *, refresh: bool = True) -> None:
        self.selected_camera_anchor_index = None
        self.setting_camera_motion_anchor = False
        if hasattr(self, "canvas"):
            self.canvas.allow_outside_click = False
            self.canvas.set_selected_camera_anchor(None)
        if hasattr(self, "camera_active_anchor_combo"):
            self.camera_active_anchor_combo.blockSignals(True)
            self.camera_active_anchor_combo.setCurrentText("")
            self.camera_active_anchor_combo.blockSignals(False)
        if refresh:
            self.refresh_display()

    def toggle_camera_motion_anchor_mode(self, checked: bool | None = None) -> None:
        checked = bool(checked)
        if checked:
            self.select_camera_anchor(self.active_camera_anchor_index, refresh=True)
        else:
            self.clear_camera_anchor_selection(refresh=True)

    def set_camera_motion_anchor_at(self, x: float, y: float) -> None:
        if self.annotation_commit_busy():
            return
        ctrl = self.tracking_controller
        if ctrl.camera_anchor is not None:
            ctrl.quick_correct(x, y)
            return
        if hasattr(self, "camera_motion_enable_check") and not self.camera_motion_enable_check.isChecked():
            return
        frame = int(self.current_frame)
        if frame in self.camera_motion_keyframes:
            points = self.camera_point_slots(self.camera_motion_keyframes.get(frame))
        else:
            points = []
        idx_source = self.selected_camera_anchor_index if self.selected_camera_anchor_index is not None else self.active_camera_anchor_index
        idx = max(0, min(int(idx_source), int(self.camera_anchor_count) - 1))
        while len(points) <= idx:
            points.append(None)
        self.active_camera_anchor_index = idx
        old_point = points[idx] if idx < len(points) else None
        new_point = self.camera_geometry_point(x, y)
        if old_point == new_point and frame in self.camera_motion_keyframes:
            return
        self.push_camera_undo()
        points[idx] = new_point
        self.camera_motion_keyframes[frame] = points
        self.add_history_event("camera_anchor", f"Set {self.camera_anchor_name(idx)} at ({new_point[0]}, {new_point[1]})", ids=self.camera_anchor_name(idx), frames=str(frame), kind="camera")
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera anchor changed")
        self.statusBar().showMessage(tr('Camera anchor {v0} set at frame {v1}: x={v2}, y={v3}.', v0=(idx + 1), v1=(frame), v2=(points[idx][0]), v3=(points[idx][1])))

    def begin_camera_motion_anchor_drag(self, index: int) -> None:
        ctrl = self.tracking_controller
        if ctrl.camera_anchor is not None:
            ctrl.pause()
            self._camera_track_drag = None
            return
        frame = int(self.current_frame)
        idx = max(0, min(int(index), int(self.camera_anchor_count) - 1))
        points = (
            self.camera_point_slots(self.camera_motion_keyframes.get(frame))
            if frame in self.camera_motion_keyframes
            else (self.interpolated_camera_anchor_slots(frame) or [])
        )
        while len(points) <= idx:
            points.append(None)
        self._camera_anchor_drag_state = {
            "frame": frame,
            "index": idx,
            "old_point": points[idx],
            "changed": False,
            "undo_pushed": False,
        }

    def refresh_camera_anchor_drag_preview(self) -> None:
        self._camera_anchor_preview_pending = False
        if self._camera_anchor_drag_state is None:
            return
        # Only the current-frame Camera transform/marker is rebuilt. The
        # complete table, timeline and expanded-canvas bounds wait for commit.
        self.show_frame(int(self.current_frame), update_panels=False)

    def finish_camera_motion_anchor_drag(
        self, index: int, x: float, y: float
    ) -> None:
        ctrl = self.tracking_controller
        if ctrl.camera_anchor is not None:
            point = getattr(self, '_camera_track_drag', None)
            if point is not None and int(index) == ctrl.camera_anchor:
                ctrl.quick_correct(*point)
            self._camera_track_drag = None
            return
        del x, y
        state = self._camera_anchor_drag_state
        self._camera_anchor_drag_state = None
        if self.camera_anchor_preview_timer.isActive():
            self.camera_anchor_preview_timer.stop()
        if not state or not bool(state.get("changed")):
            return
        frame = int(state["frame"])
        idx = int(state["index"])
        if idx != int(index):
            return
        slots = self.camera_point_slots(self.camera_motion_keyframes.get(frame))
        point = slots[idx] if idx < len(slots) else None
        if point is None:
            return
        self.recompute_camera_motion_from_keyframes(
            refresh=True,
            table_frames={frame},
        )
        self.add_history_event(
            "camera_anchor",
            f"Move {self.camera_anchor_name(idx)} to ({point[0]}, {point[1]})",
            ids=self.camera_anchor_name(idx),
            frames=str(frame),
            kind="camera",
        )
        self.mark_camera_motion_modified("Camera anchor changed")
        self.statusBar().showMessage(
            tr('Camera anchor {v0} moved at frame {v1}: x={v2}, y={v3}.', v0=(idx + 1), v1=(frame), v2=(point[0]), v3=(point[1]))
        )

    def add_camera_motion_keyframe(self) -> None:
        if self.annotation_commit_busy():
            return
        if hasattr(self, "camera_motion_enable_check") and not self.camera_motion_enable_check.isChecked():
            return
        frame = int(self.current_frame)
        if frame in self.camera_motion_keyframes:
            self.statusBar().showMessage(
                tr('Frame {v0} is already a camera keyframe.', v0=(frame)), 4000
            )
            return
        self.push_camera_undo()
        points = self.interpolated_camera_anchor_slots(frame) or []
        while points and points[-1] is None:
            points.pop()
        self.camera_motion_keyframes[frame] = list(points)
        self.add_history_event(
            "camera_keyframe",
            "Add camera keyframe",
            ids=", ".join(
                self.camera_anchor_name(i) for i, point in enumerate(points)
                if point is not None
            ),
            frames=str(frame),
            kind="camera",
        )
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera keyframe added")
        if not points:
            self.statusBar().showMessage(
                tr('Added an empty camera keyframe at frame {v0}. Select Anchor 1 and click its position.', v0=(frame))
            )
        else:
            self.statusBar().showMessage(tr('Added camera keyframe at frame {v0}.', v0=frame))

    def move_camera_motion_anchor(self, index: int, x: float, y: float) -> None:
        ctrl = self.tracking_controller
        if ctrl.camera_anchor is not None:
            if int(index) != ctrl.camera_anchor:
                return
            self._camera_track_drag = (x, y)
            points = self.camera_point_slots(self.camera_motion_keyframes.get(self.current_frame))
            while len(points) <= index: points.append(None)
            points[index] = self.camera_geometry_point(x, y)
            self.camera_motion_keyframes[self.current_frame] = points
            self.invalidate_camera_motion_interpolator(invalidate_canvas=False)
            self.camera_anchor_preview_timer.start(16)
            return
        if self.selected_camera_anchor_index is None or int(index) != int(self.selected_camera_anchor_index):
            return
        state = self._camera_anchor_drag_state
        if state is None:
            self.begin_camera_motion_anchor_drag(int(index))
            state = self._camera_anchor_drag_state
        if state is None:
            return
        frame = int(state["frame"])
        idx = max(0, min(int(index), int(self.camera_anchor_count) - 1))
        points = (
            self.camera_point_slots(self.camera_motion_keyframes.get(frame))
            if frame in self.camera_motion_keyframes
            else []
        )
        while len(points) <= idx:
            points.append(None)
        new_point = self.camera_geometry_point(x, y)
        if points[idx] == new_point:
            return
        if not bool(state.get("undo_pushed")):
            self.push_camera_undo()
            state["undo_pushed"] = True
        points[idx] = new_point
        self.camera_motion_keyframes[frame] = points
        state["changed"] = True
        self.active_camera_anchor_index = idx
        self.invalidate_camera_motion_interpolator(invalidate_canvas=False)
        if not self._camera_anchor_preview_pending:
            self._camera_anchor_preview_pending = True
            self.camera_anchor_preview_timer.start(16)

    def confirm_camera_edit(self, message: str) -> bool:
        if self.annotation_commit_busy():
            return False
        return QMessageBox.question(self, tr("Camera motion"), message,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def prune_camera_motion_anchors(self) -> None:
        from tracking.camera_tracking import redundant_anchor_frames

        threshold = self.camera_motion_threshold()
        self.compile_camera_motion_interpolator()
        removals = {
            (frame, slot)
            for slot, (frames, points) in enumerate(self._camera_anchor_samples_cache)
            for frame in redundant_anchor_frames(frames, points, threshold,
                                                  floating=self.camera_geometry_version() == FLOAT_CAMERA)
        }
        if not removals:
            self.statusBar().showMessage(tr("No camera anchor samples below the threshold can be removed."), 5000)
            return
        if not self.confirm_camera_edit(tr(
                "Remove {count} low-movement camera anchor sample(s) using a {threshold} px threshold?",
                count=len(removals), threshold=threshold)):
            return
        self.push_camera_undo()
        affected = {frame for frame, _ in removals}
        for frame in affected:
            points = self.camera_point_slots(self.camera_motion_keyframes[frame])
            kept = [None if (frame, slot) in removals else point for slot, point in enumerate(points)]
            if any(point is not None for point in kept):
                self.camera_motion_keyframes[frame] = kept
            else:
                del self.camera_motion_keyframes[frame]
        self.add_history_event(
            "camera_anchor", f"Remove {len(removals)} low-movement camera anchor sample(s)",
            frames=ranges_to_text(contiguous_ranges(affected)), kind="camera")
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera anchor samples removed")
        self.statusBar().showMessage(tr("Removed {count} low-movement camera anchor sample(s).",
                                        count=len(removals)), 5000)

    def clear_selected_camera_deltas(self) -> bool:
        """Reset selected derived deltas to zero as one camera edit."""
        if not hasattr(self, "camera_motion_table"):
            return False
        selected: set[tuple[int, int]] = set()
        for item in self.camera_motion_table.selectedItems():
            data = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(data, dict) or str(data.get("kind") or "") != "delta":
                continue
            frame = safe_int(data.get("frame"), None)
            anchor = safe_int(data.get("anchor"), None)
            if frame is not None and anchor is not None and 0 <= anchor < self.camera_anchor_count:
                selected.add((int(frame), int(anchor)))
        if not selected:
            return False
        frames = sorted(int(frame) for frame in self.camera_motion_keyframes)
        positions = {frame: index for index, frame in enumerate(frames)}
        changes: list[tuple[int, int]] = []
        new_keyframes = copy.deepcopy(self.camera_motion_keyframes)
        for frame, anchor in sorted(selected):
            frame_pos = positions.get(frame, -1)
            if frame_pos <= 0:
                continue
            current = self.camera_point_slots(new_keyframes.get(int(frame)))
            previous = self.camera_point_slots(
                new_keyframes.get(int(frames[frame_pos - 1]))
            )
            if anchor >= len(current) or anchor >= len(previous):
                continue
            if current[anchor] is None or previous[anchor] is None:
                continue
            if current[anchor] == previous[anchor]:
                continue
            current[anchor] = previous[anchor]
            new_keyframes[int(frame)] = current
            changes.append((int(frame), int(anchor)))
        if not changes:
            self.statusBar().showMessage(tr("Selected camera deltas are already zero or unavailable."))
            return True
        if len(selected) > 1 and not self.confirm_camera_edit(tr(
                "Clear {count} selected camera delta(s)?", count=len(changes))):
            return True
        self.push_camera_undo()
        self.camera_motion_keyframes = new_keyframes
        changed_frames = sorted({frame for frame, _anchor in changes})
        changed_anchors = sorted({anchor for _frame, anchor in changes})
        self.add_history_event(
            "camera_delta",
            f"Clear {len(changes)} selected camera delta(s)",
            ids=", ".join(self.camera_anchor_name(anchor) for anchor in changed_anchors),
            frames=ranges_to_text(contiguous_ranges(changed_frames)),
            kind="camera",
        )
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera deltas cleared")
        self.statusBar().showMessage(tr('Cleared {v0} selected camera delta(s).', v0=(len(changes))))
        return True

    def delete_camera_table_selection(self) -> bool:
        """Apply Camera Delete semantics to the current table selection."""
        if not hasattr(self, "camera_motion_table"):
            return False
        table = self.camera_motion_table
        slot = getattr(self, "_camera_selected_anchor_row", None)
        if slot is not None:
            return self.delete_camera_anchor_slot(slot)
        selected_items = list(table.selectedItems())
        full_columns: set[int] = set()
        for selected_range in table.selectedRanges():
            if (
                selected_range.topRow() == 0
                and selected_range.bottomRow() == max(0, table.rowCount() - 1)
            ):
                full_columns.update(
                    range(selected_range.leftColumn(), selected_range.rightColumn() + 1)
                )
        key_frames: set[int] = set()
        for item in selected_items:
            data = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(data, dict):
                continue
            if item.column() in full_columns:
                frame = safe_int(data.get("frame"), None)
                if frame is not None:
                    key_frames.add(int(frame))
        if key_frames:
            existing = sorted(
                frame for frame in key_frames if frame in self.camera_motion_keyframes
            )
            if not existing:
                return False
            if len(existing) > 1 and not self.confirm_camera_edit(tr(
                    "Delete {count} selected camera keyframe(s)?", count=len(existing))):
                return True
            self.push_camera_undo()
            for frame in existing:
                self.camera_motion_keyframes.pop(int(frame), None)
            self.add_history_event(
                "camera_keyframe",
                f"Delete {len(existing)} camera keyframe(s)",
                frames=ranges_to_text(contiguous_ranges(existing)),
                kind="camera",
            )
            self.recompute_camera_motion_from_keyframes(refresh=True)
            self.mark_camera_motion_modified("Camera keyframe deleted")
            self.statusBar().showMessage(
                tr('Deleted {v0} camera keyframe(s).', v0=(len(existing)))
            )
            return True

        selected_kinds = {
            str(data.get("kind") or "")
            for item in selected_items
            if isinstance((data := item.data(Qt.ItemDataRole.UserRole)), dict)
        }
        if selected_kinds and selected_kinds <= {"delta"}:
            return self.clear_selected_camera_deltas()

        anchors: set[tuple[int, int]] = set()
        for item in selected_items:
            data = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(data, dict) or str(data.get("kind") or "") != "anchor":
                continue
            frame = safe_int(data.get("frame"), None)
            anchor = safe_int(data.get("anchor"), None)
            if frame is not None and anchor is not None and 0 <= anchor < self.camera_anchor_count:
                anchors.add((int(frame), int(anchor)))
        if anchors:
            new_keyframes = copy.deepcopy(self.camera_motion_keyframes)
            cleared: list[tuple[int, int]] = []
            deleted_frames: set[int] = set()
            for frame, anchor in sorted(anchors):
                if frame not in new_keyframes:
                    continue
                slots = self.camera_point_slots(new_keyframes.get(frame))
                if anchor >= len(slots) or slots[anchor] is None:
                    continue
                slots[anchor] = None
                if any(point is not None for point in slots):
                    new_keyframes[frame] = slots
                else:
                    new_keyframes.pop(frame, None)
                    deleted_frames.add(frame)
                cleared.append((frame, anchor))
            if not cleared:
                self.statusBar().showMessage(tr("Selected camera anchors are already empty."))
                return True
            if len(anchors) > 1 and not self.confirm_camera_edit(tr(
                    "Clear {count} selected camera anchor value(s)?", count=len(cleared))):
                return True
            self.push_camera_undo()
            self.camera_motion_keyframes = new_keyframes
            self.add_history_event(
                "camera_anchor",
                f"Clear {len(cleared)} camera anchor value(s)",
                ids=", ".join(
                    self.camera_anchor_name(anchor)
                    for anchor in sorted({anchor for _frame, anchor in cleared})
                ),
                frames=ranges_to_text(
                    contiguous_ranges(sorted({frame for frame, _anchor in cleared}))
                ),
                kind="camera",
            )
            self.recompute_camera_motion_from_keyframes(refresh=True)
            self.mark_camera_motion_modified("Camera anchor cleared")
            suffix = (
                f"; deleted {len(deleted_frames)} now-empty keyframe(s)"
                if deleted_frames
                else ""
            )
            self.statusBar().showMessage(
                tr('Cleared {v0} camera anchor value(s){v1}.', v0=(len(cleared)), v1=(suffix))
            )
            return True

        frame = int(self.current_frame)
        if frame in self.camera_motion_keyframes:
            self.clear_camera_motion_current_frame()
            return True
        return False

    def delete_camera_anchor_slot(self, slot: int) -> bool:
        if self.annotation_commit_busy() or getattr(self.tracking_controller, "camera_anchor", None) is not None:
            return False
        names = self.camera_anchor_labels()
        name = names[slot]
        if not self.confirm_camera_edit(tr("Delete all observations of {anchor}?", anchor=name)):
            return True
        self.push_camera_undo()
        affected = []
        for frame, points in list(self.camera_motion_keyframes.items()):
            if slot >= len(points):
                continue
            if points[slot] is not None:
                affected.append(frame)
            remaining = list(points[:slot]) + list(points[slot + 1:])
            if any(point is not None for point in remaining):
                self.camera_motion_keyframes[frame] = remaining
            else:
                del self.camera_motion_keyframes[frame]
        # Keep one empty active slot if the only enabled anchor was deleted.
        if slot == 0 and self.camera_anchor_count == 1:
            self.camera_anchor_names = names[1:]
            if self.camera_anchor_names:
                # Preserve disabled slots while leaving the active slot empty.
                number = 1
                while f"Anchor {number}" in names:
                    number += 1
                self.camera_anchor_names.insert(0, f"Anchor {number}")
                for frame, points in self.camera_motion_keyframes.items():
                    self.camera_motion_keyframes[frame] = [None, *points]
        else:
            self.camera_anchor_names = names[:slot] + names[slot + 1:]
            if slot < self.camera_anchor_count:
                self.camera_anchor_count -= 1
        self.clear_camera_anchor_selection(refresh=False)
        self.clear_camera_anchor_row_selection()
        self.active_camera_anchor_index = 0
        self.set_widget_value_quietly(self.camera_anchor_count_combo, str(self.camera_anchor_count))
        self.sync_camera_motion_controls()
        self.add_history_event("camera_anchor", f"Delete {name}", ids=name,
                               frames=ranges_to_text(contiguous_ranges(sorted(affected))), kind="camera")
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera anchor deleted")
        return True

    def clear_camera_motion_current_frame(self) -> None:
        if self.annotation_commit_busy():
            return
        if hasattr(self, "camera_motion_enable_check") and not self.camera_motion_enable_check.isChecked():
            return
        frame = int(self.current_frame)
        if frame in self.camera_motion_keyframes:
            self.push_camera_undo()
            del self.camera_motion_keyframes[frame]
            self.add_history_event("camera_keyframe", "Delete camera keyframe", frames=str(frame), kind="camera")
            self.recompute_camera_motion_from_keyframes(refresh=True)
            self.mark_camera_motion_modified("Camera keyframe deleted")
            self.statusBar().showMessage(tr('Cleared camera-motion keyframe at frame {v0}.', v0=(frame)))

    def clear_camera_motion_all(self) -> None:
        legacy_columns = self.camera_csv_column_names(self.session.working_df)
        if not (self.camera_motion_keyframes or self.camera_motion_by_frame or legacy_columns):
            return
        if not self.confirm_camera_edit(tr("Clear all camera anchors and motion vectors?")):
            return
        self.push_camera_undo(include_session_df=bool(legacy_columns))
        old_frames = sorted(int(value) for value in self.camera_motion_keyframes)
        op = "camera_clear_legacy" if not old_frames and self.camera_motion_by_frame else "camera_clear"
        self.add_history_event(op, "Clear all camera keyframes and motion vectors",
                               ids=", ".join(self.camera_anchor_labels()[:self.camera_anchor_count]),
                               frames=ranges_to_text(contiguous_ranges(old_frames)), kind="camera")
        self.camera_motion_keyframes = {}
        self.camera_motion_by_frame = {}
        self._camera_geometry_reference_frame = None
        self.invalidate_camera_motion_interpolator(invalidate_canvas=True)
        self.remove_camera_motion_columns_from_session()
        self.mark_camera_motion_modified("Camera motion cleared")
        self.sync_camera_motion_controls()
        self.update_camera_motion_table()
        self.update_slider_marks()
        self.refresh_display()
        self.statusBar().showMessage(tr("Cleared camera-motion keyframes and preview vectors."))

    def recompute_camera_motion_from_keyframes(
        self,
        *,
        refresh: bool = False,
        table_frames: set[int] | None = None,
    ) -> None:
        self.invalidate_camera_motion_interpolator(invalidate_canvas=True)
        if not self.camera_motion_keyframes:
            self.update_camera_motion_table()
            self.update_camera_keyframe_marks()
            if refresh:
                self.refresh_display()
            return
        reference = self.camera_reference_points()
        if reference is None:
            self.camera_motion_by_frame = {}
            self.update_camera_motion_table()
            self.update_camera_keyframe_marks()
            if refresh:
                self.refresh_display()
            return
        self.compile_camera_motion_interpolator()
        # Prime only the visible frame. Other frames are evaluated lazily.
        self.camera_motion_for_frame(int(self.current_frame))
        if table_frames:
            self.update_camera_motion_table_columns(table_frames)
        else:
            self.update_camera_motion_table()
        self.update_camera_keyframe_marks()
        if refresh:
            self.refresh_display()

    def camera_motion_for_frame(self, frame_id: int) -> dict[str, Any]:
        frame_id = int(frame_id)
        review = getattr(self, '_display_geometry_review', None)
        if review is not None and review.get('motion') is not None:
            camera = review['motion']
            matrix = camera.matrix(frame_id)
            finite = np.isfinite(matrix).all()
            return dict(active=finite and not np.allclose(matrix, np.eye(3), atol=1e-9),
                        dx=float(matrix[0, 2]) if finite else 0., dy=float(matrix[1, 2]) if finite else 0.,
                        homography=matrix.tolist(), scale=self.camera_motion_hud_scale(), model=camera.model_for_frame(frame_id) or 'none',
                        camera_status=camera.frame_quality(frame_id)['status'])
        if self.camera_motion_keyframes:
            self.compile_camera_motion_interpolator()
        motion = dict(self.camera_motion_by_frame.get(frame_id, {}))
        if not motion and self.camera_motion_keyframes:
            camera = self.trail_camera_motion(include_inactive=True) if self.camera_review_options() is not None else None
            points, reference = self.camera_fit_points(frame_id) if camera is None else ((), ())
            if camera is not None and camera.samples:
                matrix, model = camera.reviewed_frame_matrix(frame_id)
                dx, dy = matrix[:2, 2] if model else (0., 0.)
                motion = dict(active=model is not None and not np.allclose(matrix, np.eye(3), atol=1e-9),
                              dx=dx, dy=dy, homography=matrix.tolist(), model=model or 'none',
                              camera_status=camera.frame_quality(frame_id)['status'] if camera.frame_policy else ('reviewed' if model else 'review_unresolved'))
                self.camera_motion_by_frame[frame_id] = dict(motion)
            elif points and reference:
                motion = self.camera_motion_for_points(points, reference, points)
                motion.update(self.camera_hud_for_frame(int(frame_id)))
                self.camera_motion_by_frame[int(frame_id)] = dict(motion)
            elif self.camera_geometry_version() == FLOAT_CAMERA:
                return dict(active=False, dx=0, dy=0, camera_status='missing_connected_reference',
                            homography=np.full((3, 3), np.nan).tolist(), scale=self.camera_motion_hud_scale())
        if not motion:
            return {"active": False, "dx": 0, "dy": 0, "scale": self.camera_motion_hud_scale()}
        dx = safe_float(motion.get("dx"), 0.0)
        dy = safe_float(motion.get("dy"), 0.0)
        if not math.isfinite(dx):
            dx = 0.0
        if not math.isfinite(dy):
            dy = 0.0
        is_active = bool(motion.get("active", False)) and math.hypot(dx, dy) >= float(self.camera_motion_threshold())
        if motion.get('homography') is not None:
            matrix = np.asarray(motion['homography'])
            if matrix.shape == (3, 3) and np.isfinite(matrix).all():
                is_active |= not np.allclose(matrix[:, :2], np.eye(3)[:, :2], atol=1e-9)
        motion["active"] = is_active
        floating = self.camera_geometry_version() == FLOAT_CAMERA
        motion["dx"] = (dx if floating else int(round(dx))) if is_active else 0
        motion["dy"] = (dy if floating else int(round(dy))) if is_active else 0
        motion["scale"] = self.camera_motion_hud_scale()
        keyframes = self._camera_key_frames if self.camera_motion_keyframes else []
        if keyframes:
            position = bisect_right(keyframes, frame_id)
            if position == 0:
                motion["keyframe_label"] = "Before Key 1"
            elif frame_id > keyframes[-1]:
                motion["keyframe_label"] = f"After Key {len(keyframes)}"
            elif keyframes[position - 1] == frame_id:
                motion["keyframe_label"] = f"Key {position}"
            else:
                motion["keyframe_label"] = f"Key {position} - {position + 1}"
        return motion

    def camera_enabled_for_display(self) -> bool:
        review = getattr(self, '_display_geometry_review', None)
        if review is not None and review.get('camera') is not None:
            return bool(review['camera'] and review['camera'].get('enabled', True))
        return bool(hasattr(self, 'camera_motion_enable_check') and self.camera_motion_enable_check.isChecked())

    def rectifiable_scale(self):
        from rendering.view_geometry import can_rectify
        if self._scale_drag_active:
            return self._scale_drag_plane
        cal = self.current_display_scale_calibration()
        if can_rectify(cal) and not self.scale_revision_stale(cal):
            return cal
        return None

    def update_view_geometry_controls(self):
        if not hasattr(self, 'canvas_rectify_check'):
            return
        fixed = self.camera_canvas_mode() == 'fixed_canvas'
        plane = self.rectifiable_scale() if fixed else None
        self.canvas_rectify_check.setEnabled(plane is not None)
        has_axis = fixed and self.origin_canvas_angle() is not None
        self.canvas_level_check.setEnabled(has_axis)
        self.canvas_rotate_check.setEnabled(fixed)
        if self.canvas_rotate_check.isChecked() and self.canvas_level_check.isChecked():
            # Older settings could contain both flags. Prefer the usable axis.
            self.set_widget_value_quietly(self.canvas_rotate_check if has_axis else self.canvas_level_check, False)
        self.canvas_angle_spin.setEnabled(fixed and self.canvas_rotate_check.isChecked())
        hints = []
        if fixed and not has_axis:
            hints.append(tr('To align, pick +X or +Y in Edit → Markers.'))
        if fixed and plane is None:
            candidate = self.current_display_scale_calibration()
            if isinstance(candidate, dict) and candidate.get('type') == 'ruler_1d':
                hints.append(tr('A 1D ruler cannot rectify a plane. Set a 2D scale.'))
            elif candidate is not None and self.scale_revision_stale(candidate):
                hints.append(tr('Review Scale after changing Camera registration.'))
            else:
                hints.append(tr('To rectify, complete a 2D scale with a valid measurement area.'))
        elif plane is not None and self.canvas_rectify_check.isChecked() and self.preview_geometry() is not None:
            hints.append(tr('View and video export use the Scale preview. Apply to keep this calibration.'))
        self.view_geometry_hint.setText(join_text(' ', hints))
        self.view_geometry_hint.setVisible(bool(hints))

    def rectified_scale(self):
        control = getattr(self, 'canvas_rectify_check', None)
        if control is not None and control.isChecked() and self.camera_canvas_mode() == 'fixed_canvas':
            return self.rectifiable_scale()
        return None

    def scale_view_reference(self, cal):
        lines = cal.get('lines', ()) if isinstance(cal, dict) else ()
        return int((lines[0].get('reference_frame') if lines else None) or self.camera_geometry_reference_frame() or 1)

    def origin_canvas_angle(self):
        # Determine the projected +X tangent in source space, before any view
        # transform. Under perspective the tangent depends on the datum.
        from core.scale_calibration import planar_calibration_matrix, pixels_to_metric, _matrix_jacobian_px_to_cm
        from core.camera_geometry import transform_points_homography

        cal = self.current_display_scale_calibration()
        if isinstance(cal, dict) and cal.get('type') in ('ruler_1d', 'scale_evidence'):
            cal = None
        reference = self.scale_view_reference(cal)
        axes = self.axis_vector(reference, cal)
        if axes is None:
            return None
        vector = axes[0]
        if self.rectified_scale() is None:
            origin = self.marker_position('origin', reference) or (0., 0.)
            if cal is not None:
                plane = planar_calibration_matrix(cal)
                if plane is not None:
                    jacobian = _matrix_jacobian_px_to_cm(plane, *origin)
                    if jacobian is None:
                        return None
                else:
                    samples = np.asarray(origin) + np.eye(2)*.01
                    jacobian = pixels_to_metric(cal, samples, origin_px=origin).T / .01
                try:
                    vector = np.linalg.solve(jacobian, vector)
                except np.linalg.LinAlgError:
                    return None
            if self.camera_enabled_for_display():
                inverse = inverse_camera_matrices([self.camera_motion_matrix_for_frame(reference)], strict=True)[0]
                pair = transform_points_homography([origin, origin+vector], inverse)
                vector = pair[1]-pair[0]
        if not np.isfinite(vector).all() or np.linalg.norm(vector) < 1e-9:
            return None
        return -math.degrees(math.atan2(vector[1], vector[0]))

    def canvas_rotation(self):
        if (hasattr(self, 'canvas_level_check') and self.canvas_level_check.isChecked()
                and self.camera_canvas_mode() == 'fixed_canvas'):
            angle = self.origin_canvas_angle()
            if angle is not None:
                return angle
        control = getattr(self, 'canvas_rotate_check', None)
        if control is not None and control.isChecked() and self.camera_canvas_mode() == 'fixed_canvas':
            return self.canvas_angle_spin.value()
        return 0.

    def canvas_rotation_matrix(self, width, height):
        angle = math.radians(self.canvas_rotation())
        c, s = math.cos(angle), math.sin(angle)
        return np.array([[c, -s, (width*(1-c)+height*s)/2],
                         [s, c, (height*(1-c)-width*s)/2], [0., 0., 1.]])

    def camera_expanded_canvas_enabled(self) -> bool:
        if self.canvas_rotation() or self.rectified_scale() is not None:
            return True
        review = getattr(self, '_display_geometry_review', None)
        motion = None if review is None else review.get('motion')
        return bool(
            self.camera_canvas_mode() == 'fixed_canvas'
            and self.camera_enabled_for_display()
            and (motion.samples if motion is not None else self.camera_motion_keyframes or self.camera_motion_by_frame)
        )

    def camera_motion_matrix_for_frame(self, frame_id: int) -> np.ndarray:
        motion = self.camera_motion_for_frame(int(frame_id))
        if motion.get('camera_status') in {'missing_connected_reference', 'review_unresolved', 'source_fallback', 'unregistered'}:
            return np.full((3, 3), np.nan)
        raw_h = motion.get("homography")
        if raw_h is not None:
            try:
                matrix = np.asarray(raw_h, dtype=float).reshape(3, 3)
                if np.isfinite(matrix).all() and abs(float(matrix[2, 2])) > 1.0e-9:
                    return matrix / float(matrix[2, 2])
            except Exception:
                pass
        if not bool(motion.get("active", False)):
            return np.eye(3, dtype=float)
        dx = safe_float(motion.get("dx"), 0.0)
        dy = safe_float(motion.get("dy"), 0.0)
        return np.array([[1.0, 0.0, float(dx)], [0.0, 1.0, float(dy)], [0.0, 0.0, 1.0]], dtype=float)

    def camera_canvas_signature(self) -> tuple[Any, ...]:
        legacy_motion = None if self.camera_motion_keyframes else (
            id(self.camera_motion_by_frame), len(self.camera_motion_by_frame))
        size = (self.session.annotation_view_size() if self.session.video_path is None else
                (max(1, int(self.session.width or 1)), max(1, int(self.session.height or 1))))
        review = getattr(self, '_display_geometry_review', None)
        motion = None if review is None else review.get('motion')
        plane = self.rectified_scale()
        if plane is not None and not self._scale_drag_active and self.preview_geometry() is None:
            # Normalizing the saved JSON can allocate a different object at every frame.
            plane = self.session.scale_calibration
        return (
            max(1, int(self.session.max_frame or 1)),
            *size,
            self.camera_interpolator_signature(),
            legacy_motion,
            self.canvas_rotation(), self.camera_enabled_for_display(),
            id(plane) if plane is not None else None,
            motion,
        )

    def _cancel_rectification(self, frame_id, include_inactive):
        with QSignalBlocker(self.canvas_rectify_check):
            self.canvas_rectify_check.setChecked(False)
        self.statusBar().showMessage(tr('Cannot rectify the view safely. Check the Scale domain and Camera reference.'), 6000)
        return self.camera_canvas_geometry(frame_id=frame_id, include_inactive=include_inactive)

    def camera_canvas_geometry(self, *, frame_id: int | None = None, include_inactive=False) -> dict[str, Any] | None:
        if not include_inactive and not self.camera_expanded_canvas_enabled():
            return None
        signature = self.camera_canvas_signature()
        cached = getattr(self, "_camera_canvas_cache", None)
        if cached and cached["signature"] == signature:
            return cached
        max_frame, width, height = signature[:3]
        cal = self.rectified_scale()
        if cal is None and frame_id is not None and (getattr(self, "_camera_anchor_drag_state", None) is not None
                or getattr(getattr(self, "tracking_controller", None), "camera_anchor", None) is not None):
            return self.preview_camera_canvas_geometry(frame_id, signature, cached)
        frames = range(1, max_frame + 1)
        samples = []
        if self.camera_motion_keyframes:
            self.compile_camera_motion_interpolator()
            samples = [(keys, points) for keys, points in self._camera_anchor_samples_cache if keys]
        preview_motion = signature[-1]
        if (self.canvas_rotation() or cal is not None) and not self.camera_enabled_for_display():
            inverses = np.repeat(np.eye(3)[None], max_frame, axis=0)
        elif preview_motion is not None:
            inverses = inverse_camera_matrices(preview_motion.matrices(frames), strict=True)
        elif len(samples) == 1 and self.camera_review_options() is None:
            keys, points = samples[0]
            positions = interpolate_camera_points(frames, keys, points, floating=self.camera_geometry_version() == FLOAT_CAMERA)
            inverses = translation_matrices(np.asarray(points[0]) - positions)
        else:
            transforms = [self.camera_motion_matrix_for_frame(frame) for frame in frames]
            inverses = inverse_camera_matrices(transforms, strict=True)
        valid = projection_domain_mask(inverses, [[0, 0], [width, 0], [width, height], [0, height]])
        fallback = {frame for frame, ok in zip(frames, valid) if not ok}
        inverses[~valid] = np.eye(3)
        rotation = self.canvas_rotation_matrix(width, height)
        local = isinstance(cal, dict) and cal.get('type') == 'local_field'
        if cal is not None:
            from rendering.view_geometry import plane_matrix
            reference = self.scale_view_reference(cal)
            if reference not in frames or reference in fallback:
                return self._cancel_rectification(frame_id, include_inactive)
            if not local:
                rotation = rotation @ plane_matrix(cal) @ np.linalg.inv(inverses[reference-1])
        if self.canvas_rotation() or cal is not None:
            inverses = rotation @ inverses
        try:
            min_x, min_y, max_x, max_y = expanded_motion_bounds(inverses, width, height,
                                                               include_reference=cal is None or local,
                                                               max_pixels=max(64 * 1024 * 1024, width * height))
        except ValueError as exc:
            if cal is not None:
                return self._cancel_rectification(frame_id, include_inactive)
            self.statusBar().showMessage(str(exc), 5000)
            min_x, min_y, max_x, max_y = 0, 0, width, height
        offset = np.array([[1.0, 0.0, -min_x], [0.0, 1.0, -min_y], [0.0, 0.0, 1.0]], dtype=float)
        result = {
            "signature": signature,
            "width": max(width, max_x - min_x),
            "height": max(height, max_y - min_y),
            "offset": (float(-min_x), float(-min_y)),
            "reference_to_canvas": offset @ rotation,
            "matrices": dict(zip(frames, offset @ inverses)),
            "source_fallback_frames": sorted(fallback),
        }
        if local:
            from rendering.view_geometry import local_view
            try:
                result['local_view'] = local_view(cal, result['matrices'][reference],
                                                  (result['width'], result['height']), self.canvas_rotation())
            except ValueError:
                return self._cancel_rectification(frame_id, include_inactive)
        self._camera_canvas_cache = result
        return result

    def preview_camera_canvas_geometry(self, frame_id, signature, committed):
        """Grow the live canvas as needed; recompute full bounds only on commit."""
        preview = getattr(self, "_camera_canvas_preview", None)
        if preview and preview["signature"] == signature and frame_id in preview["matrices"]:
            return preview
        _, width, height = signature[:3]
        rotation = self.canvas_rotation_matrix(width, height)
        inverse = rotation @ inverse_camera_matrices([self.camera_motion_matrix_for_frame(frame_id)], strict=True)
        try:
            min_x, min_y, max_x, max_y = expanded_motion_bounds(inverse, width, height,
                                                               max_pixels=max(64 * 1024 * 1024, width * height))
        except ValueError as exc:
            self.statusBar().showMessage(str(exc), 5000)
            return None
        previous = preview or committed
        if previous and previous["signature"][:3] == signature[:3]:
            x, y = map(int, previous["offset"])
            min_x, min_y = min(min_x, -x), min(min_y, -y)
            max_x, max_y = max(max_x, previous["width"]-x), max(max_y, previous["height"]-y)
        if ((max_x - min_x) * (max_y - min_y) > max(64 * 1024 * 1024, width * height)
                or max(max_x - min_x, max_y - min_y) > max(32768, width, height)):
            self.statusBar().showMessage(tr('Expanded Camera preview exceeds the pixel budget.'), 5000)
            return None
        offset = translation_matrices([(-min_x, -min_y)])[0]
        preview = {
            "signature": signature, "width": max_x - min_x, "height": max_y - min_y,
            "offset": (float(-min_x), float(-min_y)),
            "reference_to_canvas": offset @ rotation,
            "matrices": {frame_id: offset @ inverse[0]},
        }
        self._camera_canvas_preview = preview
        return preview

    def camera_canvas_transform_point(self, matrix: np.ndarray, x: Any, y: Any) -> tuple[float, float] | None:
        xf = safe_float(x, math.nan)
        yf = safe_float(y, math.nan)
        if not math.isfinite(xf) or not math.isfinite(yf):
            return None
        vec = matrix @ np.array([xf, yf, 1.0], dtype=float)
        if not np.isfinite(vec).all() or abs(float(vec[2])) <= 1.0e-9:
            return None
        return float(vec[0] / vec[2]), float(vec[1] / vec[2])

    def camera_canvas_transform_box(self, item: dict[str, Any], matrix: np.ndarray) -> dict[str, Any]:
        out = dict(item)
        x = safe_float(out.get("x"), math.nan)
        y = safe_float(out.get("y"), math.nan)
        w = safe_float(out.get("w"), math.nan)
        h = safe_float(out.get("h"), math.nan)
        point = self.camera_canvas_transform_point(matrix, x, y)
        if point is None:
            return dict(out, x=math.nan, y=math.nan, projected_center_px=None)
        out['projected_center_px'] = point
        if math.isfinite(x) and math.isfinite(y) and math.isfinite(w) and math.isfinite(h) and w > 0 and h > 0:
            corners = [(x - w / 2, y - h / 2), (x + w / 2, y - h / 2),
                       (x + w / 2, y + h / 2), (x - w / 2, y + h / 2)]
            if not projection_domain_mask([matrix], corners)[0]:
                return dict(out, x=math.nan, y=math.nan)
            pixels = transform_points_homography(corners, matrix)
            if matrix[0, 1] or matrix[1, 0] or matrix[2, 0] or matrix[2, 1]:
                out['projected_corners_px'] = pixels.tolist()
            left, top = pixels.min(axis=0)
            right, bottom = pixels.max(axis=0)
            return dict(out, x=(left + right) / 2, y=(top + bottom) / 2, w=right - left, h=bottom - top)
        out["x"], out["y"] = point
        return out

    def camera_hive_uses_canvas_coordinates(self) -> bool:
        return bool(
            hasattr(self, "camera_motion_enable_check")
            and self.camera_motion_enable_check.isChecked()
            and self.camera_expanded_canvas_enabled()
            and (self.camera_motion_keyframes or self.camera_motion_by_frame)
        )

    def camera_canvas_matrix_for_frame(self, frame_id: int | None = None) -> np.ndarray | None:
        frame = int(frame_id if frame_id is not None else self.current_frame)
        info = self.camera_canvas_geometry(frame_id=frame, include_inactive=True)
        if info is None:
            return None
        matrix = info["matrices"].get(frame)
        return matrix if matrix is not None else np.eye(3, dtype=float)

    def camera_reference_matrix(self, reference_frame, frame_id=None, *, expanded=None):
        frame = int(self.current_frame if frame_id is None else frame_id)
        reference = int(reference_frame or 1)
        expanded = self.camera_expanded_canvas_enabled() if expanded is None else expanded
        if not self.camera_enabled_for_display():
            if expanded and (self.canvas_rotation() or self.rectified_scale() is not None):
                canvas = self.camera_canvas_geometry(frame_id=frame)
                return canvas['reference_to_canvas'] if canvas else np.eye(3)
            return np.eye(3)
        canvas = self.camera_canvas_geometry(frame_id=frame, include_inactive=True) if expanded else None
        # A source-to-source registration can itself be needed to validate Scale.
        # Do not ask for a rectified canvas while resolving that registration.
        motion = (getattr(self, '_display_geometry_review', None) or {}).get('motion')
        key = (self.camera_interpolator_signature(), reference, frame, bool(expanded),
               canvas.get('signature', id(canvas)) if canvas is not None else
               (id(self.camera_motion_by_frame), len(self.camera_motion_by_frame), motion),
               canvas['offset'] if canvas is not None else None)
        cached = getattr(self, '_camera_reference_matrix_cache', None)
        if cached is not None and cached[0] == key:
            return cached[1]
        if canvas and any(k in canvas.get('source_fallback_frames', ()) for k in (reference, frame)):
            return np.full((3, 3), np.nan)
        matrix = canvas['matrices'].get(reference) if canvas is not None else None
        if matrix is None:
            to_reference = inverse_camera_matrices([self.camera_motion_matrix_for_frame(reference)], strict=True)[0]
            # The preview canvas may have a warp only for the displayed frame.
            to_display = (canvas['reference_to_canvas'] if canvas is not None
                          else self.camera_motion_matrix_for_frame(frame))
            matrix = to_display @ to_reference
        self._camera_reference_matrix_cache = (key, matrix)
        return matrix

    def source_point_to_camera_canvas(self, x: float, y: float, frame_id: int | None = None) -> tuple[float, float] | None:
        matrix = self.camera_canvas_matrix_for_frame(frame_id)
        if matrix is None:
            return None
        return self.camera_canvas_transform_point(matrix, float(x), float(y))

    def camera_canvas_point_to_source(self, x: float, y: float, frame_id: int | None = None) -> tuple[float, float] | None:
        matrix = self.camera_canvas_matrix_for_frame(frame_id)
        if matrix is None:
            return None
        try:
            inverse = np.linalg.inv(matrix)
        except Exception:
            return None
        return self.camera_canvas_transform_point(inverse, float(x), float(y))

    def transform_overlay_to_camera_canvas(
        self,
        frame: np.ndarray | None,
        frame_id: int,
        overlay_items: list[dict[str, Any]],
        trails: list[dict[str, Any]],
        manual_points: list[dict[str, Any]],
        camera_marker: Any,
        *,
        warp_frame: bool = True,
        trails_in_reference: bool = False,
        video_info: dict | None = None,
    ) -> tuple[np.ndarray | None, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], Any, dict[str, Any], np.ndarray | None]:
        video_info = dict(self.session.video_info() if video_info is None else video_info)
        info = self.camera_canvas_geometry(frame_id=int(frame_id))
        if info is None:
            if trails_in_reference and trails:
                matrix = self.camera_motion_matrix_for_frame(frame_id)
                trails = transform_trail_polylines(trails, matrix) if np.isfinite(matrix).all() else []
            return frame, overlay_items, trails, manual_points, camera_marker, video_info, None
        matrix = np.asarray(info["matrices"].get(int(frame_id), np.eye(3, dtype=float)), dtype=float)
        canvas_size = (int(info["width"]), int(info["height"]))
        out_frame = frame
        if frame is not None and warp_frame:
            out_frame = self.warp_camera_canvas_frame(frame, matrix, canvas_size)
        mapped_items = [self.camera_canvas_transform_box(item, matrix) for item in overlay_items]
        trail_matrix = info["reference_to_canvas"] if trails_in_reference and trails else matrix
        if trails_in_reference and frame_id in info.get('source_fallback_frames', ()):
            trails = []
        mapped_trails = transform_trail_polylines(trails, trail_matrix)
        mapped_manual: list[dict[str, Any]] = []
        for point_row in manual_points:
            mapped = dict(point_row)
            point = self.camera_canvas_transform_point(matrix, mapped.get("x"), mapped.get("y"))
            if point is not None:
                mapped["x"], mapped["y"] = point
                mapped_manual.append(mapped)
        def map_marker(marker: Any) -> Any:
            if isinstance(marker, list):
                return [map_marker(item) for item in marker]
            if not isinstance(marker, dict):
                return marker
            mapped = dict(marker)
            point = self.camera_canvas_transform_point(matrix, mapped.get("x"), mapped.get("y"))
            if point is not None:
                mapped["x"], mapped["y"] = point
            return mapped
        mapped_marker = map_marker(camera_marker)
        video_info["width"] = int(info["width"])
        video_info["height"] = int(info["height"])
        video_info["source_width"], video_info["source_height"] = self.session.annotation_view_size()
        return out_frame, mapped_items, mapped_trails, mapped_manual, mapped_marker, video_info, matrix

    def camera_marker_for_frame(self, frame_id: int) -> list[dict[str, Any]]:
        if int(frame_id) in self.camera_motion_keyframes:
            slots = self.camera_point_slots(
                self.camera_motion_keyframes[int(frame_id)]
            )[:self.camera_anchor_count]
        else:
            slots = self.interpolated_camera_anchor_slots(int(frame_id)) or []
        if not any(point is not None for point in slots):
            return []
        colors = self.camera_anchor_colors()
        markers = []
        for idx, point in enumerate(slots):
            if point is None:
                continue
            x, y = point
            markers.append({
                "x": int(x),
                "y": int(y),
                "index": idx,
                "label": self.camera_anchor_name(idx),
                "color": colors[idx % len(colors)],
            })
        return markers

    def sync_camera_column_widths(self, _column, _old, width):
        table = self.camera_motion_table
        header = table.horizontalHeader()
        with QSignalBlocker(header):
            header.setDefaultSectionSize(width)
            for column in range(table.columnCount()):
                header.resizeSection(column, width)

    def update_camera_motion_table(self) -> None:
        if not hasattr(self, "camera_motion_table"):
            return
        self._updating_camera_motion_table = True
        try:
            frames = sorted(int(k) for k in self.camera_motion_keyframes)
            names = self.camera_anchor_labels()
            row_labels = [label for name in names for label in (name, f"Δ {name}")]
            self._camera_table_frames = frames
            self._camera_table_bold_column = -1
            self.camera_motion_table.clear()
            self.camera_motion_table.setRowCount(len(row_labels))
            self.camera_motion_table.setColumnCount(len(frames))
            self.camera_motion_table.setVerticalHeaderLabels(row_labels)
            for row in range(len(row_labels)):
                if row // 2 >= self.camera_anchor_count:
                    item = self.camera_motion_table.verticalHeaderItem(row)
                    item.setForeground(self.camera_motion_table.palette().brush(
                        self.camera_motion_table.palette().ColorGroup.Disabled,
                        self.camera_motion_table.palette().ColorRole.WindowText))
            for column in range(len(frames)):
                self.write_camera_motion_table_column(frames, column)
            header = self.camera_motion_table.horizontalHeader()
            with QSignalBlocker(header):
                for column in range(self.camera_motion_table.columnCount()):
                    header.resizeSection(column, header.defaultSectionSize())
            restore_callback = getattr(self.camera_motion_table, "_review_restore_widths_callback", None)
            if callable(restore_callback):
                QTimer.singleShot(0, restore_callback)
        finally:
            self._updating_camera_motion_table = False
        self.sync_camera_motion_table_current_key(center=self.camera_page_active())
        self.camera_motion_clear_all_btn.setEnabled(bool(frames or self.camera_motion_by_frame))
        # sync_camera_motion_table_current_key already updates the actual
        # resolution. Do not overwrite it with the requested model or first key.

    def write_camera_motion_table_column(self, frames: list[int], column: int) -> None:
        table = self.camera_motion_table
        frame = frames[column]
        points = self.camera_point_slots(self.camera_motion_keyframes[frame])
        previous = self.camera_point_slots(self.camera_motion_keyframes[frames[column - 1]]) if column else []
        count = sum(point is not None for point in points[:self.camera_anchor_count])
        header = table.horizontalHeaderItem(column)
        if header is None:
            header = QTableWidgetItem()
            table.setHorizontalHeaderItem(column, header)
        header.setText(f"Key {column + 1} [{frame}] ({count})")
        for anchor in range(table.rowCount() // 2):
            point = points[anchor] if anchor < len(points) else None
            before = previous[anchor] if anchor < len(previous) else None
            delta = ((point[0] - before[0], point[1] - before[1]) if point is not None and before is not None
                     else (0, 0) if point is not None and column == 0 else None)
            for offset, (kind, value) in enumerate((("anchor", point), ("delta", delta))):
                row = 2 * anchor + offset
                item = table.item(row, column)
                if item is None:
                    item = QTableWidgetItem()
                    table.setItem(row, column, item)
                item.setText("" if value is None else f"{round(value[0])}, {round(value[1])}")
                item.setToolTip("" if value is None else f"{value[0]:.9g}, {value[1]:.9g}")
                item.setData(Qt.ItemDataRole.UserRole, {"frame": frame, "kind": kind, "anchor": anchor, "value": value})
                apply_table_item_alignment(item, f"{kind} {anchor + 1}")
                if kind == "anchor":
                    item.setData(TABLE_ANCHOR_ROW_ROLE, True)
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsEditable
                item.setFlags(item.flags() & ~flags if anchor >= self.camera_anchor_count else item.flags() | flags)

    def update_camera_motion_table_columns(self, changed_frames: set[int]) -> None:
        """Refresh changed keyframes and their next columns' deltas."""
        if not hasattr(self, "camera_motion_table"):
            return
        table = self.camera_motion_table
        frames = sorted(int(frame) for frame in self.camera_motion_keyframes)
        if frames != self._camera_table_frames or table.rowCount() != 2 * len(self.camera_anchor_labels()):
            self.update_camera_motion_table()
            return
        columns = set()
        for frame in changed_frames:
            col = bisect_left(frames, int(frame))
            if col < len(frames) and frames[col] == int(frame):
                columns.update(range(col, min(col + 2, len(frames))))
        self._updating_camera_motion_table = True
        try:
            with QSignalBlocker(table):
                for column in sorted(columns):
                    self.write_camera_motion_table_column(frames, column)
        finally:
            self._updating_camera_motion_table = False
        self.sync_camera_motion_table_current_key(center=False)

    def center_camera_motion_column(self, column: int) -> None:
        table = self.camera_motion_table
        header = table.horizontalHeader()
        center = header.sectionPosition(column) + header.sectionSize(column) // 2
        table.horizontalScrollBar().setValue(center - table.viewport().width() // 2)

    def clear_camera_anchor_row_selection(self) -> None:
        self._camera_selected_anchor_row = None

    def camera_motion_table_anchor_clicked(self, row: int) -> None:
        if row % 2:
            return
        table = self.camera_motion_table
        if getattr(self.tracking_controller, "camera_anchor", None) is not None:
            return
        table.setFocus()
        table.selectRow(row)
        self._camera_selected_anchor_row = row // 2
        center = table.rowViewportPosition(row) + table.rowHeight(row) // 2
        bar = table.verticalScrollBar()
        bar.setValue(center + bar.value() - table.viewport().height() // 2)
        if row // 2 < self.camera_anchor_count:
            self.select_camera_anchor(row // 2, refresh=True)

    def camera_motion_table_clicked(self, row: int, col: int) -> None:
        if 0 <= col < len(self._camera_table_frames):
            self.clear_camera_anchor_row_selection()
            self.center_camera_motion_column(col)
            self.sync_video_to_frame(self._camera_table_frames[col], update_panels=True)

    def camera_page_active(self) -> bool:
        tabs = getattr(self, 'calibrate_tab_widget', None)
        return tabs is not None and self.command_mode_tabs.currentWidget() is tabs and tabs.currentWidget() is self.camera_tab_widget

    def sync_camera_motion_table_current_key(self, *, center: bool = False) -> None:
        if not hasattr(self, "camera_motion_table"):
            return
        self.update_camera_auto_model()
        table = self.camera_motion_table
        frames = self._camera_table_frames
        frame = int(self.current_frame)
        pos = bisect_left(frames, frame)
        current_col = pos if pos < len(frames) and frames[pos] == frame else -1
        previous_col = self._camera_table_bold_column
        if current_col != previous_col:
            signals_were_blocked = table.blockSignals(True)
            try:
                for col in (previous_col, current_col):
                    if col < 0:
                        continue
                    for row in range(table.rowCount()):
                        item = table.item(row, col)
                        if item is not None:
                            font = item.font()
                            font.setBold(col == current_col)
                            item.setFont(font)
            finally:
                table.blockSignals(signals_were_blocked)
            self._camera_table_bold_column = current_col
        if center and current_col >= 0:
            self.center_camera_motion_column(current_col)

    def camera_motion_table_header_clicked(self, col: int) -> None:
        if 0 <= col < len(self._camera_table_frames):
            self.clear_camera_anchor_row_selection()
            self.camera_motion_table.selectColumn(col)
            self.center_camera_motion_column(col)
            self.sync_video_to_frame(self._camera_table_frames[col], update_panels=True)

    def edit_camera_keyframe_number(self, column: int) -> None:
        if self.annotation_commit_busy() or not 0 <= column < len(self._camera_table_frames):
            return
        frame = self._camera_table_frames[column]
        number, accepted = QInputDialog.getInt(self, tr("Camera motion"), tr("Keyframe number"), frame,
                                                1, max(frame, self.session.max_frame))
        if accepted:
            self.move_camera_keyframe(frame, number)

    def move_camera_keyframe(self, frame, number):
        if (self.annotation_commit_busy() or frame not in self.camera_motion_keyframes
                or number in self.camera_motion_keyframes or not 1 <= number <= max(frame, self.session.max_frame)):
            return False
        self.push_camera_undo()
        self.camera_motion_keyframes[number] = self.camera_motion_keyframes.pop(frame)
        self.add_history_event("camera_keyframe", f"Move camera keyframe {frame} to {number}", frames=str(number), kind="camera")
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera keyframe moved")
        return True

    def camera_motion_table_item_changed(self, item: QTableWidgetItem) -> None:
        if getattr(self, "_updating_camera_motion_table", False):
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(data, dict):
            return
        old_frame = safe_int(data.get("frame"), None)
        if old_frame is None or old_frame not in self.camera_motion_keyframes:
            self.update_camera_motion_table()
            return
        kind = str(data.get("kind") or "")
        anchor_idx = safe_int(data.get("anchor"), 0) or 0
        points = self.camera_point_slots(self.camera_motion_keyframes.get(old_frame))
        if kind in {"anchor", "delta"} and anchor_idx < self.camera_anchor_count:
            pair = self.parse_camera_pair(item.text())
            if pair is None:
                self.update_camera_motion_table()
                return
            original = data.get('value')
            if original is not None:
                pair = tuple(old if round(old) == new else new for old, new in zip(original, pair))
                if tuple(original) == pair:
                    self.update_camera_motion_table()
                    return
            if kind == "delta":
                frames = sorted(int(k) for k in self.camera_motion_keyframes)
                try:
                    frame_pos = frames.index(int(old_frame))
                except ValueError:
                    frame_pos = -1
                if frame_pos > 0:
                    base_points = self.camera_point_slots(self.camera_motion_keyframes.get(frames[frame_pos - 1]))
                else:
                    base_points = points
                if (
                    not base_points
                    or anchor_idx >= len(base_points)
                    or base_points[anchor_idx] is None
                ):
                    self.update_camera_motion_table()
                    return
                pair = self.camera_geometry_point(base_points[anchor_idx][0] + pair[0], base_points[anchor_idx][1] + pair[1])
            while len(points) <= anchor_idx:
                points.append(None)
            if kind == "anchor" or points[anchor_idx] is not None:
                self.push_camera_undo()
                self.add_history_event("camera_table", f"Edit camera table {kind}",
                                       ids=self.camera_anchor_name(anchor_idx), frames=str(old_frame), kind="camera")
                points[anchor_idx] = self.camera_geometry_point(*pair)
                self.camera_motion_keyframes[old_frame] = points
            else:
                self.update_camera_motion_table()
                return
        self.recompute_camera_motion_from_keyframes(refresh=True)
        self.mark_camera_motion_modified("Camera table changed")

    def auto_prefill_camera_motion_from_video(self) -> None:
        if hasattr(self, "camera_motion_enable_check") and not self.camera_motion_enable_check.isChecked():
            QMessageBox.information(self, tr("Camera disabled"), tr("Enable camera compensation before estimating motion."))
            return
        if self.session.video_path is None:
            QMessageBox.information(self, tr("No video"), tr("Open a video before estimating camera motion."))
            return
        if not self.confirm_camera_edit(tr("Estimate camera motion from this video and replace the current anchors?")):
            return
        cap = OrdinalVideoCapture(str(self.session.video_path))
        if not cap.isOpened():
            QMessageBox.warning(self, tr("Video open failed"), tr('Could not open:\n{v0}', v0=(self.session.video_path)))
            return
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or self.session.max_frame or 1)
        progress = QProgressDialog("Estimating translational camera motion...", "Cancel", 0, max(1, total), self)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(200)
        threshold = max(1, self.camera_motion_threshold())
        self.begin_loading("Estimating camera motion...")
        prev_gray = None
        cumulative_dx = 0.0
        cumulative_dy = 0.0
        last_key_dx = 0.0
        last_key_dy = 0.0
        base_points: list[tuple[int, int]] | None = None
        keyframes: dict[int, list[tuple[int, int]]] = {}
        try:
            frame_id = 0
            while True:
                ok, frame = cap.read()
                if not ok:
                    break
                frame_id += 1
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                h, w = gray.shape[:2]
                if base_points is None:
                    base_points = self.default_camera_anchor_points()
                    keyframes[1] = list(base_points)
                target_w = 480
                if w > target_w:
                    target_h = max(1, int(round(h * target_w / w)))
                    small = cv2.resize(gray, (target_w, target_h), interpolation=cv2.INTER_AREA)
                    scale_x = w / float(target_w)
                    scale_y = h / float(target_h)
                else:
                    small = gray
                    scale_x = scale_y = 1.0
                blur = cv2.GaussianBlur(small, (0, 0), 1.2)
                if prev_gray is not None:
                    shift_xy, _response = cv2.phaseCorrelate(np.float32(prev_gray), np.float32(blur))
                    cumulative_dx += float(shift_xy[0] * scale_x)
                    cumulative_dy += float(shift_xy[1] * scale_y)
                    if math.hypot(cumulative_dx - last_key_dx, cumulative_dy - last_key_dy) >= threshold:
                        shifted = [self.camera_geometry_point(x + cumulative_dx, y + cumulative_dy) for x, y in (base_points or self.default_camera_anchor_points())]
                        keyframes[frame_id] = self.normalise_camera_points(shifted)
                        last_key_dx = cumulative_dx
                        last_key_dy = cumulative_dy
                prev_gray = blur
                if frame_id % 10 == 0:
                    progress.setValue(min(frame_id, total))
                    QApplication.processEvents()
                    if progress.wasCanceled():
                        return
            if frame_id > 1 and base_points is not None and (frame_id not in keyframes) and math.hypot(cumulative_dx, cumulative_dy) >= threshold:
                shifted = [self.camera_geometry_point(x + cumulative_dx, y + cumulative_dy) for x, y in base_points]
                keyframes[frame_id] = self.normalise_camera_points(shifted)
            progress.setValue(total)
            if keyframes:
                self.push_camera_undo()
                self.add_history_event("camera_estimate", f"Estimate {len(keyframes)} camera keyframes", ids=", ".join(self.camera_anchor_labels()[:self.camera_anchor_count]), frames=ranges_to_text(contiguous_ranges(sorted(int(value) for value in keyframes))), kind="camera")
            for frame, points in self.camera_motion_keyframes.items():
                inactive = points[self.camera_anchor_count:]
                if any(point is not None for point in inactive):
                    active = keyframes.get(frame, [])
                    keyframes[frame] = active + [None] * (self.camera_anchor_count - len(active)) + inactive
            self.camera_motion_keyframes = keyframes
            self.recompute_camera_motion_from_keyframes(refresh=True)
            self.mark_camera_motion_modified("Estimated camera keyframes")
            self.statusBar().showMessage(tr('Estimated {v0} camera keyframe(s). Save annotations to keep them.', v0=(len(keyframes))))
        finally:
            cap.release()
            self.end_loading()

    @staticmethod
    def camera_csv_column_names(df: pd.DataFrame) -> list[str]:
        return [
            str(col)
            for col in df.columns
            if str(col).startswith("camera_motion_") or str(col).startswith("camera_anchor")
        ]

    def remove_camera_motion_columns_from_session(self) -> None:
        for name in ("working_df", "base_df"):
            frame_df = getattr(self.session, name, None)
            if frame_df is None:
                continue
            columns = self.camera_csv_column_names(frame_df)
            if columns:
                setattr(self.session, name, frame_df.drop(columns=columns))
        self.session.original_columns = [
            col
            for col in self.session.original_columns
            if not str(col).startswith("camera_motion_") and not str(col).startswith("camera_anchor")
        ]

    def compact_camera_state(self) -> dict[str, Any]:
        camera_enabled = bool(
            hasattr(self, "camera_motion_enable_check")
            and self.camera_motion_enable_check.isChecked()
        )
        compact_keyframes: dict[str, list[list[int] | None]] = {}
        for frame, points in sorted(self.camera_motion_keyframes.items()):
            slots = self.camera_point_slots(points)[:8]
            while slots and slots[-1] is None:
                slots.pop()
            compact_keyframes[str(int(frame))] = [
                None
                if point is None
                else list(self.camera_geometry_point(*point))
                for point in slots
            ]
        payload = {
            "enabled": camera_enabled,
            "anchor_count": int(self.camera_anchor_count),
            "anchor_names": list(self.camera_anchor_labels()),
            "model": self.camera_motion_model_name(),
            "threshold": self.camera_motion_threshold(),
            "hud_scale": self.camera_motion_hud_scale(),
            "keyframes": compact_keyframes,
        }
        if self.camera_geometry_version() != INTEGER_CAMERA:
            payload['geometry_engine_version'] = self.camera_geometry_version()
        review = self.camera_review_options()
        if review is not None:
            payload['review'] = review
            if review['policy'] in KEYFRAME_REVIEW_POLICIES:
                timeline = review['timeline']
                times, fps = timeline['pts_us'], timeline['fps']
                frames = sorted(map(int, compact_keyframes))
                if (reference := self.camera_geometry_reference_frame()) is not None:
                    payload['geometry_reference_frame'] = reference
                payload['keyframe_pts'] = {str(k): (times[k-1] if 1 <= k <= len(times) else
                    round((k-1)*1e6/fps) if not times and fps else None) for k in frames}
        return payload

    def camera_save_payload(self) -> dict[str, Any]:
        """Capture compact Camera state; the save worker expands frame motion."""
        if self.camera_motion_keyframes:
            self.compile_camera_motion_interpolator()
        compact_payload = self.compact_camera_state()
        # Reuse an unchanged persisted final solution. The worker validates the
        # complete checksum and frame domain before deciding whether to solve.
        from core.camera_geometry import camera_geometry_fingerprint
        stored = ((getattr(self.session, 'store_metadata', {}) or {}).get('camera_anchor_keyframes')
                  or (getattr(self.session, 'metadata', {}) or {}).get('camera_anchor_keyframes') or {})
        solution = stored.get('resolved_motion') if isinstance(stored, dict) else None
        if isinstance(solution, dict) and solution.get('input_fingerprint') == camera_geometry_fingerprint(compact_payload):
            compact_payload['resolved_motion'] = copy.deepcopy(solution)
        keyframes_text = json.dumps(
            compact_payload,
            ensure_ascii=True,
            separators=(",", ":"),
        )
        return {
            # This flag controls whether per-frame dx/dy columns are emitted.
            "enabled": bool(self.camera_motion_keyframes),
            "camera_enabled": compact_payload["enabled"],
            "model": compact_payload["model"],
            "threshold": compact_payload["threshold"],
            "geometry_engine_version": self.camera_geometry_version(),
            "review": compact_payload.get('review'),
            "geometry_reference_frame": compact_payload.get('geometry_reference_frame'),
            "motion_by_frame": {},
            "anchor_count": int(self.camera_anchor_count),
            "keyframes": {
                int(frame): [
                    None
                    if point is None
                    else self.camera_geometry_point(*point)
                    for point in self.camera_point_slots(points)[:8]
                ]
                for frame, points in self.camera_motion_keyframes.items()
            },
            "keyframes_text": keyframes_text,
        }

    def sync_camera_motion_columns_for_save(self) -> None:
        self._track_table_refresh_key = None
        if self.camera_motion_keyframes:
            self.recompute_camera_motion_from_keyframes(refresh=False)
        if self.camera_motion_keyframes:
            self._apply_camera_motion_columns_to_csv_impl(refresh=False)
        else:
            self.remove_camera_motion_columns_from_session()
            payload = self.camera_save_payload()
            if self.session.working_df is not None and not self.session.working_df.empty:
                self.session.working_df["camera_anchor_keyframes"] = ""
                self.session.working_df.at[
                    self.session.working_df.index[0], "camera_anchor_keyframes"
                ] = str(payload.get("keyframes_text", ""))
                if "camera_anchor_keyframes" not in self.session.original_columns:
                    self.session.original_columns.append("camera_anchor_keyframes")

    def _apply_camera_motion_columns_to_csv_impl(self, *, refresh: bool = True) -> None:

        compact_payload = self.compact_camera_state()
        compact_keyframes = compact_payload["keyframes"]
        compact_keyframes_text = json.dumps(compact_payload, ensure_ascii=True, separators=(",", ":"))

        def frame_motion(frame_value: Any) -> dict[str, Any]:
            frame = safe_int(frame_value, None)
            if frame is None:
                return {"active": False, "dx": 0, "dy": 0, "model": "none", "homography": np.eye(3, dtype=float).tolist()}
            if self.camera_geometry_version() == FLOAT_CAMERA:
                matrix = self.camera_motion_matrix_for_frame(frame)
                return dict(dx=matrix[0, 2], dy=matrix[1, 2])
            motion = dict(self.camera_motion_by_frame.get(int(frame), {}))
            if not motion:
                motion = self.camera_motion_for_frame(int(frame))
            dx = int(round(safe_float(motion.get("dx"), 0.0)))
            dy = int(round(safe_float(motion.get("dy"), 0.0)))
            if self.camera_motion_keyframes:
                current, reference = self.camera_fit_points(frame)
                if current:
                    dx, dy = np.rint(np.mean(np.asarray(current) - reference, axis=0)).astype(int)
            matrix = np.array(motion.get("homography", np.eye(3, dtype=float)), dtype=float)
            if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
                matrix = np.eye(3, dtype=float)
            return {
                "dx": dx,
                "dy": dy,
                "model": str(motion.get("model", "translation") or "translation"),
                "homography": matrix.tolist(),
            }

        def apply_to(df: pd.DataFrame) -> pd.DataFrame:
            out = df.copy()
            stale_columns = self.camera_csv_column_names(out)
            if stale_columns:
                out = out.drop(columns=stale_columns)
            frames = pd.to_numeric(out.get("frame"), errors="coerce").round().astype("Int64")
            unique_frames = sorted(
                {int(value) for value in frames.dropna().astype(int).tolist()}
            )
            motion_by_frame = {
                frame: frame_motion(frame)
                for frame in unique_frames
            }
            for axis in ('dx', 'dy'):
                values = frames.map({frame: motion[axis] for frame, motion in motion_by_frame.items()})
                out['camera_motion_' + axis] = (values.astype(float) if self.camera_geometry_version() == FLOAT_CAMERA
                                                else values.fillna(0).astype(int))
            if compact_keyframes:
                out["camera_anchor_keyframes"] = ""
                if len(out.index) > 0:
                    out.at[out.index[0], "camera_anchor_keyframes"] = compact_keyframes_text
            return out

        self.session.working_df = apply_to(self.session.working_df)
        # base_df is the immutable edit baseline and is not exported. Updating
        # it here doubled save preparation time and made later replay semantics
        # depend on whether the user had saved once.
        self.session.original_columns = [
            col for col in self.session.original_columns
            if not str(col).startswith("camera_motion_") and not str(col).startswith("camera_anchor")
        ]
        saved_columns = ["camera_motion_dx", "camera_motion_dy"]
        if compact_keyframes:
            saved_columns.append("camera_anchor_keyframes")
        for col in saved_columns:
            if col not in self.session.original_columns:
                self.session.original_columns.append(col)
        self.session.invalidate_incremental_save()
        self.session.dirty = True
        self.update_window_title()
        if refresh:
            self.refresh_display()
            self.statusBar().showMessage(tr("Camera-motion columns written to the working CSV table."))
