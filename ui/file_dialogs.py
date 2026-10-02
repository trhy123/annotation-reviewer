from __future__ import annotations
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QDialog
from PySide6.QtWidgets import QDialogButtonBox
from PySide6.QtWidgets import QFileDialog
from PySide6.QtWidgets import QFormLayout
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QLabel
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QPushButton
from PySide6.QtWidgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from app.settings import load_overlay_worker_settings
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
import math
import os
import pandas as pd
from app.config import config_path_value
from ui.tables import TABLE_SOURCE_ROW_ROLE, apply_table_item_alignment, configure_table_headers
from ui.widgets import QComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit


class BoutSelectDialog(QDialog):
    def __init__(self, boutlist: pd.DataFrame, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Select bout")
        self.resize(1100, 620)
        self.boutlist = boutlist.reset_index(drop=True)
        self.selected_index: int | None = None
        layout = QVBoxLayout(self)
        self.table = QTableWidget()
        cols = list(self.boutlist.columns)
        self.table.setRowCount(len(self.boutlist))
        self.table.setColumnCount(len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        configure_table_headers(self.table)
        for r, row in self.boutlist.iterrows():
            for c, col in enumerate(cols):
                item = QTableWidgetItem("" if pd.isna(row[col]) else str(row[col]))
                item.setData(TABLE_SOURCE_ROW_ROLE, int(r))
                apply_table_item_alignment(item, col)
                self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()
        if parent is not None and hasattr(parent, "register_table_widget"):
            parent.register_table_widget(self.table, "bout_select")
        self.table.cellDoubleClicked.connect(lambda r, c: self.accept_row(r))
        layout.addWidget(self.table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept_current)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def accept_current(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            QMessageBox.warning(self, "No row", "Select one bout row.")
            return
        self.accept_row(rows[0].row())

    def accept_row(self, row: int) -> None:
        item = self.table.item(int(row), 0)
        source_row = safe_int(item.data(TABLE_SOURCE_ROW_ROLE), None) if item is not None else None
        self.selected_index = int(source_row if source_row is not None else row)
        self.accept()


class ManualTrackMetadataDialog(QDialog):
    """Collect the timing metadata needed to place tracker points on video frames."""

    def __init__(self, defaults: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Manual track timing")
        self.resize(520, 260)
        layout = QVBoxLayout(self)
        note = QLabel("Tracker points are aligned to the detection-video frame axis using capture_frame as the endpoint anchor; legacy manual_track_first/last_frame fields are ignored.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #666;")
        layout.addWidget(note)
        form = QFormLayout()
        self.capture_frame = SimpleFloatEdit()
        self.trk_capture_frame = SimpleFloatEdit()
        self.trk_fps = SimpleFloatEdit()
        self.trk_align_first_frame = SimpleFloatEdit()
        self.trk_align_last_frame = SimpleFloatEdit()
        self.scale_px_per_cm = SimpleFloatEdit()
        for spin in [
            self.capture_frame,
            self.trk_capture_frame,
            self.trk_fps,
            self.trk_align_first_frame,
            self.trk_align_last_frame,
            self.scale_px_per_cm,
        ]:
            spin.setRange(-1000000.0, 1000000.0)
            spin.setDecimals(3)
            spin.setSpecialValueText("")
            spin.setBaseMinimumWidth(90)
        self.trk_reverse = QCheckBox("Tracker frame axis is reversed")
        self._trk_frame_min = safe_float(defaults.get("_trk_frame_min"), math.nan)
        self._trk_frame_max = safe_float(defaults.get("_trk_frame_max"), math.nan)
        self._trk_capture_user_changed = False

        def set_spin(spin: SimpleFloatEdit, key: str, fallback: float = 0.0) -> None:
            value = safe_float(defaults.get(key), math.nan)
            spin.setValue(float(value if math.isfinite(value) else fallback))

        set_spin(self.capture_frame, "capture_frame")
        set_spin(self.trk_capture_frame, "trk_capture_frame")
        set_spin(self.trk_fps, "trk_fps", safe_float(defaults.get("fps"), 25.0))
        set_spin(self.trk_align_first_frame, "trk_align_first_frame")
        set_spin(self.trk_align_last_frame, "trk_align_last_frame")
        set_spin(self.scale_px_per_cm, "scale_px_per_cm")
        reverse_raw = defaults.get("trk_reverse", "")
        reverse_text = str(reverse_raw).strip().lower()
        reverse_checked = reverse_text in {"1", "1.0", "true", "yes", "y", "reverse", "reversed"}
        if not reverse_checked:
            reverse_value = safe_float(reverse_raw, math.nan)
            reverse_checked = math.isfinite(reverse_value) and int(round(reverse_value)) == 1
        self.trk_reverse.setChecked(reverse_checked)
        self.trk_capture_frame.valueChanged.connect(lambda _value: setattr(self, "_trk_capture_user_changed", True))
        self.trk_reverse.toggled.connect(self.reverse_changed)

        form.addRow("capture_frame", self.capture_frame)
        form.addRow("trk_capture_frame", self.trk_capture_frame)
        form.addRow("trk_reverse", self.trk_reverse)
        form.addRow("trk_fps", self.trk_fps)
        form.addRow("trk_align_first_frame", self.trk_align_first_frame)
        form.addRow("trk_align_last_frame", self.trk_align_last_frame)
        form.addRow("scale_px_per_cm", self.scale_px_per_cm)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        from ui.help_text import install_dialog_help
        install_dialog_help(self)

    def reverse_changed(self, checked: bool) -> None:
        if self._trk_capture_user_changed:
            return
        value = self._trk_frame_min if checked else self._trk_frame_max
        if math.isfinite(value):
            self.trk_capture_frame.blockSignals(True)
            self.trk_capture_frame.setValue(float(value))
            self.trk_capture_frame.blockSignals(False)

    def metadata(self) -> dict[str, Any]:
        return {
            "capture_frame": self.capture_frame.value(),
            "trk_capture_frame": self.trk_capture_frame.value(),
            "trk_reverse": int(self.trk_reverse.isChecked()),
            "trk_fps": self.trk_fps.value(),
            "trk_align_first_frame": self.trk_align_first_frame.value(),
            "trk_align_last_frame": self.trk_align_last_frame.value(),
            "scale_px_per_cm": self.scale_px_per_cm.value(),
        }


class ExportSettingsDialog(QDialog):
    PRESETS = {
        "libx264": ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"],
        "libx265": ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"],
        "h264_nvenc": ["p1", "p2", "p3", "p4", "p5", "p6", "p7"],
        "hevc_nvenc": ["p1", "p2", "p3", "p4", "p5", "p6", "p7"],
        "h264_qsv": ["veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"],
        "hevc_qsv": ["veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow"],
        "mpeg4": [""],
    }

    def __init__(
        self,
        settings: QSettings,
        parent: QWidget | None = None,
        *,
        min_frame: int = 1,
        max_frame: int = 1,
        analysis_start: int | None = None,
        analysis_end: int | None = None,
    ):
        super().__init__(parent)
        self.settings = settings
        self.min_frame = max(1, int(min_frame))
        self.max_frame = max(self.min_frame, int(max_frame))
        self.analysis_start = max(
            self.min_frame,
            min(self.max_frame, int(analysis_start or self.min_frame)),
        )
        self.analysis_end = max(
            self.analysis_start,
            min(self.max_frame, int(analysis_end or self.max_frame)),
        )
        self._custom_range_text = str(settings.value("export/range_text", "") or "").strip()
        self.setWindowTitle("Export settings")
        self.resize(520, 220)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.range_edit = QLineEdit(self._custom_range_text)
        self.range_edit.setPlaceholderText("e.g. 1-2990, -2990, or 1-")
        self.range_start_end_check = QCheckBox("From Start to End")
        self.range_start_end_check.setChecked(
            str(settings.value("export/range_start_end", "0")).strip().lower()
            in {"1", "true", "yes"}
        )
        range_widget = QWidget()
        range_row = QHBoxLayout(range_widget)
        range_row.setContentsMargins(0, 0, 0, 0)
        range_row.addWidget(self.range_edit, 1)
        range_row.addWidget(self.range_start_end_check)
        self.range_start_end_check.toggled.connect(self.range_start_end_changed)
        self.ffmpeg_edit = QLineEdit(str(settings.value("export/ffmpeg_path", "ffmpeg")))
        browse = QPushButton("Browse")
        browse.clicked.connect(self.choose_ffmpeg)
        ffmpeg_widget = QWidget()
        ffmpeg_row = QHBoxLayout(ffmpeg_widget)
        ffmpeg_row.setContentsMargins(0, 0, 0, 0)
        ffmpeg_row.addWidget(self.ffmpeg_edit, 1)
        ffmpeg_row.addWidget(browse)
        self.encoder_combo = QComboBox()
        self.encoder_combo.addItems(list(self.PRESETS))
        encoder = str(settings.value("export/encoder", "libx264"))
        if self.encoder_combo.findText(encoder) >= 0:
            self.encoder_combo.setCurrentText(encoder)
        self.preset_combo = QComboBox()
        self.quality_spin = SimpleIntEdit()
        self.quality_spin.setRange(0, 100)
        self.quality_spin.setValue(max(0, safe_int(settings.value("export/quality", "26"), 26) or 26))
        self.workers_spin = SimpleIntEdit()
        self.workers_spin.setRange(1, 64)
        self.workers_spin.setValue(load_overlay_worker_settings(settings).export_workers)
        self.encoder_combo.currentTextChanged.connect(self.encoder_changed)
        form.addRow("Export Range:", range_widget)
        form.addRow("FFmpeg:", ffmpeg_widget)
        form.addRow("Encoder:", self.encoder_combo)
        form.addRow("Preset:", self.preset_combo)
        form.addRow("Quality:", self.quality_spin)
        form.addRow("Render workers:", self.workers_spin)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.encoder_changed(self.encoder_combo.currentText())
        self.range_start_end_changed(self.range_start_end_check.isChecked())
        from ui.help_text import install_dialog_help
        install_dialog_help(self)

    def range_start_end_changed(self, checked: bool) -> None:
        if checked:
            if self.range_edit.isEnabled():
                self._custom_range_text = self.range_edit.text().strip()
            self.range_edit.setText(f"{self.analysis_start}-{self.analysis_end}")
            self.range_edit.setEnabled(False)
        else:
            self.range_edit.setEnabled(True)
            self.range_edit.setText(self._custom_range_text)

    def choose_ffmpeg(self) -> None:
        current = self.ffmpeg_edit.text().strip() or "ffmpeg"
        file_filter = "Executable (*.exe);;All files (*.*)" if os.name == "nt" else "All files (*)"
        path, _ = QFileDialog.getOpenFileName(self, "Choose ffmpeg executable", current, file_filter)
        if path:
            self.ffmpeg_edit.setText(path)

    def encoder_changed(self, encoder: str) -> None:
        old = str(self.settings.value("export/preset", "medium")).strip()
        choices = self.PRESETS.get(str(encoder), [""])
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItems(choices)
        self.preset_combo.setCurrentText(old if old in choices else (choices[0] if choices else ""))
        self.preset_combo.blockSignals(False)

    def values(self) -> dict[str, Any]:
        return {
            "ffmpeg_path": config_path_value(self.ffmpeg_edit.text().strip() or "ffmpeg"),
            "encoder": self.encoder_combo.currentText().strip() or "libx264",
            "preset": self.preset_combo.currentText().strip(),
            "quality": int(self.quality_spin.value()),
            "render_workers": int(self.workers_spin.value()),
            "range_text": self._custom_range_text if self.range_start_end_check.isChecked() else self.range_edit.text().strip(),
            "range_start_end": int(self.range_start_end_check.isChecked()),
        }
