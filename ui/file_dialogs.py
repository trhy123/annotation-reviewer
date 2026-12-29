from __future__ import annotations
from app.i18n import tr
from ui.file_picker import get_open_file_name
from ui.help_text import set_help, help_message
from PySide6.QtCore import QSettings, QSignalBlocker, Signal, Qt
from ui.widgets import QCheckBox
from ui.widgets import QDialog
from ui.widgets import QDialogButtonBox
from PySide6.QtWidgets import QDoubleSpinBox, QFormLayout
from PySide6.QtWidgets import QHBoxLayout
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from ui.widgets import QPushButton
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from app.settings import load_overlay_worker_settings
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from matching.manual_track_matching import DEFAULT_VIDEO_REFERENCE, normalize_video_reference, resolve_video_alignment_frame
from typing import Any
import math
import os
import pandas as pd
from app.config import config_path_value, format_settings_path
from ui.widgets import QComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit


class ManualTrackMetadataDialog(QDialog):
    """Collect the timing metadata needed to place tracker points on video frames."""

    def __init__(self, defaults: dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle(tr("Manual track timing"))
        self.resize(520, 260)
        layout = QVBoxLayout(self)
        note = QLabel(tr('Align the Tracker calibration frame to a video frame number or a Frame marker reference.'))
        note.setWordWrap(True)
        note.setStyleSheet("color: #666;")
        layout.addWidget(note)
        form = QFormLayout()
        self.defaults = defaults
        self.trk_video_reference = QLineEdit(str(defaults.get('trk_video_reference') or DEFAULT_VIDEO_REFERENCE))
        self.trk_capture_frame = SimpleFloatEdit()
        self.trk_fps = SimpleFloatEdit()
        self.trk_align_first_frame = SimpleFloatEdit()
        self.trk_align_last_frame = SimpleFloatEdit()
        self.scale_px_per_cm = SimpleFloatEdit()
        for spin in [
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
        self.trk_capture_frame.setRange(-10000000.0, 10000000.0)
        self.trk_capture_frame.setDecimals(6)
        self.trk_capture_frame.setDisplayDecimals(6)
        self.trk_reverse = QCheckBox(tr("Tracker frame axis is reversed"))
        self._trk_frame_min = safe_float(defaults.get("_trk_frame_min"), math.nan)
        self._trk_frame_max = safe_float(defaults.get("_trk_frame_max"), math.nan)
        self._trk_capture_user_changed = False

        def set_spin(spin: SimpleFloatEdit, key: str, fallback: float = 0.0) -> None:
            value = safe_float(defaults.get(key), math.nan)
            spin.setValue(float(value if math.isfinite(value) else fallback))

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

        form.addRow(tr("Video alignment reference"), self.trk_video_reference)
        form.addRow(tr("Calibration frame in trk:"), self.trk_capture_frame)
        form.addRow(tr("trk_reverse"), self.trk_reverse)
        form.addRow(tr("trk_fps"), self.trk_fps)
        form.addRow(tr("trk_align_first_frame"), self.trk_align_first_frame)
        form.addRow(tr("trk_align_last_frame"), self.trk_align_last_frame)
        form.addRow(tr("scale_px_per_cm"), self.scale_px_per_cm)
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.setProperty("reviewerChoices", True)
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

    def accept(self):
        try:
            reference = normalize_video_reference(self.trk_video_reference.text())
            resolve_video_alignment_frame({**self.defaults, 'trk_video_reference': reference})
        except ValueError as exc:
            QMessageBox.warning(self, tr('Video alignment reference'), tr(str(exc)))
            return
        super().accept()

    def metadata(self) -> dict[str, Any]:
        return {
            "trk_video_reference": normalize_video_reference(self.trk_video_reference.text()),
            "trk_capture_frame": self.trk_capture_frame.value(),
            "trk_reverse": int(self.trk_reverse.isChecked()),
            "trk_fps": self.trk_fps.value(),
            "trk_align_first_frame": self.trk_align_first_frame.value(),
            "trk_align_last_frame": self.trk_align_last_frame.value(),
            "scale_px_per_cm": self.scale_px_per_cm.value(),
        }


class ExportSettingsDialog(QDialog):
    previewChanged = Signal()
    pickRequested = Signal(bool)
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
        selection: dict | None = None,
        canvas_size: tuple[int, int] = (1, 1),
    ):
        super().__init__(parent)
        self.settings = settings
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.canvas_size = canvas_size
        selection = selection or {}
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
        self._custom_range_text = str(selection.get("range_text", "") or "").strip()
        self.setWindowTitle(tr("Export settings"))
        self.resize(520, 220)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.range_edit = QLineEdit(self._custom_range_text, comma_separated=True)
        self.range_edit.setPlaceholderText(tr("e.g. 1-2990, -2990, or 1-"))
        self.range_start_end_check = QCheckBox(tr("From Start to End"))
        self.range_start_end_check.setChecked(
            str(selection.get("range_start_end", "0")).strip().lower()
            in {"1", "true", "yes"}
        )
        range_widget = QWidget()
        range_row = QHBoxLayout(range_widget)
        range_row.setContentsMargins(0, 0, 0, 0)
        range_row.addWidget(self.range_edit, 1)
        range_row.addWidget(self.range_start_end_check)
        self.range_start_end_check.toggled.connect(self.range_start_end_changed)
        crop_widget = QWidget()
        crop_row = QHBoxLayout(crop_widget)
        crop_row.setContentsMargins(0, 0, 0, 0)
        self.crop_fields = []
        for name, value in zip(('X', 'Y', 'W', 'H'), selection.get('frame_rect') or (0, 0, *canvas_size)):
            field = SimpleIntEdit()
            field.setRange(0 if name in ('X', 'Y') else 1, 1000000)
            field.setValue(int(value))
            field.setAutoMinimumWidth(False)
            field.setPreferredWidth(65)
            label = QLabel(tr({'X': 'Left X', 'Y': 'Top Y'}.get(name, name)) + tr(':'))
            set_help(label, help_message('export.crop_'+name.lower()))
            crop_row.addWidget(label)
            crop_row.addWidget(field)
            field.valueChanged.connect(self.previewChanged)
            self.crop_fields.append(field)
        self.crop_pick_btn = QPushButton(tr('Select area'))
        self.crop_pick_btn.setCheckable(True)
        set_help(self.crop_pick_btn, help_message('export.crop_pick'))
        self.crop_pick_btn.toggled.connect(self.pickRequested)
        crop_row.addWidget(self.crop_pick_btn)
        self.ffmpeg_edit = QLineEdit(format_settings_path(settings.value("export/ffmpeg_path", "ffmpeg"), relative=getattr(settings, "path_mode", settings.value("paths/relative_paths", 2)) not in (0, "0")))
        browse = QPushButton(tr("Browse"))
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
        self.quality_spin = SimpleFloatEdit()
        self.quality_spin.setDecimals(6)
        self.quality_spin.setDisplayDecimals(6)
        self.quality_spin.setRange(0, 100)
        self.quality_spin.setValue(safe_float(settings.value("export/quality", "26"), 26.))
        self.workers_spin = SimpleIntEdit()
        self.workers_spin.setRange(1, 64)
        self.workers_spin.setValue(load_overlay_worker_settings(settings).export_workers)
        self.time_policy = QComboBox()
        def add_choice(combo, label, data):
            from app.i18n import bind_text
            index = combo.count()
            combo.addItem(label, data)
            bind_text(combo, index, label, lambda obj, text: obj.setItemText(index, text),
                      lambda obj: obj.itemText(index))

        add_choice(self.time_policy, tr('Source timing'), 'source')
        add_choice(self.time_policy, tr('Constant frame rate'), 'cfr')
        have_video = bool(getattr(getattr(parent, 'session', None), 'video_path', None))
        self.time_policy.model().item(0).setEnabled(have_video)
        saved_time_policy = str(settings.value('export/time_policy', 'source'))
        self.time_policy.setCurrentIndex(1 if not have_video or saved_time_policy == 'cfr' else 0)
        from media.export_clock import decoded_picture_rate
        session = getattr(parent, 'session', None)
        index = getattr(parent, 'video_pts_index', None)
        if hasattr(parent, 'video_rate_and_scan'):
            self.input_fps, self.source_scan = parent.video_rate_and_scan()
        else:
            self.input_fps = decoded_picture_rate(getattr(index, 'pts', ()), getattr(session, 'fps', 25.))
            self.source_scan = None
        self.preview_speed = getattr(parent, 'speed_combo', None)
        speed = safe_float(self.preview_speed.currentText(), 1.) if self.preview_speed is not None else 1.
        speed = safe_float(settings.value('export/speed', speed), speed)
        self.export_speed = SimpleFloatEdit()
        self.export_speed.setDecimals(8)
        self.export_speed.setRange(.0001, 10000.)
        self.export_speed.setValue(speed if speed > 0 and math.isfinite(speed) else 1.)
        self.speed_fixed = bool(selection.get('export_speed_fixed'))
        self.fixed_fps = selection.get('cfr_fps') if selection.get('export_speed') == self.export_speed.value() else None
        self.output_fps = SimpleFloatEdit()
        self.output_fps.setDecimals(6)
        self.clock_hint = QLabel()
        self.clock_hint.setWordWrap(True)
        self.scan_mode = QComboBox()
        add_choice(self.scan_mode, tr('Progressive'), 'progressive')
        add_choice(self.scan_mode, tr('Keep source fields'), 'source')
        self.scan_mode.model().item(1).setEnabled(have_video)
        if have_video and settings.value('export/scan_mode', 'progressive') == 'source':
            self.scan_mode.setCurrentIndex(1)
        self.export_audio = QCheckBox(tr('Audio'))
        preview_audio = getattr(parent, 'preview_audio_check', None)
        self.export_audio.setEnabled(have_video)
        if preview_audio is not None:
            self.export_audio.setChecked(str(settings.value('export/audio', int(preview_audio.isChecked()))).lower() in ('true', '1'))
            preview_audio.toggled.connect(self.export_audio.setChecked)
        if self.preview_speed is not None:
            self.preview_speed.currentTextChanged.connect(self.preview_speed_changed)
        self._edited_clock_fields = set()
        self.export_speed.textEdited.connect(lambda _text: self._edited_clock_fields.add('speed'))
        self.output_fps.textEdited.connect(lambda _text: self._edited_clock_fields.add('fps'))
        self.export_speed.editingFinished.connect(self.export_speed_edited)
        self.output_fps.editingFinished.connect(self.output_fps_edited)
        self.time_policy.currentIndexChanged.connect(self.export_clock_changed)
        self.encoder_combo.currentTextChanged.connect(self.encoder_changed)
        form.addRow(QLabel(tr("Export Range:")), range_widget)
        picture_label = QLabel(tr("Picture range:"))
        set_help(picture_label, help_message('export.picture_range'))
        form.addRow(picture_label, crop_widget)
        form.addRow(QLabel(tr("FFmpeg:")), ffmpeg_widget)
        form.addRow(QLabel(tr("Encoder:")), self.encoder_combo)
        form.addRow(QLabel(tr("Preset:")), self.preset_combo)
        form.addRow(QLabel(tr("Quality:")), self.quality_spin)
        form.addRow(QLabel(tr("Render workers:")), self.workers_spin)
        form.addRow(QLabel(tr('Video timing')), self.time_policy)
        form.addRow(QLabel(tr('Speed')), self.export_speed)
        form.addRow(QLabel(tr('Output FPS')), self.output_fps)
        form.addRow(self.clock_hint)
        form.addRow(QLabel(tr('Output scan')), self.scan_mode)
        audio_row = QHBoxLayout()
        audio_row.addWidget(self.export_audio)
        self.normalize_audio = QCheckBox(tr('Normalize loudness'))
        self.normalize_audio.setChecked(settings.value('export/normalize_audio', False, type=bool))
        audio_row.addWidget(self.normalize_audio)
        audio_row.addStretch()
        form.addRow(audio_row)
        levels = QHBoxLayout()
        self.audio_levels = {}
        for name, title, unit, low, high, default in (
                ('target','Target:', 'LUFS', -70, -5, -24),
                ('range','Range:', 'LU', 1, 50, 7),
                ('peak','True peak:', 'dBTP', -9, 0, -1)):
            level = QDoubleSpinBox()
            level.setDecimals(1)
            level.setRange(low,high)
            level.setSuffix(' '+unit)
            level.setValue(settings.value('export/loudness_'+name, default, type=float))
            self.audio_levels[name] = level
            levels.addWidget(QLabel(tr(title)))
            levels.addWidget(level)
        self.levels = QWidget()
        levels.setContentsMargins(0,0,0,0)
        self.levels.setLayout(levels)
        form.addRow(self.levels)
        self.export_audio.toggled.connect(self.update_audio_controls)
        self.normalize_audio.toggled.connect(self.update_audio_controls)
        self.update_audio_controls()
        self.export_clock_changed()
        layout.addLayout(form)
        self.buttons = QDialogButtonBox()
        self.buttons.setProperty("reviewerChoices", True)
        self.buttons.addButton(tr('Export'), QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.addButton(tr('Cancel'), QDialogButtonBox.ButtonRole.RejectRole)
        self.save_btn = QPushButton(tr('Save'))
        self.save_btn.setAutoDefault(False)
        self.save_btn.clicked.connect(self.save_defaults)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.save_btn)
        actions.addWidget(self.buttons)
        layout.addLayout(actions)
        self.encoder_changed(self.encoder_combo.currentText())
        self.range_start_end_changed(self.range_start_end_check.isChecked())
        self.range_edit.textChanged.connect(self.previewChanged)
        self.range_start_end_check.toggled.connect(self.previewChanged)
        from ui.help_text import install_dialog_help
        install_dialog_help(self)

    def export_clock_changed(self):
        source = self.time_policy.currentData() == 'source'
        nominal = self.input_fps * self.export_speed.value()
        self.output_fps.setEnabled(not source)
        self.output_fps.setRange(min(.01, nominal), nominal if self.speed_fixed else max(1000., nominal))
        self.output_fps.setValue(nominal if source or self.fixed_fps is None else self.fixed_fps)
        if source:
            note = tr('Keep each decoded picture and scale its time interval by Speed.')
        elif self.speed_fixed:
            note = tr('Speed is fixed. A lower FPS drops whole pictures with their annotations. Maximum without interpolation: {fps:.3f}.', fps=nominal)
        else:
            note = tr('Editing Output FPS adjusts Speed. Set Speed here to hold it while lowering FPS.')
        self.clock_hint.setText(note)

    def preview_speed_changed(self, text):
        speed = safe_float(text, 0.)
        if not math.isfinite(speed) or speed <= 0:
            return
        if not math.isclose(speed, self.export_speed.value(), rel_tol=1e-9):
            self.fixed_fps = None
        with QSignalBlocker(self.export_speed):
            self.export_speed.setValue(speed)
        self.export_clock_changed()

    def export_speed_edited(self):
        if 'speed' not in self._edited_clock_fields:
            return
        self._edited_clock_fields.discard('speed')
        self.speed_fixed = True
        self.fixed_fps = None
        self.sync_preview_speed(self.export_speed.value())

    def output_fps_edited(self):
        if self.time_policy.currentData() != 'cfr' or 'fps' not in self._edited_clock_fields:
            return
        self._edited_clock_fields.discard('fps')
        if self.speed_fixed:
            self.fixed_fps = self.output_fps.value()
            self.export_clock_changed()
        else:
            self.sync_preview_speed(self.output_fps.value() / self.input_fps)

    def sync_preview_speed(self, speed):
        self.preview_speed_changed(str(speed))

    def range_start_end_changed(self, checked: bool) -> None:
        if checked:
            if self.range_edit.isEnabled():
                self._custom_range_text = self.range_edit.text().strip()
            self.range_edit.setText(self.analysis_range_text())
            self.range_edit.setEnabled(False)
        else:
            self.range_edit.setEnabled(True)
            self.range_edit.setText(self._custom_range_text)

    def choose_ffmpeg(self) -> None:
        current = self.ffmpeg_edit.text().strip() or "ffmpeg"
        file_filter = "Executable (*.exe);;All files (*.*)" if os.name == "nt" else "All files (*)"
        path, _ = get_open_file_name(self, tr("Choose ffmpeg executable"), current, file_filter)
        if path:
            self.ffmpeg_edit.setText(format_settings_path(path, relative=getattr(self.settings, 'path_mode', self.settings.value('paths/relative_paths', 2)) not in (0, '0')))

    def encoder_changed(self, encoder: str) -> None:
        decimals = 0 if encoder.endswith(('_qsv', '_amf')) or encoder in ('libsvtav1', 'libaom-av1') else 6
        self.quality_spin.setRange(0, 51 if encoder.endswith('_nvenc') else 100)
        self.quality_spin.setDisplayDecimals(decimals or None)
        self.quality_spin.setDecimals(decimals)
        self.quality_spin.setValue(self.quality_spin.value())
        old = str(self.settings.value("export/preset", "medium")).strip()
        choices = self.PRESETS.get(str(encoder), [""])
        self.preset_combo.blockSignals(True)
        self.preset_combo.clear()
        self.preset_combo.addItems(choices)
        self.preset_combo.setCurrentText(old if old in choices else (choices[0] if choices else ""))
        self.preset_combo.blockSignals(False)

    def update_audio_controls(self):
        self.normalize_audio.setEnabled(self.export_audio.isEnabled() and self.export_audio.isChecked())
        self.levels.setEnabled(self.normalize_audio.isEnabled() and self.normalize_audio.isChecked())

    def analysis_range_text(self):
        owner = self.parent()
        if owner is not None and hasattr(owner, 'analysis_export_range_text'):
            return owner.analysis_export_range_text()
        return f"{self.analysis_start}-{self.analysis_end}"

    def values(self) -> dict[str, Any]:
        return {
            "ffmpeg_path": config_path_value(self.ffmpeg_edit.text().strip() or "ffmpeg"),
            "encoder": self.encoder_combo.currentText().strip() or "libx264",
            "preset": self.preset_combo.currentText().strip(),
            "quality": self.quality_spin.value(),
            "render_workers": int(self.workers_spin.value()),
            "time_policy": self.time_policy.currentData(),
            "cfr_fps": self.fixed_fps,
            "cfr_resample": self.time_policy.currentData() == 'cfr' and self.fixed_fps is not None,
            "export_speed": self.export_speed.value(),
            "export_speed_fixed": self.speed_fixed,
            "scan_mode": self.scan_mode.currentData(),
            "keep_audio": self.export_audio.isEnabled() and self.export_audio.isChecked(),
            "normalize_audio": self.normalize_audio.isChecked(),
            "loudness": {name:field.value() for name,field in self.audio_levels.items()},
            "range_text": self._custom_range_text if self.range_start_end_check.isChecked() else self.range_edit.text().strip(),
            "range_start_end": int(self.range_start_end_check.isChecked()),
            "frame_rect": tuple(field.value() for field in self.crop_fields),
        }

    def set_crop_rect(self, rect):
        for field, value in zip(self.crop_fields, rect):
            field.blockSignals(True)
            field.setValue(int(value))
            field.blockSignals(False)
        self.previewChanged.emit()

    def save_defaults(self):
        if self.validate_options():
            self.parent().save_export_settings()

    def accept(self):
        if self.validate_options():
            super().accept()

    def validate_options(self):
        self.export_speed_edited()
        self.output_fps_edited()
        from rendering.export_annotations import crop_bounds
        from core.reviewer_core import parse_frame_ranges
        owner = self.parent()
        if owner is not None and hasattr(owner, 'export_canvas_size'):
            old_size, size = self.canvas_size, owner.export_canvas_size()
            self.canvas_size = size
            if self.values()['frame_rect'] == (0, 0, *old_size):
                self.set_crop_rect((0, 0, *size))
            self.max_frame = max(1, int(owner.session.max_frame))
            if self.range_start_end_check.isChecked():
                self.range_edit.setText(self.analysis_range_text())
        try:
            bounds = crop_bounds(self.values()['frame_rect'], *self.canvas_size)
            parse_frame_ranges(self.range_edit.text(), min_frame=self.min_frame, max_frame=self.max_frame)
        except ValueError as exc:
            QMessageBox.warning(self, tr('Invalid export range'), tr(str(exc)))
            return
        if self.source_scan == 'i' and self.scan_mode.currentData() == 'source':
            expanded = getattr(owner, 'camera_expanded_canvas_enabled', lambda: False)()
            if expanded or self.encoder_combo.currentText() != 'libx264' or bounds[1] % 2 or bounds[3] % 4:
                QMessageBox.warning(self, tr('Export settings'), tr(
                    'Keep source fields requires libx264, no expanded canvas, an even crop top, and a crop height divisible by four.'))
                return
        self.crop_pick_btn.setChecked(False)
        return True
