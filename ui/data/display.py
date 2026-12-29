from __future__ import annotations
from PySide6.QtWidgets import QCheckBox as _I18nNativeQCheckBox
from app.i18n import tr
from core.display_settings import PROJECT_DISPLAY_STYLE_KEY, legacy_qt_alpha_to_opacity_percent, opacity_percent_to_qt_alpha
from app.constants import PERFORMANCE_DEFAULTS
from ui.help_text import help_message, set_help
from PySide6.QtCore import Qt, QProcess, QTimer, QSettings, QTemporaryFile
from PySide6.QtGui import QColor
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import QApplication, QAbstractButton, QLineEdit as QtLineEdit, QComboBox as QtComboBox
from PySide6.QtWidgets import QButtonGroup, QDoubleSpinBox
from ui.widgets import CyclicTriStateCheckBox, QCheckBox
from PySide6.QtWidgets import QColorDialog
from PySide6.QtWidgets import QGridLayout
from ui.widgets import QGroupBox
from PySide6.QtWidgets import QHBoxLayout
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from ui.widgets import QPushButton, QRadioButton, QToolButton
from PySide6.QtWidgets import QScrollArea
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from app.settings import load_overlay_worker_settings
from core.boutlist_fields import mapping_from_catalog
from app.settings import settings_path_text
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from rendering.reviewer_render import set_gpu_layer_tensor_cache_limit
from rendering.reviewer_render import set_trail_alpha_bucket_step
from rendering.reviewer_render import track_color
from rendering.hud_renderer import HUD_TYPES, HUD_DEFAULTS, HUD_TEMPLATES, parse_hud_position
from ui.hud_types import HudTypesDialog, default_hud_definitions, load_definitions
import json
from rendering.track_text import TEXT_ANCHORS, TEXT_PLACEMENTS
from core.session_recovery import DEFAULT_LAYER_CACHE_DIR
from core.session_recovery import DEFAULT_RECOVERY_DIR
from typing import Any
from typing import Iterable
import math
import numpy as np
import os
import pandas as pd
import re
import sys
import time
import tempfile
from pathlib import Path
from app.config import DEFAULT_BOUTLIST_CONFIG, DEFAULT_BOUTLIST_PATH, MANUAL_ID_RESERVED_COLORS, collapse_portable_path, config_path_value, resolve_config_path
from ui.widgets import QComboBox, ResolvedComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit, configure_decoder_combo
from ui.file_picker import get_open_file_name


DISPLAY_SETTINGS_GROUPS = ['Box', 'Pose', 'Trail before', 'Trail after', 'Trajectory picking',
                           'Axis', 'Metric grid', 'View Geometry', 'HUD', 'Overlay renderer',
                           'Playback', 'Decoder', 'Color', 'Event types', 'Boutlist fields', 'Others']


def settings_scope_contains(key, scope):
    if scope == 'Boutlist sync fields':
        return key.startswith('boutlist_sync/')
    if scope == 'Review fields':
        return key.startswith('verify_types/')
    return scope == 'All' or display_settings_group(key) == scope


class _LanguageComboBox(QComboBox):
    def __init__(self, reload_choices):
        super().__init__()
        self.reload_choices = reload_choices

    def showPopup(self):
        self.reload_choices(self.currentData())
        super().showPopup()


def display_settings_group(key):
    if key.startswith(('pose_display/', 'pose_styles/', 'pose_profiles/')): return 'Pose'
    if key.startswith('color/'): return 'Color'
    if key.startswith('event_types/'): return 'Event types'
    if key.startswith('verify_types/'): return 'Boutlist fields'
    if key.startswith(('boutlist_sync/', 'boutlist_fields/', 'review/')) or key in ('paths/default_boutlist', 'paths/auto_open_video', 'paths/relative_paths'):
        return 'Boutlist fields'
    if key.startswith('display/trail_before_'): return 'Trail before'
    if key.startswith('display/trail_after_'): return 'Trail after'
    if key.startswith('display/pick_'): return 'Trajectory picking'
    if key.startswith('display/hud_'): return 'HUD'
    if key.startswith('display/axis_'): return 'Axis'
    if key.startswith('display/metric_grid_'): return 'Metric grid'
    if key.startswith(('camera/', 'display/canvas_')) or key in ('display/camera_canvas_mode', 'display/camera_expanded_canvas'):
        return 'View Geometry'
    if key.startswith('decoder/') or key in ('playback/render_mode', 'playback/mpv_path', 'playback/libmpv_path'):
        return 'Decoder'
    if key.startswith('playback/'): return 'Playback'
    if key.startswith(('display/overlay_', 'display/gpu_')) or key in (
            'display/trail_alpha_bucket_step', 'display/trail_color_bucket_step', 'display/trail_shader', 'export/render_workers'):
        return 'Overlay renderer'
    if key.startswith(('ui/', 'paths/', 'recovery/', 'display/idle_layer_', 'display/compact_save', 'display/save_target_only', 'display/selection_arrow', 'display/seek_preview')):
        return 'Others'
    return 'Box'


class DataDisplayMixin:
    def _build_display_settings_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(6, 6, 6, 6)
        outer.setSpacing(6)

        def spin(value: int, lo: int, hi: int, width: int = 74) -> SimpleIntEdit:
            widget = SimpleIntEdit()
            widget.setRange(lo, hi)
            widget.setValue(value)
            widget.valueChanged.connect(self.refresh_display)
            return widget

        def dspin(value: float, lo: float, hi: float, width: int = 74, step: float = 0.5, decimals: int = 1) -> SimpleFloatEdit:
            widget = SimpleFloatEdit()
            widget.setRange(lo, hi)
            widget.setDecimals(decimals)
            widget.setSingleStep(step)
            widget.setValue(value)
            widget.setBaseMinimumWidth(max(42, int(width) // 2))
            widget.valueChanged.connect(self.refresh_display)
            return widget

        box_group = QGroupBox(tr("Box"))
        box = QGridLayout(box_group)
        box.setContentsMargins(6, 5, 6, 5)
        box.setHorizontalSpacing(5)
        box.setVerticalSpacing(4)
        self.ids_check = QCheckBox(tr("IDs"))
        self.ids_check.setChecked(True)
        self.ids_while_playing_check = QCheckBox(tr("IDs while playing"))
        self.ids_while_playing_check.setChecked(True)
        self.confidence_check = QCheckBox(tr("Confidence"))
        self.confidence_while_playing_check = QCheckBox(tr("Conf while playing"))
        for widget in [self.ids_check, self.ids_while_playing_check, self.confidence_check, self.confidence_while_playing_check]:
            widget.stateChanged.connect(self.refresh_display)
        box.addWidget(self.ids_check, 0, 0)
        box.addWidget(self.confidence_check, 0, 1)
        box.addWidget(self.ids_while_playing_check, 0, 2)
        box.addWidget(self.confidence_while_playing_check, 0, 3)

        self.track_text_controls = {}
        for row, (kind, heading) in enumerate((('id', 'ID:'), ('label', 'Label:'),
                                               ('confidence', 'Confidence:')), 1):
            anchor, dx, dy = TEXT_PLACEMENTS[kind]
            combo = QComboBox()
            combo.setSizeAdjustPolicy(QtComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setProperty('clipCurrentText', True)
            for key, (title, *_) in TEXT_ANCHORS.items():
                combo.addItem(title, key)
            combo.setCurrentIndex(combo.findData(anchor))
            combo.currentIndexChanged.connect(self.refresh_display)
            x, y = spin(dx, -2048, 2048), spin(dy, -2048, 2048)
            self.track_text_controls[kind] = (combo, x, y)
            box.addWidget(QLabel(tr(heading)), row, 0)
            box.addWidget(combo, row, 1)
            offset = QHBoxLayout()
            offset.setSpacing(4)
            offset.addWidget(QLabel(tr('Offset px:')))
            for prefix, field in (('x:', x), ('y:', y)):
                offset.addWidget(QLabel(tr(prefix)), 0, Qt.AlignRight)
                field.setPreferredWidth(54)
                field.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                set_help(field, tr('Text offset in display pixels.'))
                offset.addWidget(field, 1)
            box.addLayout(offset, row, 2, 1, 2)

        self.box_thickness_spin = dspin(1.0, 0.0, 10.0)
        self.box_shape_check = QCheckBox(tr("Box"))
        self.point_shape_check = QCheckBox(tr("Point"))
        self.box_shape_check.setChecked(True)
        self.box_shape_check.stateChanged.connect(lambda _state: self.marker_mode_changed("box"))
        self.point_shape_check.stateChanged.connect(lambda _state: self.marker_mode_changed("point"))
        self.track_labels_check = QCheckBox(tr('Label'))
        self.track_ends_check = QCheckBox(tr('Cues'))
        set_help(self.track_ends_check, tr('Highlight track ends and mark interpolated boxes or points in blue.'))
        modes = QHBoxLayout()
        modes.setContentsMargins(0, 0, 0, 0)
        modes.setSpacing(5)
        for widget in (self.box_shape_check, self.point_shape_check, self.track_labels_check, self.track_ends_check):
            modes.addWidget(widget)
        modes.addStretch()
        for widget in (self.track_labels_check, self.track_ends_check):
            widget.setChecked(True)
            widget.toggled.connect(self.refresh_display)
        box.addWidget(QLabel(tr("Box line:")), 4, 0)
        box.addWidget(self.box_thickness_spin, 4, 1)
        box.addLayout(modes, 4, 2, 1, 2)

        self.point_size_spin = dspin(6.0, 0.5, 80.0)
        self.point_fill_check = QCheckBox(tr("Fill points"))
        self.point_fill_check.setChecked(True)
        self.point_fill_check.stateChanged.connect(self.refresh_display)
        self.point_fill_use_id_check = QCheckBox(tr("Fill ID colors"))
        self.point_fill_use_id_check.setChecked(True)
        self.point_fill_use_id_check.stateChanged.connect(self.refresh_display)
        self.point_fill_color = QColor(255, 255, 0)
        self.point_fill_color_btn = QPushButton(tr("Fill unique color"))
        self.point_fill_color_btn.clicked.connect(lambda: self.pick_plain_color("point_fill"))
        self.update_color_button(self.point_fill_color_btn, self.point_fill_color)
        self.point_fill_alpha_spin = spin(150, 0, 255)
        box.addWidget(QLabel(tr("Point size:")), 5, 0)
        box.addWidget(self.point_size_spin, 5, 1)
        box.addWidget(self.point_fill_check, 5, 2)
        box.addWidget(self.point_fill_use_id_check, 5, 3)
        box.addWidget(QLabel(tr("alpha:")), 6, 0)
        box.addWidget(self.point_fill_alpha_spin, 6, 1)
        box.addWidget(self.point_fill_color_btn, 6, 2, 1, 2)

        self.id_font_size_spin = dspin(10.0, 1.0, 48.0)
        self.id_font_weight_spin = spin(500, 100, 999, 70)
        self.id_outline_width_spin = dspin(0.5, 0.0, 8.0)
        self.id_outline_color = QColor(0, 0, 0)
        self.id_outline_color_btn = QPushButton(tr("Outline color"))
        self.id_outline_color_btn.clicked.connect(lambda: self.pick_plain_color("id_outline"))
        self.update_color_button(self.id_outline_color_btn, self.id_outline_color)
        box.addWidget(QLabel(tr("ID size:")), 7, 0)
        box.addWidget(self.id_font_size_spin, 7, 1)
        box.addWidget(QLabel(tr("weight:")), 7, 2, alignment=Qt.AlignRight)
        box.addWidget(self.id_font_weight_spin, 7, 3)
        box.addWidget(QLabel(tr("outline:")), 8, 0)
        box.addWidget(self.id_outline_width_spin, 8, 1)
        box.addWidget(self.id_outline_color_btn, 8, 2, 1, 2)

        self.change_id_color_btn = QPushButton(tr("ID color"))
        self.change_id_color_btn.clicked.connect(self.change_selected_id_color)
        self.assign_colors_btn = QPushButton(tr("Assign ID colors"))
        self.assign_colors_btn.clicked.connect(self.assign_id_colors)
        self.avoid_colors_check = QCheckBox(tr("Avoid colors below"))
        self.avoid_colors_edit = QLineEdit(comma_separated=True)
        self.avoid_colors_edit.setPlaceholderText(tr("#ffffff; 255,255,255"))
        self.pick_avoid_color_btn = QPushButton(tr("Pick from video"))
        self.pick_avoid_color_btn.clicked.connect(self.start_pick_avoid_color)
        box.addWidget(self.change_id_color_btn, 9, 0, 1, 2)
        box.addWidget(self.assign_colors_btn, 9, 2, 1, 1)
        box.addWidget(self.avoid_colors_check, 9, 3, 1, 1)
        box.addWidget(self.avoid_colors_edit, 10, 0, 1, 3)
        box.addWidget(self.pick_avoid_color_btn, 10, 3, 1, 1)
        box.setColumnStretch(3, 1)
        outer.addWidget(box_group)
        pose_group = QGroupBox(tr('Pose'))
        self.pose_display_layout = QGridLayout(pose_group)
        self.pose_display_layout.setContentsMargins(6, 5, 6, 5)
        self.pose_display_layout.setSpacing(4)
        outer.addWidget(pose_group)

        axis_group = QGroupBox(tr("Axis"))
        axis = QGridLayout(axis_group)
        axis.setContentsMargins(6, 5, 6, 5)
        axis.setHorizontalSpacing(5)
        axis.setVerticalSpacing(4)
        self.axis_check = QCheckBox(tr("Axis"))
        self.axis_check.stateChanged.connect(self.refresh_display)
        axis.addWidget(self.axis_check, 0, 0)
        self.axis_width_spin = dspin(3.0, 0.0, 12.0)
        self.axis_color = QColor(255, 255, 255)
        self.axis_color_btn = QPushButton(tr("Axis color"))
        self.axis_color_btn.clicked.connect(lambda: self.pick_plain_color("axis"))
        self.update_color_button(self.axis_color_btn, self.axis_color)
        self.axis_outline_width_spin = dspin(1.0, 0.0, 8.0)
        self.axis_alpha_spin = spin(180, 0, 255)
        self.axis_tick_len_spin = dspin(8.0, 0.0, 40.0)
        self.axis_tick_min_spacing_spin = dspin(55.0, 1.0, 300.0)
        self.axis_label_font_spin = dspin(10.0, 1.0, 32.0)
        self.axis_label_color = QColor(255, 255, 255)
        self.axis_label_color_btn = QPushButton(tr("Tick text color"))
        self.axis_label_color_btn.clicked.connect(lambda: self.pick_plain_color("axis_label"))
        self.update_color_button(self.axis_label_color_btn, self.axis_label_color)
        self.axis_label_outline_spin = dspin(0.5, 0.0, 8.0)
        axis.addWidget(self.axis_color_btn, 0, 1, 1, 2)
        axis.addWidget(self.axis_label_color_btn, 0, 3, 1, 2)
        self.axis_vectors_check = QCheckBox(tr('Show +X/+Y'))
        self.axis_vectors_check.toggled.connect(self.refresh_display)
        axis.addWidget(self.axis_vectors_check, 0, 5)
        axis.addWidget(QLabel(tr("Width:")), 2, 0, alignment=Qt.AlignRight)
        axis.addWidget(self.axis_width_spin, 2, 1)
        axis.addWidget(QLabel(tr("Alpha:")), 2, 2, alignment=Qt.AlignRight)
        axis.addWidget(self.axis_alpha_spin, 2, 3)
        axis.addWidget(QLabel(tr("Axis outline:")), 2, 4, alignment=Qt.AlignRight)
        axis.addWidget(self.axis_outline_width_spin, 2, 5)
        axis.addWidget(QLabel(tr("Tick gap:")), 3, 0, alignment=Qt.AlignRight)
        axis.addWidget(self.axis_tick_min_spacing_spin, 3, 1)
        axis.addWidget(QLabel(tr("Tick len:")), 3, 2, alignment=Qt.AlignRight)
        axis.addWidget(self.axis_tick_len_spin, 3, 3)
        axis.addWidget(QLabel(tr("Text size:")), 4, 0, alignment=Qt.AlignRight)
        axis.addWidget(self.axis_label_font_spin, 4, 1)
        axis.addWidget(QLabel(tr("Text outline:")), 4, 2, alignment=Qt.AlignRight)
        axis.addWidget(self.axis_label_outline_spin, 4, 3)

        metric_grid_group = QGroupBox(tr("Metric grid"))
        mg = QGridLayout(metric_grid_group)
        mg.setContentsMargins(6, 5, 6, 5)
        mg.setHorizontalSpacing(5)
        mg.setVerticalSpacing(4)
        self.metric_grid_check = QCheckBox(tr("Grid"))
        self.metric_grid_check.stateChanged.connect(self.refresh_display)
        self.metric_grid_color = QColor(255, 255, 255)
        self.metric_grid_color_btn = QPushButton(tr("Grid color"))
        self.metric_grid_color_btn.clicked.connect(lambda: self.pick_plain_color("metric_grid"))
        self.update_color_button(self.metric_grid_color_btn, self.metric_grid_color)
        self.metric_grid_width_spin = dspin(1.5, 0.1, 12.0)
        self.metric_grid_opacity_spin = spin(80, 0, 100)
        self.metric_grid_style_combo = QComboBox()
        self.metric_grid_style_combo.addItems(["solid", "dash", "dot", "dash-dot"])
        self.metric_grid_style_combo.currentIndexChanged.connect(self.refresh_display)
        self.metric_grid_size_spin = dspin(5.0, 0.001, 1000000.0)
        self.metric_grid_outline_spin = dspin(0.0, 0.0, 8.0)
        for widget in (self.metric_grid_width_spin, self.metric_grid_opacity_spin, self.metric_grid_size_spin, self.metric_grid_outline_spin):
            widget.valueChanged.connect(self.refresh_display)
        mg.addWidget(self.metric_grid_check, 0, 0)
        mg.addWidget(self.metric_grid_color_btn, 0, 1)
        mg.addWidget(QLabel(tr("Width:")), 0, 2, alignment=Qt.AlignRight)
        mg.addWidget(self.metric_grid_width_spin, 0, 3)
        mg.addWidget(QLabel(tr("Opacity (%):")), 0, 4, alignment=Qt.AlignRight)
        mg.addWidget(self.metric_grid_opacity_spin, 0, 5)
        mg.addWidget(QLabel(tr("Size (cm):")), 1, 0, alignment=Qt.AlignRight)
        mg.addWidget(self.metric_grid_size_spin, 1, 1)
        mg.addWidget(QLabel(tr("Style:")), 1, 2, alignment=Qt.AlignRight)
        mg.addWidget(self.metric_grid_style_combo, 1, 3)
        mg.addWidget(QLabel(tr("Outline:")), 1, 4, alignment=Qt.AlignRight)
        mg.addWidget(self.metric_grid_outline_spin, 1, 5)
        self.metric_grid_scope_combo = QComboBox()
        for key, label in (('canvas', 'Entire canvas'), ('measurement', 'Measurement area'), ('evidence', 'Observation area')):
            self.metric_grid_scope_combo.addItem(tr(label), key)
        self.metric_grid_scope_combo.currentIndexChanged.connect(self.refresh_display)
        set_help(self.metric_grid_scope_combo, tr('Display only. Changing grid coverage leaves the measurement area unchanged.'))
        mg.addWidget(QLabel(tr('Grid coverage')), 2, 0, 1, 2)
        mg.addWidget(self.metric_grid_scope_combo, 2, 2, 1, 4)

        self.before_start_color = QColor(255, 255, 0)
        self.before_end_color = QColor(140, 70, 0)
        self.after_start_color = QColor(0, 255, 0)
        self.after_end_color = QColor(0, 255, 255)
        self.persistent_before_trail_ids: set[int] = set()
        self.persistent_after_trail_ids: set[int] = set()
        self.persistent_before_trail_manual_names: set[str] = set()
        self.persistent_after_trail_manual_names: set[str] = set()
        self.pick_trail_check = QCheckBox(tr("Pick trail"))
        self.pick_trail_check.setChecked(str(self.settings.value('display/pick_trail', '1')).lower() not in ('0', 'false'))
        set_help(self.pick_trail_check, help_message('data.display.pick_trail_check'))
        outer.addWidget(self._build_trail_group("before"))
        outer.addWidget(self._build_trail_group("after"))
        self.trajectory_pick_group = QGroupBox(tr("Trajectory picking"))
        picking = QHBoxLayout(self.trajectory_pick_group)
        picking.setContentsMargins(6, 5, 6, 5)
        picking.setSpacing(5)
        self.pick_progress_check = QCheckBox(tr("Pick progress bar"))
        self.pick_progress_check.setChecked(str(self.settings.value('display/pick_progress', '0')).lower() in ('1', 'true'))
        set_help(self.pick_progress_check, help_message('data.display.pick_progress_check'))
        self.pick_before_edit, self.pick_after_edit = SimpleIntEdit(), SimpleIntEdit()
        for field, side in ((self.pick_before_edit, 'before'), (self.pick_after_edit, 'after')):
            field.setRange(0, 2147483647)
            field.setValue(int(self.settings.value('display/pick_'+side+'_frames', 500)))
            field.setAutoMinimumWidth(False)
            field.setPreferredWidth(50)
            set_help(field, help_message('data.display.field') + side + help_message('data.display.field_2'))
        self.pick_all_check = QCheckBox(tr("All"))
        self.pick_all_check.setChecked(str(self.settings.value('display/pick_all', '0')).lower() in ('1', 'true'))
        for widget in (self.pick_trail_check, self.pick_progress_check, QLabel(tr("Before:")), self.pick_before_edit, QLabel(tr("After:")), self.pick_after_edit, self.pick_all_check):
            picking.addWidget(widget)
        picking.addStretch(1)
        outer.addWidget(self.trajectory_pick_group)
        outer.addWidget(axis_group)
        outer.addWidget(metric_grid_group)
        for field in (self.pick_before_edit, self.pick_after_edit):
            self.pick_all_check.toggled.connect(lambda value, field=field: field.setEnabled(not value))
            field.setEnabled(not self.pick_all_check.isChecked())
        self.hud_group = QGroupBox(tr("HUD"))
        hud = QGridLayout(self.hud_group)
        hud.setContentsMargins(6, 5, 6, 5)
        hud.setHorizontalSpacing(5)
        hud.setVerticalSpacing(4)
        self.hud_checks, self.hud_controls = {}, {}
        self.hud_positions, self.hud_colors, self.hud_outline_colors = {}, {}, {}
        self.hud_items_button = QPushButton(tr('HUD items'))
        self.hud_items_button.clicked.connect(self.edit_hud_items)
        hud.addWidget(self.hud_items_button, 0, 0, 1, 3)
        reset = QPushButton(tr('Reset export positions'))
        reset.clicked.connect(self.reset_hud_positions)
        hud.addWidget(reset, 0, 3, 1, 5)
        self.hud_rows = {}

        def add_row(name):
            defaults = HUD_DEFAULTS.get(name, dict(HUD_DEFAULTS['frame'], position='L, T, 1'))
            check = QCheckBox(name.title())
            check.setChecked(defaults.get('enabled', True))
            check.toggled.connect(self.refresh_display)
            set_help(check, (help_message('display.hud.'+name)+'\n\n' if name in HUD_TYPES else '')+help_message('display.hud.position'))
            self.hud_checks[name] = check
            position = QLineEdit(defaults['position'], comma_separated=True)
            position.setMinimumWidth(60)
            position.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            self.hud_positions[name] = position.text()
            position.textChanged.connect(lambda _text, name=name: self.hud_position_changed(name))
            position.editingFinished.connect(lambda name=name: self.hud_position_changed(name, finish=True))
            font_size = dspin(defaults['font_size'], 1, 150)
            outline_width = dspin(2, 0, 20)
            for field in (font_size, outline_width):
                field.setAutoMinimumWidth(False)
                field.setPreferredWidth(45)
            color_btn, outline_color_btn = QPushButton(tr('Font')), QPushButton(tr('Outline'))
            color_btn.clicked.connect(lambda _checked=False, name=name: self.pick_hud_color(name))
            outline_color_btn.clicked.connect(lambda _checked=False, name=name: self.pick_hud_color(name, outline=True))
            for button, key in ((color_btn, 'color'), (outline_color_btn, 'outline_color')):
                button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
                set_help(button, help_message('display.hud.'+key))
            size_label, outline_label = QLabel(tr('Size:')), QLabel(tr('Outline:'))
            set_help(size_label, help_message('display.hud.font_size'))
            set_help(outline_label, help_message('display.hud.outline_width'))
            self.hud_controls[name] = dict(position=position, font=font_size, outline=outline_width,
                                           color_btn=color_btn, outline_color_btn=outline_color_btn)
            self.hud_colors[name], self.hud_outline_colors[name] = QColor(255, 255, 255), QColor(0, 0, 0)
            row = self.hud_rows[name] = (check, position, color_btn, size_label, font_size,
                                         outline_color_btn, outline_label, outline_width)
            if hasattr(self, '_settings_dirty_timer'):
                # Custom HUD rows can be created after the initial signal wiring.
                check.toggled.connect(self.schedule_settings_dirty_state)
                for field in (position, font_size, outline_width):
                    field.textChanged.connect(self.schedule_settings_dirty_state)
            index = hud.rowCount()
            for column, widget in enumerate(row):
                hud.addWidget(widget, index, column)
            self.update_color_button(color_btn, self.hud_colors[name])
            self.update_color_button(outline_color_btn, self.hud_outline_colors[name])

        self._add_hud_row = add_row
        for name in HUD_TYPES:
            add_row(name)
        self.set_hud_definitions(default_hud_definitions())
        hud.setColumnStretch(1, 1)
        hud.setColumnStretch(4, 1)
        hud.setColumnStretch(7, 1)
        outer.addWidget(self.hud_group)
        decoder_group = QGroupBox(tr("Decoder"))
        decoder = QGridLayout(decoder_group)
        decoder.setContentsMargins(6, 5, 6, 5)
        decoder.setHorizontalSpacing(5)
        decoder.setVerticalSpacing(4)
        self.decoder_backend_combo = QComboBox()
        self.decoder_backend_combo.addItems(["opencv", "ffmpeg"])
        self.decoder_backend_combo.setToolTip(tr("Decoder for cpu_frames, reverse playback, and exact frame reads. mpv handles native forward playback."))
        backend = str(self.settings.value("decoder/backend", "ffmpeg"))
        if backend in {"opencv", "ffmpeg"}:
            self.decoder_backend_combo.setCurrentText(backend)
        self.decoder_hwaccel_combo = ResolvedComboBox()
        hwaccel_items = ["none", "auto"]
        if sys.platform == "win32":
            hwaccel_items += ["d3d11va", "dxva2", "qsv", "cuda"]
        elif sys.platform == "darwin":
            hwaccel_items += ["videotoolbox"]
        else:
            hwaccel_items += ["cuda", "vaapi", "qsv"]
        self.decoder_hwaccel_combo.addItems(["none"] if self.software_decode_only else hwaccel_items)
        hwaccel = str(self.settings.value("decoder/hwaccel", "none"))
        if hwaccel in hwaccel_items:
            self.decoder_hwaccel_combo.setCurrentText(hwaccel)
        self.decoder_codec_combo = ResolvedComboBox()
        self.decoder_codec_combo.addItems(["auto"] if self.software_decode_only else ["auto", "cuda_auto", "h264_cuvid", "hevc_cuvid", "av1_cuvid", "vp9_cuvid", "qsv_auto", "h264_qsv", "hevc_qsv", "mpeg2_qsv", "vp9_qsv"])
        codec = str(self.settings.value("decoder/video_codec", "auto"))
        if self.decoder_codec_combo.findText(codec) >= 0:
            self.decoder_codec_combo.setCurrentText(codec)
        self.decoder_threads_spin = SimpleIntEdit()
        self.decoder_threads_spin.setRange(0, 128)
        self.decoder_threads_spin.setValue(max(0, safe_int(self.settings.value("decoder/threads", PERFORMANCE_DEFAULTS["decoder/threads"]), PERFORMANCE_DEFAULTS["decoder/threads"]) or 0))
        self.decoder_index_workers_spin = SimpleIntEdit()
        self.decoder_index_workers_spin.setRange(0, 8)
        self.decoder_index_workers_spin.setEmptyValue(0)
        self.decoder_index_workers_spin.setValue(safe_int(self.settings.value("decoder/index_workers", 0), 0) or 0)
        self.decoder_index_workers_spin.setToolTip(tr("Blank / 0 = Auto: start one segment, then adjust up to 4 workers using measured throughput and current RAM. Under memory pressure, wait before starting another segment. Manual: 1–8, still subject to RAM. Applies on the next index job."))
        self.decoder_reverse_cache_spin = SimpleIntEdit()
        self.decoder_reverse_cache_spin.setRange(0, 16384)
        self.decoder_reverse_cache_spin.setEmptyValue(0)
        self.decoder_reverse_cache_spin.setValue(safe_int(self.settings.value("decoder/reverse_cache_mib", 0), 0) or 0)
        self.decoder_reverse_cache_spin.setToolTip(tr("Reverse-frame buffer budget, 0–16384 MiB. Blank / 0 = Auto: up to 4 GiB or one eighth of RAM remaining after the system reserve. Manual requests are capped at one quarter. RAM is checked during playback; future blocks shrink under pressure. Decoder/display memory is extra."))
        self.decoder_ffmpeg_edit = QLineEdit(str(self.settings.value("decoder/ffmpeg_path", "ffmpeg")))
        self.decoder_ffmpeg_browse_btn = QPushButton(tr("Browse"))
        self.decoder_ffmpeg_browse_btn.clicked.connect(self.choose_ffmpeg_path)
        self.decoder_ffprobe_edit = QLineEdit(str(self.settings.value("decoder/ffprobe_path", "ffprobe.exe" if os.name == "nt" else "ffprobe")))
        self.decoder_ffprobe_browse_btn = QPushButton(tr("Browse"))
        self.decoder_ffprobe_browse_btn.clicked.connect(self.choose_ffprobe_path)
        self.decoder_seek_combo = QComboBox()
        self.decoder_seek_combo.addItems(["fast", "accurate"])
        self.decoder_seek_combo.setToolTip(tr("FFmpeg seeks near the indexed keyframe in fast mode and starts earlier in accurate mode. Both verify the requested picture."))
        seek_mode = str(self.settings.value("decoder/ffmpeg_seek", "fast"))
        if seek_mode in {"fast", "accurate"}:
            self.decoder_seek_combo.setCurrentText(seek_mode)
        self.render_mode_combo = QComboBox()
        render_modes = ["cpu_frames"] if self.raster_only else ["cpu_frames", "mpv_gl"]
        self.render_mode_combo.addItems(render_modes)
        render_mode = str(self.settings.value("playback/render_mode", "mpv_gl"))
        if render_mode in render_modes:
            self.render_mode_combo.setCurrentText(render_mode)
        else:
            self.render_mode_combo.setCurrentText("cpu_frames")
        for combo in [
            self.decoder_backend_combo,
            self.decoder_hwaccel_combo,
            self.decoder_codec_combo,
            self.decoder_seek_combo,
            self.render_mode_combo,
        ]:
            configure_decoder_combo(combo)
        self.render_mode_combo.currentTextChanged.connect(lambda _text: self.apply_render_mode(restart=True))
        self.render_mode_combo.currentTextChanged.connect(lambda _text: self.sync_display_control_states())
        self.decoder_backend_combo.currentTextChanged.connect(lambda _text: self.sync_display_control_states())
        self.libmpv_path_edit = QLineEdit(str(self.settings.value("playback/libmpv_path", "")))
        self.libmpv_path_browse_btn = QPushButton(tr("Browse"))
        self.libmpv_path_browse_btn.clicked.connect(self.choose_libmpv_path)
        self.native_hwaccel_combo = ResolvedComboBox()
        self.native_hwaccel_combo.addItems(["auto"]+[value for value in hwaccel_items if value not in ("auto", "qsv")])
        self.native_hwaccel_combo.setCurrentText(str(self.settings.value("decoder/native_hwaccel", "auto")))
        configure_decoder_combo(self.native_hwaccel_combo)
        self.native_hwaccel_combo.setToolTip(tr("Hardware API for libmpv forward playback. Auto keeps libmpv's safe automatic selection."))
        self.native_hwaccel_combo.currentTextChanged.connect(lambda _value:self.reload_decoder_devices(native=True))
        self.decoder_device_combo = QComboBox()
        self.decoder_device_combo.setEditable(True)
        configure_decoder_combo(self.decoder_device_combo)
        self.native_device_combo = QComboBox()
        self.native_device_combo.setEditable(True)
        configure_decoder_combo(self.native_device_combo)
        self.native_device_combo.setToolTip(tr("Select an explicit mpv hardware decoder to choose a device. D3D11VA device selection requires the portable runtime."))
        self.decoder_device_combo.setToolTip(tr("FFmpeg device: Auto or an API-specific adapter index / device path. Changing hardware API resets the device to Auto. Select an explicit API before choosing a device."))
        self.render_gpu_combo = ResolvedComboBox()
        configure_decoder_combo(self.render_gpu_combo)
        self.render_gpu_combo.addItem("Auto", "auto")
        if sys.platform == "win32":
            self.render_gpu_combo.addItem("Power saving", "low")
            self.render_gpu_combo.addItem("High performance", "high")
        elif sys.platform.startswith("linux"):
            self.render_gpu_combo.addItem("Primary GPU", "0")
            self.render_gpu_combo.addItem("Secondary GPU", "1")
        self.render_gpu_combo.setToolTip(tr("Save Decoder settings and restart to change the rendering GPU. Windows uses a per-executable preference (source runs share Python); the OS / driver makes the final choice. macOS manages GPU selection."))
        self.decoder_device_apply = QPushButton(tr("Apply"))
        self.decoder_device_apply.clicked.connect(self.apply_decoder_settings)
        self.decoder_hwaccel_combo.currentTextChanged.connect(lambda _value:self.reload_decoder_devices())
        self.gpu_status_label = QLabel()
        self.gpu_status_label.setWordWrap(True)
        self.opengl_mode_combo = ResolvedComboBox()
        self.opengl_mode_combo.addItems(["Auto", "Hardware", "Software", "Qt raster"]
                                        if sys.platform != "darwin" else ["Auto", "Hardware", "Qt raster"])
        configure_decoder_combo(self.opengl_mode_combo)
        self.opengl_mode_combo.setToolTip(tr("Auto chooses a working OpenGL renderer or Qt raster. Save and restart to switch OpenGL implementations."))
        self.opengl_mode_combo.currentTextChanged.connect(self.sync_display_control_states)
        self.preview_audio_check = QCheckBox(tr("Sound"))
        self.preview_audio_check.setToolTip(tr("Play audio during continuous forward or reverse playback, with pitch correction at different speeds."))
        self.preview_volume_spin = SimpleIntEdit()
        self.preview_volume_spin.setRange(0, 100)
        self.preview_volume_spin.setToolTip(tr("Preview volume (0–100%)"))
        self.preview_audio_check.toggled.connect(self.preview_audio_changed)
        self.indexes_btn = QPushButton(tr("Indexes…"))
        self.indexes_btn.clicked.connect(self.open_video_indexes)

        decoder.addWidget(QLabel(tr("Render:")), 0, 0)
        decoder.addWidget(self.render_mode_combo, 0, 1)
        decoder.addWidget(self.preview_audio_check, 0, 2)
        decoder.addWidget(self.preview_volume_spin, 0, 3)
        decoder.addWidget(QLabel("%"), 0, 4)
        decoder.addWidget(QLabel(tr("OpenGL*")), 1, 0)
        decoder.addWidget(self.opengl_mode_combo, 1, 1)
        decoder.addWidget(QLabel(tr("Render GPU*")), 1, 2)
        decoder.addWidget(self.render_gpu_combo, 1, 3, 1, 2)
        graphics_restart_note = QLabel(tr("* Save settings and restart to switch."))
        graphics_restart_note.setWordWrap(True)
        decoder.addWidget(graphics_restart_note, 2, 0, 1, 5)
        decoder.addWidget(QLabel(tr("mpv (forward):")), 3, 0)
        decoder.addWidget(self.native_hwaccel_combo, 3, 1)
        decoder.addWidget(QLabel(tr("Device:")), 3, 2)
        decoder.addWidget(self.native_device_combo, 3, 3)
        decoder.addWidget(QLabel(tr("FFmpeg\n(CPU / reverse)")), 4, 0)
        self.decoder_hwaccel_combo.setToolTip(tr("FFmpeg hardware decoding for cpu_frames and reverse playback."))
        decoder.addWidget(self.decoder_hwaccel_combo, 4, 1)
        decoder.addWidget(QLabel(tr("Device:")), 4, 2)
        decoder.addWidget(self.decoder_device_combo, 4, 3)
        decoder.addWidget(self.decoder_device_apply, 3, 4, 2, 1)
        decoder.addWidget(self.gpu_status_label, 5, 0, 1, 5)
        decoder.addWidget(QLabel(tr("Reverse MiB:")), 6, 0)
        decoder.addWidget(self.decoder_reverse_cache_spin, 6, 1)
        decoder.addWidget(QLabel(tr("Index workers:")), 6, 2)
        decoder.addWidget(self.decoder_index_workers_spin, 6, 3)
        decoder.addWidget(self.indexes_btn, 6, 4)
        for column in (1, 3):
            decoder.setColumnStretch(column, 1)

        self.decoder_advanced_button = QToolButton()
        self.decoder_advanced_button.setText(tr("Advanced"))
        self.decoder_advanced_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.decoder_advanced_button.setArrowType(Qt.ArrowType.RightArrow)
        self.decoder_advanced_button.setCheckable(True)
        self.decoder_advanced_panel = QWidget()
        self.decoder_advanced_panel.hide()
        advanced = QGridLayout(self.decoder_advanced_panel)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setHorizontalSpacing(5)
        advanced.setVerticalSpacing(4)
        advanced.addWidget(QLabel(tr("Frame backend:")), 0, 0)
        advanced.addWidget(self.decoder_backend_combo, 0, 1)
        self.decoder_seek_label = QLabel(tr("Seek:"))
        self.decoder_seek_label.setToolTip(self.decoder_seek_combo.toolTip())
        advanced.addWidget(self.decoder_seek_label, 0, 2)
        advanced.addWidget(self.decoder_seek_combo, 0, 3, 1, 2)
        advanced.addWidget(QLabel(tr("Threads:")), 1, 0)
        advanced.addWidget(self.decoder_threads_spin, 1, 1)
        advanced.addWidget(QLabel(tr("Codec:")), 1, 2)
        advanced.addWidget(self.decoder_codec_combo, 1, 3, 1, 2)
        for row, (label, path, browse) in enumerate((
            ("FFmpeg:", self.decoder_ffmpeg_edit, self.decoder_ffmpeg_browse_btn),
            ("FFprobe:", self.decoder_ffprobe_edit, self.decoder_ffprobe_browse_btn),
            ("libmpv library:", self.libmpv_path_edit, self.libmpv_path_browse_btn),
        ), start=2):
            advanced.addWidget(QLabel(tr(label)), row, 0)
            advanced.addWidget(path, row, 1, 1, 3)
            advanced.addWidget(browse, row, 4)
        advanced.setColumnStretch(1, 1)
        advanced.setColumnStretch(3, 1)
        self.decoder_versions_label = QLabel()
        self.decoder_versions_label.setWordWrap(True)
        self._decoder_versions = {}
        advanced.addWidget(self.decoder_versions_label, 5, 0, 1, 5)
        self.decoder_advanced_button.toggled.connect(self.toggle_decoder_advanced)
        decoder.addWidget(self.decoder_advanced_button, 7, 0, 1, 2, Qt.AlignLeft)
        decoder.addWidget(self.decoder_advanced_panel, 8, 0, 1, 5)
        from ui.color_settings import ColorControls
        self.color_controls = ColorControls(self)

        canvas_group = QGroupBox(tr("View Geometry"))
        outer.insertWidget(outer.indexOf(self.hud_group),canvas_group)
        canvas_layout = QGridLayout(canvas_group)
        canvas_layout.setContentsMargins(6, 5, 6, 5)
        canvas_layout.setHorizontalSpacing(5)
        canvas_layout.setVerticalSpacing(4)
        self.camera_canvas_fixed_video_check = QRadioButton(tr("Fixed video"))
        set_help(self.camera_canvas_fixed_video_check, tr("Keep the video fixed in the viewer. Axis and grid follow camera motion."))
        self.camera_canvas_expand_check = QRadioButton(tr("Fixed canvas"))
        set_help(self.camera_canvas_expand_check, help_message('data.display.camera_canvas_expand_check'))
        self._camera_canvas_buttons = QButtonGroup(canvas_group)
        self._camera_canvas_buttons.addButton(self.camera_canvas_fixed_video_check, 0)
        self._camera_canvas_buttons.addButton(self.camera_canvas_expand_check, 1)
        self.camera_canvas_fixed_video_check.setChecked(True)
        self._camera_canvas_buttons.idClicked.connect(lambda choice: self.set_camera_canvas_mode(
            'fixed_canvas' if choice else 'fixed_video', force=True))
        canvas_layout.addWidget(self.camera_canvas_fixed_video_check, 0, 0)
        canvas_layout.addWidget(self.camera_canvas_expand_check, 0, 1)
        self.canvas_rotate_check = QCheckBox(tr('Rotate'))
        self.canvas_angle_spin = QDoubleSpinBox()
        self.canvas_angle_spin.setRange(-180., 180.)
        self.canvas_angle_spin.setDecimals(2)
        self.canvas_angle_spin.setKeyboardTracking(False)
        self.canvas_angle_spin.setSuffix('°')
        set_help(self.canvas_rotate_check, tr('Rotate the fixed canvas clockwise for display. Source pixels and measurement axes stay unchanged.'))
        canvas_layout.addWidget(self.canvas_rotate_check, 1, 0)
        canvas_layout.addWidget(self.canvas_angle_spin, 1, 1)
        self.canvas_level_check = QCheckBox(tr('Align to Origin'))
        set_help(self.canvas_level_check, tr('Select Fixed canvas and define +X or +Y in Markers. The X axis will point right.'))
        canvas_layout.addWidget(self.canvas_level_check, 1, 2)
        self.canvas_rectify_check = QCheckBox(tr('Rectify plane'))
        canvas_layout.addWidget(self.canvas_rectify_check, 1, 3)
        self.view_geometry_hint = QLabel()
        self.view_geometry_hint.setWordWrap(True)
        self.view_geometry_hint.hide()
        canvas_layout.addWidget(self.view_geometry_hint, 2, 0, 1, 5)
        set_help(self.canvas_rectify_check, tr('Select Fixed canvas to rectify a valid 2D scale preview or applied scale. A 1D ruler cannot rectify a plane.'))
        self.canvas_rectify_check.toggled.connect(self.refresh_display)
        def rotation_mode_changed(checked, other):
            if checked:
                self.set_widget_value_quietly(other, False)
            self.refresh_display()

        canvas_layout.setColumnStretch(4, 1)
        self.canvas_level_check.toggled.connect(lambda checked: rotation_mode_changed(checked, self.canvas_rotate_check))
        self.canvas_rotate_check.toggled.connect(lambda checked: rotation_mode_changed(checked, self.canvas_level_check))
        self.canvas_angle_spin.valueChanged.connect(self.refresh_display)

        overlay_group = QGroupBox(tr("Overlay renderer"))
        overlay = QGridLayout(overlay_group)
        overlay.setContentsMargins(6, 5, 6, 5)
        overlay.setHorizontalSpacing(6)
        overlay.setVerticalSpacing(4)
        self.overlay_preview_backend_combo = ResolvedComboBox()
        self.overlay_preview_backend_combo.addItems(["Qt raster"] if self.raster_only else ["Auto", "OpenGL", "Qt raster"])
        preview_backend = str(
            self.settings.value("display/overlay_preview_backend", "OpenGL")
        ).strip()
        if preview_backend.lower() not in {
            "auto",
            "opengl",
            "cpu",
            "qt/cpu",
            "qt raster",
        }:
            preview_backend = "Auto"
        self.overlay_preview_backend_combo.setCurrentText(
            {
                "auto": "Auto",
                "opengl": "OpenGL",
                "cpu": "Qt raster",
                "qt/cpu": "Qt raster",
                "qt raster": "Qt raster",
            }[preview_backend.lower()]
        )
        set_help(self.overlay_preview_backend_combo, help_message('data.display.overlay_preview_backend_combo'))
        self.overlay_preview_backend_combo.currentTextChanged.connect(
            self.overlay_preview_backend_changed
        )
        self.overlay_export_backend_combo = ResolvedComboBox()
        self.overlay_export_backend_combo.addItems(['Auto', 'OpenGL', 'Qt raster'])
        self.overlay_export_backend_combo.setEnabled(False)
        set_help(self.overlay_export_backend_combo, help_message('export.renderer_follows'))
        self.overlay_packet_workers_spin = SimpleIntEdit()
        self.overlay_packet_workers_spin.setRange(0, max(1, os.cpu_count() or 1))
        self.overlay_packet_workers_spin.setValue(
            max(
                0,
                safe_int(
                    self.settings.value("display/overlay_packet_workers", "0"),
                    0,
                )
                or 0,
            )
        )
        self.overlay_packet_workers_spin.setPreferredWidth(38)
        set_help(self.overlay_packet_workers_spin, help_message('data.display.overlay_packet_workers_spin'))
        self.overlay_packet_prefetch_frames_spin = SimpleIntEdit()
        self.overlay_packet_prefetch_frames_spin.setRange(0, 512)
        self.overlay_packet_prefetch_frames_spin.setValue(
            max(
                0,
                min(
                    512,
                    safe_int(
                        self.settings.value(
                            "display/overlay_packet_prefetch_frames",
                            "12",
                        ),
                        12,
                    )
                    or 0,
                ),
            )
        )
        self.overlay_packet_prefetch_frames_spin.setPreferredWidth(42)
        set_help(self.overlay_packet_prefetch_frames_spin, help_message('data.display.overlay_packet_prefetch_frames_spin'))
        self.overlay_packet_cache_mib_spin = SimpleIntEdit()
        self.overlay_packet_cache_mib_spin.setRange(0, 8192)
        self.overlay_packet_cache_mib_spin.setValue(
            max(
                0,
                min(
                    8192,
                    safe_int(
                        self.settings.value("display/overlay_packet_cache_mib", PERFORMANCE_DEFAULTS["display/overlay_packet_cache_mib"]),
                        PERFORMANCE_DEFAULTS["display/overlay_packet_cache_mib"],
                    )
                    or 0,
                ),
            )
        )
        self.overlay_packet_cache_mib_spin.setPreferredWidth(52)
        set_help(self.overlay_packet_cache_mib_spin, help_message('data.display.overlay_packet_cache_mib_spin'))
        self.overlay_gpu_geometry_check = QCheckBox(tr("Geometry"))
        self.overlay_gpu_geometry_check.setChecked(
            self.setting_bool("display/overlay_gpu_geometry", True)
        )
        self.overlay_gpu_geometry_check.toggled.connect(lambda _checked: self.refresh_display())
        self.overlay_gpu_text_check = QCheckBox(tr("Text sprites"))
        self.overlay_gpu_text_check.setChecked(
            self.setting_bool("display/overlay_gpu_text", True)
        )
        self.overlay_gpu_text_check.toggled.connect(lambda _checked: self.refresh_display())
        self.overlay_gpu_trail_check = QCheckBox(tr("Trail"))
        self.overlay_gpu_trail_check.setChecked(
            self.setting_bool("display/overlay_gpu_trail", True)
        )
        self.overlay_gpu_trail_check.toggled.connect(lambda _checked: self.refresh_display())
        # The retained OpenGL renderer is the accelerated preview path. The old
        # PyTorch/OpenCV-CUDA raster compositor is intentionally removed from the
        # distributable GUI so torch remains isolated in InferenceWorker.
        self.overlay_render_mode_combo = QComboBox()
        self.overlay_render_mode_combo.addItems(["CPU"])
        self.overlay_render_mode_combo.setCurrentText("CPU")
        set_help(self.overlay_render_mode_combo, help_message('data.display.overlay_render_mode_combo'))
        self.overlay_render_mode_combo.setVisible(False)
        self.gpu_overlay_check = QCheckBox(tr("GPU overlay"))
        self.gpu_overlay_check.setChecked(False)
        self.gpu_overlay_check.setEnabled(False)
        self.gpu_overlay_check.setVisible(False)
        self.gpu_tf32_check = QCheckBox(tr("TF32"))
        self.gpu_tf32_check.setChecked(str(self.settings.value("display/gpu_allow_tf32", "1")).strip().lower() not in {"0", "false", "no", "off"})
        set_help(self.gpu_tf32_check, help_message('data.display.gpu_tf32_check'))
        self.gpu_tf32_check.toggled.connect(lambda _checked: self.apply_gpu_runtime_settings())
        self.gpu_tf32_check.setVisible(False)
        self.gpu_trail_raster_check = QCheckBox(tr("Trails"))
        self.gpu_trail_raster_check.setChecked(False)
        set_help(self.gpu_trail_raster_check, help_message('data.display.gpu_trail_raster_check'))
        self.gpu_trail_raster_check.toggled.connect(lambda _checked: self.invalidate_trail_preview_cache())
        self.gpu_trail_raster_check.setVisible(False)
        self.gpu_geometry_check = QCheckBox(tr("Boxes/points"))
        self.gpu_geometry_check.setChecked(False)
        set_help(self.gpu_geometry_check, help_message('data.display.gpu_geometry_check'))
        self.gpu_geometry_check.toggled.connect(lambda _checked: self.refresh_display())
        self.gpu_geometry_check.setVisible(False)
        self.gpu_canvas_warp_check = QCheckBox(tr("Expanded canvas"))
        self.gpu_canvas_warp_check.setChecked(False)
        set_help(self.gpu_canvas_warp_check, help_message('data.display.gpu_canvas_warp_check'))
        self.gpu_canvas_warp_check.toggled.connect(lambda _checked: self.refresh_display())
        self.gpu_canvas_warp_check.setVisible(False)
        self.gpu_overlay_controls = [
            self.gpu_trail_raster_check,
            self.gpu_geometry_check,
            self.gpu_canvas_warp_check,
        ]
        self.trail_alpha_bucket_spin = SimpleIntEdit()
        self.trail_alpha_bucket_spin.setRange(1, 64)
        self.trail_alpha_bucket_spin.setValue(max(1, min(64, safe_int(self.settings.value("display/trail_alpha_bucket_step", "16"), 16) or 16)))
        self.trail_alpha_bucket_spin.setPreferredWidth(34)
        set_help(self.trail_alpha_bucket_spin, help_message('data.display.trail_alpha_bucket_spin'))
        self.trail_alpha_bucket_spin.valueChanged.connect(lambda _value: self.apply_trail_alpha_bucket_setting())
        self.trail_color_bucket_spin = SimpleIntEdit()
        self.trail_color_bucket_spin.setRange(1, 64)
        self.trail_color_bucket_spin.setValue(max(1, min(64, safe_int(self.settings.value("display/trail_color_bucket_step", "16"), 16) or 16)))
        self.trail_color_bucket_spin.setPreferredWidth(34)
        set_help(self.trail_color_bucket_spin, help_message('data.display.trail_color_bucket_spin'))
        self.trail_color_bucket_spin.valueChanged.connect(lambda _value: self.apply_trail_color_bucket_setting())
        self.gpu_layer_cache_limit_spin = SimpleIntEdit()
        self.gpu_layer_cache_limit_spin.setRange(0, 512)
        self.gpu_layer_cache_limit_spin.setValue(max(0, min(512, safe_int(self.settings.value("display/gpu_layer_cache_limit", "32"), 32) or 0)))
        self.gpu_layer_cache_limit_spin.setPreferredWidth(42)
        set_help(self.gpu_layer_cache_limit_spin, help_message('data.display.gpu_layer_cache_limit_spin'))
        self.gpu_layer_cache_limit_spin.valueChanged.connect(lambda _value: self.apply_gpu_layer_cache_limit_setting())
        self.overlay_preview_workers_spin = SimpleIntEdit()
        self.overlay_preview_workers_spin.setRange(1, max(1, os.cpu_count() or 1))
        overlay_workers = load_overlay_worker_settings(self.settings)
        self.overlay_preview_workers_spin.setValue(overlay_workers.preview_workers)
        self.overlay_preview_workers_spin.setPreferredWidth(34)
        set_help(self.overlay_preview_workers_spin, help_message('data.display.overlay_preview_workers_spin'))
        self.overlay_export_workers_spin = SimpleIntEdit()
        self.overlay_export_workers_spin.setRange(1, max(1, os.cpu_count() or 1))
        self.overlay_export_workers_spin.setValue(overlay_workers.export_workers)
        self.overlay_export_workers_spin.setPreferredWidth(34)
        set_help(self.overlay_export_workers_spin, help_message('data.display.overlay_export_workers_spin'))
        self.overlay_preview_batch_spin = SimpleIntEdit()
        self.overlay_preview_batch_spin.setRange(1, 128)
        self.overlay_preview_batch_spin.setValue(max(1, min(128, safe_int(self.settings.value("display/overlay_preview_batch", "1"), 1) or 1)))
        self.overlay_preview_batch_spin.setPreferredWidth(38)
        set_help(self.overlay_preview_batch_spin, help_message('data.display.overlay_preview_batch_spin'))
        self.overlay_export_batch_spin = SimpleIntEdit()
        self.overlay_export_batch_spin.setRange(1, 256)
        self.overlay_export_batch_spin.setValue(max(1, min(256, safe_int(self.settings.value("display/overlay_export_batch", "24"), 24) or 24)))
        self.overlay_export_batch_spin.setPreferredWidth(42)
        set_help(self.overlay_export_batch_spin, help_message('data.display.overlay_export_batch_spin'))
        self.overlay_export_decode_queue_spin = SimpleIntEdit()
        self.overlay_export_decode_queue_spin.setRange(1, 8)
        self.overlay_export_decode_queue_spin.setValue(max(1, min(8, safe_int(self.settings.value("display/overlay_export_decode_queue", "2"), 2) or 2)))
        self.overlay_export_decode_queue_spin.setPreferredWidth(34)
        set_help(self.overlay_export_decode_queue_spin, help_message('data.display.overlay_export_decode_queue_spin'))
        self.overlay_prefetch_frames_spin = SimpleIntEdit()
        self.overlay_prefetch_frames_spin.setRange(0, 512)
        self.overlay_prefetch_frames_spin.setValue(max(0, min(512, safe_int(self.settings.value("display/overlay_prefetch_frames", "0"), 0) or 0)))
        self.overlay_prefetch_frames_spin.setPreferredWidth(42)
        set_help(self.overlay_prefetch_frames_spin, help_message('data.display.overlay_prefetch_frames_spin'))
        self.overlay_cache_layers_check = QCheckBox(tr("Cache trail layers"))
        self.overlay_cache_layers_check.setChecked(str(self.settings.value("display/overlay_cache_layers", "1")).strip().lower() not in {"0", "false", "no", "off"})
        set_help(self.overlay_cache_layers_check, help_message('data.display.overlay_cache_layers_check'))
        self.overlay_cache_layers_check.toggled.connect(lambda _checked: self.invalidate_trail_preview_cache())
        overlay.addWidget(QLabel(tr("Preview backend:")), 0, 0)
        overlay.addWidget(self.overlay_preview_backend_combo, 0, 1)
        overlay.addWidget(QLabel(tr("Packet workers:")), 0, 2)
        overlay.addWidget(self.overlay_packet_workers_spin, 0, 3)
        overlay.addWidget(QLabel(tr("OpenGL layers:")), 1, 0)
        overlay.addWidget(self.overlay_gpu_geometry_check, 1, 1)
        overlay.addWidget(self.overlay_gpu_text_check, 1, 2)
        overlay.addWidget(self.overlay_gpu_trail_check, 1, 3)
        overlay.addWidget(QLabel(tr("Packet prefetch:")), 2, 0)
        overlay.addWidget(self.overlay_packet_prefetch_frames_spin, 2, 1)
        overlay.addWidget(QLabel(tr("Packet cache MiB:")), 2, 2)
        overlay.addWidget(self.overlay_packet_cache_mib_spin, 2, 3)
        overlay.addWidget(QLabel(tr("Export backend:")), 3, 0)
        overlay.addWidget(self.overlay_export_backend_combo, 3, 1)
        overlay.addWidget(QLabel(tr("Export workers:")), 3, 2)
        overlay.addWidget(self.overlay_export_workers_spin, 3, 3)
        overlay.addWidget(QLabel(tr("Export batch:")), 4, 0)
        overlay.addWidget(self.overlay_export_batch_spin, 4, 1)
        overlay.addWidget(QLabel(tr("Export queue:")), 4, 2)
        overlay.addWidget(self.overlay_export_decode_queue_spin, 4, 3)
        self.overlay_legacy_acceleration_label = QLabel(tr("Qt raster backend:"))
        self.overlay_legacy_acceleration_label.setVisible(False)
        overlay.addWidget(self.overlay_legacy_acceleration_label, 5, 0)
        overlay.addWidget(self.overlay_render_mode_combo, 5, 1)
        overlay.addWidget(self.gpu_tf32_check, 5, 2)
        self.overlay_cuda_usage_label = QLabel(tr("Use CUDA for:"))
        self.overlay_cuda_usage_label.setVisible(False)
        overlay.addWidget(self.overlay_cuda_usage_label, 6, 0)
        overlay.addWidget(self.gpu_canvas_warp_check, 6, 1)
        overlay.addWidget(self.gpu_geometry_check, 6, 2)
        overlay.addWidget(self.gpu_trail_raster_check, 6, 3)
        self.overlay_preview_workers_label = QLabel(tr("Preview workers:"))
        overlay.addWidget(self.overlay_preview_workers_label, 7, 0)
        overlay.addWidget(self.overlay_preview_workers_spin, 7, 1)
        self.overlay_preview_batch_label = QLabel(tr("Preview batch:"))
        overlay.addWidget(self.overlay_preview_batch_label, 7, 2)
        overlay.addWidget(self.overlay_preview_batch_spin, 7, 3)
        self.overlay_trail_prefetch_label = QLabel(tr("Trail prefetch:"))
        overlay.addWidget(self.overlay_trail_prefetch_label, 8, 0)
        overlay.addWidget(self.overlay_prefetch_frames_spin, 8, 1)
        #self.overlay_cache_layers_label = QLabel("Cache trail layers:")
        #overlay.addWidget(self.overlay_cache_layers_label, 9, 0)
        overlay.addWidget(self.overlay_cache_layers_check, 8, 2, 1, 2)
        self.trail_shader_check = QCheckBox(tr('Gradient shader'))
        self.trail_shader_check.setChecked(str(self.settings.value('display/trail_shader','1')).lower() not in ('0','false','no'))
        set_help(self.trail_shader_check, help_message('data.display.trail_shader_check'))
        self.trail_shader_status = QLabel(tr('Shader: ready'))
        self.trail_shader_status.setMinimumWidth(0)
        self.trail_shader_status.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        overlay.addWidget(self.trail_shader_status,9,0,1,2)
        overlay.addWidget(self.trail_shader_check,9,2,1,2)
        self.trail_shader_check.toggled.connect(self.trail_shader_changed)
        self.overlay_preview_backend_combo.currentTextChanged.connect(self.trail_shader_changed)
        self.before_style_edit.currentTextChanged.connect(self.trail_shader_changed)
        self.after_style_edit.currentTextChanged.connect(self.trail_shader_changed)
        self.trail_before_check.toggled.connect(self.trail_shader_changed)
        self.trail_after_check.toggled.connect(self.trail_shader_changed)

        self.overlay_gpu_layer_cache_limit_label = QLabel(tr("GPU layer cache limit:"))
        self.overlay_gpu_layer_cache_limit_label.setVisible(False)
        self.gpu_layer_cache_limit_spin.setVisible(False)
        overlay.addWidget(self.overlay_gpu_layer_cache_limit_label, 9, 2)
        overlay.addWidget(self.gpu_layer_cache_limit_spin, 9, 3)
        self.overlay_trail_alpha_bucket_label = QLabel(tr("Trail alpha bucket:"))
        overlay.addWidget(self.overlay_trail_alpha_bucket_label, 10, 0)
        overlay.addWidget(self.trail_alpha_bucket_spin, 10, 1)
        self.overlay_trail_color_bucket_label = QLabel(tr("Trail color bucket:"))
        overlay.addWidget(self.overlay_trail_color_bucket_label, 10, 2)
        overlay.addWidget(self.trail_color_bucket_spin, 10, 3)
        outer.addWidget(overlay_group)
        self.apply_trail_alpha_bucket_setting(refresh=False)
        self.apply_trail_color_bucket_setting(refresh=False)
        self.apply_gpu_layer_cache_limit_setting(refresh=False)

        playback_group = QGroupBox(tr("Playback"))
        playback_layout = QHBoxLayout(playback_group)
        playback_layout.setContentsMargins(6, 5, 6, 5)
        playback_layout.setSpacing(12)
        self.playback_policy_group = QButtonGroup(self)
        self.playback_policy_group.setExclusive(True)
        self.playback_no_drop_check = QRadioButton(tr("No frame drop"))
        self.playback_correct_speed_check = QRadioButton(tr("Correct speed"))
        self.playback_policy_group.addButton(self.playback_no_drop_check)
        self.playback_policy_group.addButton(self.playback_correct_speed_check)
        playback_policy = str(
            self.settings.value("playback/frame_policy", "speed")
        ).strip().lower()
        self.playback_no_drop_check.setChecked(
            playback_policy in {"complete", "no_drop", "no-frame-drop"}
        )
        self.playback_correct_speed_check.setChecked(
            not self.playback_no_drop_check.isChecked()
        )
        set_help(self.playback_no_drop_check, help_message('data.display.playback_no_drop_check'))
        set_help(self.playback_correct_speed_check, help_message('data.display.playback_correct_speed_check'))
        self.playback_no_drop_check.toggled.connect(
            lambda checked: self.playback_frame_policy_changed("complete", checked)
        )
        self.playback_correct_speed_check.toggled.connect(
            lambda checked: self.playback_frame_policy_changed("speed", checked)
        )
        playback_layout.addWidget(self.playback_correct_speed_check)
        playback_layout.addWidget(self.playback_no_drop_check)
        playback_layout.addStretch(1)
        self.playback_rate_label = QLabel()
        set_help(self.playback_rate_label, help_message('data.display.playback_rate'))
        playback_layout.addWidget(self.playback_rate_label)
        self.playback_rate_timer = QTimer(self)
        self.playback_rate_timer.setInterval(500)
        self.playback_rate_timer.timeout.connect(self.refresh_playback_rate)
        self.playback_rate_timer.timeout.connect(self.refresh_auto_choices)
        self.playback_rate_timer.start()
        outer.addWidget(playback_group)
        outer.addWidget(decoder_group)
        outer.addWidget(self.color_controls)
        self.default_boutlist_edit = QLineEdit(str(resolve_config_path(self.settings.value("paths/default_boutlist", DEFAULT_BOUTLIST_CONFIG), DEFAULT_BOUTLIST_PATH)))
        self.auto_open_video_check = QCheckBox(tr("Auto open corresponding file"))
        self.auto_open_video_check.setChecked(str(self.settings.value("paths/auto_open_video", "1")).lower() not in {"0", "false", "no"})
        self.default_boutlist_browse_btn = QPushButton(tr("Browse"))
        self.default_boutlist_browse_btn.clicked.connect(self.choose_default_boutlist)
        outer.addWidget(self._build_boutlist_fields_group())

        others_group = QGroupBox(tr("Others"))
        others = QGridLayout(others_group)
        others.setContentsMargins(6, 5, 6, 5)
        self.ui_window_width_spin = SimpleIntEdit()
        self.ui_window_height_spin = SimpleIntEdit()
        self.ui_right_width_spin = SimpleIntEdit()
        self.ui_info_height_spin = SimpleIntEdit()
        for widget, value in [
            (self.ui_window_width_spin, self.width()),
            (self.ui_window_height_spin, self.height()),
            (self.ui_right_width_spin, safe_int(self.settings.value("ui/right_panel_width", "550"), 550) or 550),
            (self.ui_info_height_spin, safe_int(self.settings.value("ui/info_panel_height", "240"), 240) or 240),
        ]:
            widget.setRange(80, 10000)
            widget.setValue(max(80, int(value)))
            default_width = max(24, int(widget.sizeHint().width() * 0.25))
            widget.setPreferredWidth(default_width)
            widget.setAutoMinimumWidth(False)
        self.selection_arrow_check = QCheckBox(tr("Point to Selection"))
        self.selection_arrow_check.setChecked(str(self.settings.value("display/selection_arrow", "1")).lower() not in {"0", "false", "no"})
        self.selection_arrow_check.toggled.connect(self.selection_arrow_options_changed)
        self.selection_arrow_always_check = QCheckBox(tr("Keep arrow visible"))
        self.selection_arrow_always_check.setChecked(str(self.settings.value("display/selection_arrow_always", "0")).lower() not in {"0", "false", "no"})
        self.selection_arrow_always_check.toggled.connect(self.selection_arrow_options_changed)
        self.seek_preview_check=QCheckBox(tr('Seek preview'))
        self.seek_preview_check.setChecked(self.setting_bool('display/seek_preview_enabled',True))
        self.seek_preview_width=SimpleIntEdit()
        self.seek_preview_width.setRange(80,999)
        self.seek_preview_width.setValue(safe_int(self.settings.value('display/seek_preview_width','240'),240) or 240)
        self.seek_preview_width.setPreferredWidth(50)
        self.seek_preview_width_label=QLabel(tr('Width px:'))
        set_help(self.seek_preview_check,help_message('display.seek_preview'))
        set_help(self.seek_preview_width_label,help_message('display.seek_preview_width'))
        self.seek_preview_check.toggled.connect(self.seek_preview_options_changed)
        self.seek_preview_width.valueChanged.connect(self.seek_preview_options_changed)
        self.recovery_enabled_check = QCheckBox(tr("Recovery"))
        self.recovery_enabled_check.setChecked(self._recovery_enabled)
        self.recovery_enabled_check.toggled.connect(self.recovery_settings_changed)
        self.recovery_dir_edit = QLineEdit(
            str(self.settings.value("paths/recovery_dir", collapse_portable_path(DEFAULT_RECOVERY_DIR)))
        )
        self.recovery_dir_edit.editingFinished.connect(self.recovery_settings_changed)
        self.recovery_dir_browse_btn = QPushButton(tr("Browse"))
        self.recovery_dir_browse_btn.clicked.connect(lambda: self.choose_runtime_directory("recovery"))
        self.recovery_snapshot_btn = QPushButton(tr("Snapshot"))
        set_help(self.recovery_snapshot_btn, help_message('data.display.recovery_snapshot_btn'))
        self.recovery_snapshot_btn.clicked.connect(lambda: self.schedule_recovery_snapshot("manual"))
        self.recovery_save_as_btn = QPushButton(tr("Save as..."))
        set_help(self.recovery_save_as_btn, help_message('data.display.recovery_save_as_btn'))
        self.recovery_save_as_btn.clicked.connect(self.save_recovery_snapshot_as)
        self.recovery_open_btn = QPushButton(tr("Open..."))
        set_help(self.recovery_open_btn, help_message('data.display.recovery_open_btn'))
        self.recovery_open_btn.clicked.connect(self.open_recovery_snapshot)
        self.compact_save_check = CyclicTriStateCheckBox(tr('Compact save'))
        set_help(self.compact_save_check, tr('Unchecked keeps Undo/Redo for a complete SQLite result. Partly checked keeps the edit log and audit. Checked saves only required data. CSV is always compact.'))
        self.save_target_only_check = QCheckBox(tr('Target only'))
        set_help(self.save_target_only_check, help_message('operations.metadata.target_only'))
        self.save_target_only_check.toggled.connect(lambda checked: setattr(self, 'save_target_only', bool(checked)))
        self.verify_review_btn = QPushButton(tr('Verify'))
        set_help(self.verify_review_btn, help_message('types.verify'))
        self.verify_review_btn.clicked.connect(lambda: self.show_review_verification_dialog())
        self.idle_layer_cache_check = QCheckBox(tr("Idle layer cache"))
        self.idle_layer_cache_check.setChecked(str(self.settings.value("display/idle_layer_cache", "1")).strip().lower() not in {"0", "false", "no", "off"})
        self.idle_layer_cache_check.toggled.connect(self.idle_layer_cache_settings_changed)
        self.overlay_cache_dir_edit = QLineEdit(
            str(self.settings.value("paths/overlay_cache_dir", collapse_portable_path(DEFAULT_LAYER_CACHE_DIR)))
        )
        self.overlay_cache_dir_edit.editingFinished.connect(self.idle_layer_cache_settings_changed)
        self.overlay_cache_dir_browse_btn = QPushButton(tr("Browse"))
        self.overlay_cache_dir_browse_btn.clicked.connect(lambda: self.choose_runtime_directory("overlay_cache"))
        self.idle_layer_cache_frames_spin = SimpleIntEdit()
        self.idle_layer_cache_frames_spin.setRange(0, 64)
        self.idle_layer_cache_frames_spin.setValue(max(0, safe_int(self.settings.value("display/idle_layer_cache_frames", "4"), 4) or 0))
        self.idle_layer_cache_frames_spin.valueChanged.connect(self.idle_layer_cache_settings_changed)
        self.idle_layer_cache_mb_spin = SimpleIntEdit()
        self.idle_layer_cache_mb_spin.setRange(32, 16384)
        self.idle_layer_cache_mb_spin.setValue(max(32, safe_int(self.settings.value("display/idle_layer_cache_mb", PERFORMANCE_DEFAULTS["display/idle_layer_cache_mb"]), PERFORMANCE_DEFAULTS["display/idle_layer_cache_mb"]) or 32))
        self.idle_layer_cache_mb_spin.valueChanged.connect(self.idle_layer_cache_settings_changed)
        self.clear_layer_cache_btn = QPushButton(tr("Clear cache"))
        self.clear_layer_cache_btn.clicked.connect(self.clear_idle_layer_cache)

        self.sync_ui_geometry_btn = QPushButton(tr("Sync"))
        self.sync_ui_geometry_btn.clicked.connect(self.sync_ui_geometry_controls)
        self.save_display_settings_btn = QPushButton(tr("Save settings"))
        self.save_display_settings_btn.clicked.connect(self.save_display_settings)
        for widget in [self.ui_window_width_spin, self.ui_window_height_spin, self.ui_info_height_spin]:
            widget.valueChanged.connect(self.apply_ui_geometry_from_controls)
        self.ui_right_width_spin.valueChanged.connect(self.apply_right_panel_width)
        others.addWidget(QLabel(tr("UI size:")), 1, 0)
        others.addWidget(QLabel(tr("Right panel W:")), 1, 1, alignment=Qt.AlignRight)
        others.addWidget(self.ui_right_width_spin, 1, 2)
        others.addWidget(QLabel(tr("Info panel H:")), 1, 3, alignment=Qt.AlignRight)
        others.addWidget(self.ui_info_height_spin, 1, 4)
        others.addWidget(QLabel(tr("Window W/H:")), 2, 1, alignment=Qt.AlignRight)
        others.addWidget(self.ui_window_width_spin, 2, 2)
        others.addWidget(self.ui_window_height_spin, 2, 3)
        others.addWidget(self.sync_ui_geometry_btn, 2, 4)
        from ui.class_catalog import ClassCatalogEditor
        self.class_catalog_editor=ClassCatalogEditor(self)
        others.addWidget(QLabel(tr('Classes:')),0,0,alignment=Qt.AlignLeft|Qt.AlignTop)
        others.addWidget(self.class_catalog_editor,0,1,1,4)
        self.language_combo = _LanguageComboBox(self.reload_language_choices)
        self.language_combo.setProperty('translateChoices', False)
        self.language_combo.addItem('English', 'en')
        app = QApplication.instance()
        language = getattr(app, '_reviewer_language', 'en')
        if language != 'en':
            self.language_combo.addItem(app._reviewer_language_label, language)
        self.language_combo.activated.connect(self.apply_ui_language)
        self.language_browse_btn = QPushButton(tr('Browse'))
        self.language_browse_btn.clicked.connect(self.browse_ui_language)
        others.addWidget(QLabel(tr('Language:')), 3, 0)
        others.addWidget(self.language_combo, 3, 1, 1, 3)
        others.addWidget(self.language_browse_btn, 3, 4)
        others.addWidget(QLabel(tr('Theme:')), 4, 0)
        self.theme_combo=QComboBox()
        self.theme_combo.addItem('Follow system','system')
        self.theme_combo.addItem('Light','light')
        self.theme_combo.addItem('Dark','dark')
        self.theme_combo.currentIndexChanged.connect(self.apply_ui_theme)
        others.addWidget(self.theme_combo, 4, 1, 1, 4)
        others.addWidget(QLabel(tr("Accessibility:")), 5, 0)
        others.addWidget(self.selection_arrow_check, 5, 1, 1, 2)
        others.addWidget(self.selection_arrow_always_check, 5, 3, 1, 2, alignment=Qt.AlignRight)
        others.addWidget(self.seek_preview_check, 6, 1, 1, 2)
        others.addWidget(self.seek_preview_width_label, 6, 3, alignment=Qt.AlignRight)
        others.addWidget(self.seek_preview_width, 6, 4)
        self.mcp_enable_check = QCheckBox(tr("Enable"))
        self.mcp_enable_check.setChecked(self.setting_bool("ui/mcp_enabled", True))
        self.mcp_status = QLabel(tr("Disconnected"))
        self.mcp_btn = QPushButton(tr("Details"))
        for widget in (self.mcp_enable_check, self.mcp_status, self.mcp_btn):
            widget.setProperty("reviewerLocalOnly", True)
        others.addWidget(QLabel("MCP:"), 7, 0)
        others.addWidget(self.mcp_enable_check, 7, 1)
        others.addWidget(self.mcp_status, 7, 2, 1, 2)
        others.addWidget(self.mcp_btn, 7, 4)
        others.addWidget(QLabel(tr("Save:")), 8, 0)
        others.addWidget(self.compact_save_check, 8, 1, 1, 2)
        others.addWidget(self.save_target_only_check, 8, 3)
        others.addWidget(self.verify_review_btn, 8, 4)
        others.addWidget(self.idle_layer_cache_check, 9, 0)
        others.addWidget(self.overlay_cache_dir_edit, 9, 1, 1, 3)
        others.addWidget(self.overlay_cache_dir_browse_btn, 9, 4)
        others.addWidget(QLabel(tr("Idle frames:")), 10, 0)
        others.addWidget(self.idle_layer_cache_frames_spin, 10, 1)
        others.addWidget(QLabel(tr("Cache MB:")), 10, 2, alignment=Qt.AlignRight)
        others.addWidget(self.idle_layer_cache_mb_spin, 10, 3)
        others.addWidget(self.clear_layer_cache_btn, 10, 4)
        others.addWidget(self.recovery_enabled_check, 11, 0)
        others.addWidget(self.recovery_dir_edit, 11, 1, 1, 2)
        others.addWidget(self.recovery_dir_browse_btn, 11, 3)
        others.addWidget(self.recovery_snapshot_btn, 11, 4)
        others.addWidget(QLabel(tr("Manual snapshot:")), 12, 1, 1, 2, alignment=Qt.AlignRight)
        self.build_indexes_btn = QPushButton(tr("Build indexes"))
        self.build_indexes_btn.clicked.connect(self.open_video_indexes)
        others.addWidget(self.build_indexes_btn, 12, 0)
        others.addWidget(self.recovery_save_as_btn, 12, 3)
        others.addWidget(self.recovery_open_btn, 12, 4)
        outer.addWidget(others_group)
        save_row = QHBoxLayout()
        self.unsaved_settings_label = QLabel('')
        self.unsaved_settings_label.setMinimumWidth(0)
        self.unsaved_settings_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.settings_scope_combo = QComboBox()
        self.settings_scope_combo.addItems(['All'] + DISPLAY_SETTINGS_GROUPS)
        set_help(self.settings_scope_combo, help_message('data.display.settings_scope'))
        save_row.addWidget(self.unsaved_settings_label, 1)
        save_row.addWidget(self.settings_scope_combo)
        self.reset_display_settings_btn = QPushButton(tr('Reset'))
        set_help(self.reset_display_settings_btn, tr('Restore saved settings for the selected scope. Keep unsaved changes in other groups.'))
        self.reset_display_settings_btn.clicked.connect(self.reset_display_settings)
        save_row.addWidget(self.reset_display_settings_btn)
        save_row.addWidget(self.save_display_settings_btn)
        outer.addLayout(save_row)

        self.load_display_settings_from_ini()
        for combo in (self.decoder_hwaccel_combo, self.decoder_codec_combo, self.overlay_preview_backend_combo):
            combo.currentTextChanged.connect(self.refresh_auto_choices)
        self.refresh_auto_choices()
        outer.addStretch(1)
        scroll.setWidget(tab)
        return scroll

    def preview_decoder_options(self):
        return dict(backend=self.decoder_backend_combo.currentText(),
                    hwaccel=self.decoder_hwaccel_combo.currentText(),
                    ffmpeg_seek=self.decoder_seek_combo.currentText(),
                    ffmpeg_path=self.decoder_ffmpeg_edit.text(),
                    ffprobe_path=self.decoder_ffprobe_edit.text(),
                    video_codec=self.decoder_codec_combo.currentText(),
                    device=self.decoder_device_value(), threads=self.decoder_threads_spin.value(),
                    report_hw_fallback=self.decoder_fallback_queue.put)

    def decoder_device_value(self, *, native=False):
        combo = self.native_device_combo if native else self.decoder_device_combo
        if combo.currentText() == combo.itemText(combo.currentIndex()):
            return str(combo.currentData() or "auto")
        return combo.currentText().strip() or "auto"

    def reload_decoder_devices(self, value="auto", *, native=False):
        from media.gpu import decode_devices
        combo = self.native_device_combo if native else self.decoder_device_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("Auto", "auto")
        hw = self.native_hwaccel_combo.currentText() if native else self.decoder_hwaccel_combo.currentText()
        devices = decode_devices(hw) if not (native and hw in ("qsv", "dxva2")) else []
        for device, name in devices:
            combo.addItem(device+": "+name, device)
        selected = combo.findData(str(value))
        if selected >= 0:
            combo.setCurrentIndex(selected)
        else:
            combo.setEditText(str(value))
        self.update_decoder_device_states()
        combo.blockSignals(False)

    def update_decoder_device_states(self):
        native = self.render_mode() == "mpv_gl" and not self.raster_only
        hw = self.native_hwaccel_combo.currentText()
        renderer = self.mpv_gl_renderer
        supported = hw in ("cuda", "vaapi") or (hw == "d3d11va" and (
            renderer is None or renderer.get_string_property("option-info/d3d11-decode-device/type")))
        self.native_device_combo.setEnabled(native and bool(supported))
        self.decoder_device_combo.setEnabled(
            not self.software_decode_only and self.decoder_backend_combo.currentText() == "ffmpeg"
            and self.decoder_hwaccel_combo.currentText() in ("d3d11va", "dxva2", "cuda", "vaapi", "qsv"))

    def preview_audio_changed(self, *_args):
        self.preview_audio.configure()
        self.sync_display_control_states()

    def apply_decoder_settings(self):
        self.reload_preview_decoders()
        if self.decoder_advanced_button.isChecked():
            self.probe_decoder_versions()
        if self.opengl_mode_combo.currentText().lower() != self.startup_opengl_mode:
            self.statusBar().showMessage(tr("Save Decoder settings and restart to change OpenGL mode."), 6000)

    def toggle_decoder_advanced(self, expanded):
        self.decoder_advanced_button.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.decoder_advanced_panel.setVisible(expanded)
        if expanded:
            self.probe_decoder_versions()

    def probe_decoder_versions(self):
        from media.decoding import resolve_ffmpeg_executable, resolve_ffprobe_executable

        ffmpeg = resolve_ffmpeg_executable(self.decoder_ffmpeg_edit.text())
        ffprobe = resolve_ffprobe_executable(self.decoder_ffprobe_edit.text(), ffmpeg)
        versions = self._decoder_versions = {}

        def finished(name, process, code):
            if versions is self._decoder_versions:
                words = bytes(process.readAllStandardOutput()).decode("utf-8", errors="replace").split()
                versions[name] = words[2] if code == 0 and words[1:2] == ["version"] and len(words) > 2 else ""
                self.update_decoder_version_text()
            process.deleteLater()

        for name, executable in (("FFmpeg", ffmpeg), ("FFprobe", ffprobe)):
            versions[name] = None if executable else ""
            if not executable:
                continue
            process = QProcess(self.decoder_advanced_panel)
            timeout = QTimer(process)
            timeout.setSingleShot(True)
            timeout.timeout.connect(process.kill)
            process.finished.connect(lambda code, _status, n=name, p=process: finished(n, p, code))
            process.errorOccurred.connect(lambda error, n=name, p=process:
                finished(n, p, -1) if error == QProcess.ProcessError.FailedToStart else None)
            process.start(str(executable), ["-version"])
            timeout.start(4000)
        self.update_decoder_version_text()

    def update_decoder_version_text(self):
        renderer = self.mpv_gl_renderer or self.preview_audio.player
        versions = dict(self._decoder_versions)
        versions["libmpv"] = (renderer.get_string_property("mpv-version") or tr("not reported")
                              if renderer is not None else tr("not loaded"))
        text = " · ".join(f"{name} {version or tr('unavailable' if version == '' else 'pending')}"
                          for name, version in versions.items())
        if self.decoder_versions_label.text() != text:
            self.decoder_versions_label.setText(text)

    def open_video_indexes(self):
        from ui.video_index_dialog import VideoIndexDialog
        dialog = getattr(self, "video_index_dialog", None)
        if dialog is None:
            dialog = self.video_index_dialog = VideoIndexDialog(self)
        dialog.show()
        dialog.raise_()

    def refresh_auto_choices(self, *_args) -> None:
        while not self.decoder_fallback_queue.empty():
            path, requested, reason = self.decoder_fallback_queue.get_nowait()
            self.show_decode_fallback(path, "FFmpeg", requested, reason)
        canvas = getattr(self, 'canvas', None)
        if getattr(self, 'overlay_gl_disabled_for_session', False):
            preview = 'Qt raster'
        elif canvas is not None and canvas.gl_overlay_renderer.initialized:
            preview = 'OpenGL'
        else:
            preview = 'pending'
        for combo in (self.overlay_preview_backend_combo, self.overlay_export_backend_combo):
            combo.setResolution('auto', preview)
        renderer_name = getattr(canvas, "render_gpu_name", "")
        actual = renderer_name or ("Qt raster" if self.raster_only else tr("pending"))
        self.render_gpu_combo.setResolution("Auto", actual)
        path = self.session.video_path
        request = (str(path), self.decoder_hwaccel_combo.currentText(), self.decoder_codec_combo.currentText())
        runtime_request, info = getattr(self, "decoder_runtime_info", (None, {}))
        if runtime_request != request or self.decoder_backend_combo.currentText() != "ffmpeg":
            info = {}
        native = self.mpv_gl_renderer if self.native_playback_enabled() else None
        hw = native.active_video_decoder(path) if native is not None else info.get("hwaccel", "")
        if native is not None and hw == "no":
            requested_hw = native.get_string_property("hwdec")
            if requested_hw and requested_hw != "no" and not requested_hw.startswith("auto"):
                self.show_decode_fallback(path, "mpv", requested_hw,
                    tr("mpv reports that this video is using software decoding.")
                    + "\n" + tr("Runtime library: {path} ({version})", path=native.dll_path,
                                 version=native.get_string_property("mpv-version")))
        hw_label = tr("software") if hw in ("no", "none") else hw
        native_status = (hw_label or tr("pending")) if native is not None else (
            tr("no video") if path is None else tr("not in use"))
        self.native_hwaccel_combo.setResolution("auto", native_status)
        device = info.get("device") or tr("Auto (not reported)")
        if native is not None:
            from media.gpu import decode_devices
            api = {"d3d11va-copy":"d3d11va", "dxva2-copy":"dxva2", "nvdec-copy":"cuda"}.get(hw, hw)
            option = {"d3d11va-copy": "d3d11-decode-device", "nvdec-copy": "cuda-decode-device",
                      "nvdec": "cuda-decode-device", "vaapi-copy": "vaapi-device"}.get(hw)
            selected = native.get_string_property("options/" + option) if option else ""
            selected = selected or "auto"
            device = dict(decode_devices(api)).get(selected, selected) if selected != "auto" else tr("Auto (not reported)")
        active_decoder = hw_label or tr("pending")
        if device != tr("Auto (not reported)"):
            active_decoder += f" / {device}"
        elif hw not in ("", "none", "no"):
            active_decoder += f" / {tr('device not reported')}"
        mpv_status = active_decoder if native is not None else native_status
        ffmpeg_status = (tr("no video") if path is None else tr("not in use") if native is not None
                         else active_decoder if self.decoder_backend_combo.currentText() == "ffmpeg" else "OpenCV")
        self.gpu_status_label.setText(tr("Active render: {render}\nmpv: {mpv} · FFmpeg: {ffmpeg}",
                                         render=actual, mpv=mpv_status, ffmpeg=ffmpeg_status))
        from media.gpu import software_opengl
        using_software_gl = software_opengl(renderer_name)
        hardware = renderer_name.split("/")[0] if not using_software_gl else ""
        gl_mode = ("Qt raster" if self.raster_only else "Software" if using_software_gl
                   else hardware or "pending")
        self.opengl_mode_combo.setResolution("auto", gl_mode)
        self.opengl_mode_combo.setResolution("hardware", hardware)
        if self.decoder_advanced_button.isChecked():
            self.update_decoder_version_text()
        self.update_decoder_device_states()
        self.color_controls.refresh_info()
        inactive = self.decoder_backend_combo.currentText() != 'ffmpeg' or self.native_playback_enabled()
        for combo, field, choices in ((self.decoder_hwaccel_combo, 'hwaccel', ('auto',)),
                                       (self.decoder_codec_combo, 'codec', ('auto', 'cuda_auto', 'qsv_auto'))):
            for choice in choices:
                detail = 'no video' if path is None else 'not in use' if inactive or combo.currentText() != choice else 'pending'
                if path is not None and not inactive and combo.currentText() == choice:
                    detail = info.get(field, 'pending')
                    if field == 'hwaccel' and detail == 'none':
                        detail = 'software'
                combo.setResolution(choice, detail)

    def reload_language_choices(self, language):
        from app.i18n import available_languages

        combo = self.language_combo
        blocked = combo.blockSignals(True)
        try:
            combo.clear()
            for code, name in available_languages():
                combo.addItem(name, code)
            index = combo.findData(language)
            combo.setCurrentIndex(index if index >= 0 else combo.findData('en'))
        finally:
            combo.blockSignals(blocked)

    def browse_ui_language(self):
        from app.i18n import catalogue_directory, catalogue_paths, is_catalogue_code, parse_catalogue, write_language_file

        directory = catalogue_directory()
        filename, _ = get_open_file_name(self, 'Choose language file',
                                        str(directory if directory.is_dir() else directory.parent), 'JSON files (*.json)')
        if not filename:
            return
        source = Path(filename)
        try:
            data = source.read_bytes()
            if source.suffix.casefold() != '.json' or not is_catalogue_code(source.stem) or not parse_catalogue(data):
                QMessageBox.warning(self, tr('Invalid language file'),
                                    tr('Choose a UTF-8 JSON file with usable translations. The names en.json and languages.json are reserved.'))
                return
            installed = catalogue_paths().get(source.stem)
            target = installed if installed is not None and installed.parent == directory else directory / source.with_suffix('.json').name
            previous = target.read_bytes() if target.is_file() else None
            if previous != data:
                if previous is not None and QMessageBox.question(
                    self, tr('Replace language file?'),
                    tr('Replace the installed language file {v0}?', v0=target.name),
                ) != QMessageBox.StandardButton.Yes:
                    return
                write_language_file(target, data)
        except OSError as exc:
            QMessageBox.warning(self, tr('Language import failed'), str(exc))
            return
        self.reload_language_choices(target.stem)
        self.apply_ui_language()

    def cycle_ui_language(self):
        combo = self.language_combo
        self.reload_language_choices(combo.currentData())
        combo.setCurrentIndex((combo.currentIndex() + 1) % combo.count())
        self.apply_ui_language()

    def cycle_ui_theme(self):
        combo = self.theme_combo
        combo.setCurrentIndex(combo.findData('dark' if combo.currentData() == 'light' else 'light'))

    def apply_ui_theme(self, *_args):
        from app.settings import apply_ui_theme
        apply_ui_theme(QApplication.instance(),self.theme_combo.currentData())

    def apply_ui_language(self, *_args):
        from app.i18n import install
        app = QApplication.instance()
        install(app, self.language_combo.currentData())
        if app._reviewer_language != self.language_combo.currentData():
            self.reload_language_choices(app._reviewer_language)
        if app._reviewer_language_error:
            self.statusBar().showMessage(app._reviewer_language_error, 12000)
        if hasattr(self, 'frame_units_combo'):
            self.update_navigation_units()
        if hasattr(self, '_saved_display_values'):
            self.refresh_settings_dirty_state()
        self.update_file_panel()
        self.update_marker_table()
        self.invalidate_trail_preview_cache()

    def _build_trail_group(self, which: str) -> QGroupBox:
        title = "Trail before" if which == "before" else "Trail after"
        group = QGroupBox(tr(title))
        layout = QGridLayout(group)
        layout.setContentsMargins(6, 5, 6, 5)
        layout.setHorizontalSpacing(5)
        layout.setVerticalSpacing(4)

        enable = QCheckBox(tr("Enable"))
        style = QComboBox()
        style.addItems(["solid", "dot", "dash", "dashdot", "wave"])
        style.setCurrentText("solid" if which == "before" else "dot")
        style.setFixedWidth(76)
        apply_all = QCheckBox(tr("Unique color"))
        start_color_btn = QPushButton(tr("near color"))
        end_color_btn = QPushButton(tr("far color"))
        start_alpha = SimpleIntEdit()
        end_alpha = SimpleIntEdit()
        start_width = SimpleFloatEdit()
        end_width = SimpleFloatEdit()
        frames_spin = SimpleIntEdit()
        frames_all = QCheckBox(tr("all"))
        simple_check = QCheckBox(tr("simple"))
        far_hsv_s = QLineEdit("0")
        far_hsv_v = QLineEdit("0")
        for edit in [start_alpha, end_alpha, start_width, end_width, frames_spin]:
            edit.setMaximumWidth(54)
            edit.textEdited.connect(self.refresh_display)
        for edit in [far_hsv_s, far_hsv_v]:
            edit.setValidator(QIntValidator(-255, 255, edit))
            edit.setMaximumWidth(54)
            edit.textEdited.connect(self.refresh_display)
        for widget, value, lo, hi in [
            (start_alpha, 200, 1, 255),
            (end_alpha, 100, 1, 255),
            (frames_spin, 500, 1, 100000),
        ]:
            widget.setRange(lo, hi)
            widget.setValue(value)
            widget.valueChanged.connect(self.refresh_display)
        for widget, value in [(start_width, 10.0), (end_width, 2.0)]:
            widget.setRange(0.0, 16.0)
            widget.setDecimals(1)
            widget.setSingleStep(0.5)
            widget.setValue(value)
            widget.setBaseMinimumWidth(42)
            widget.valueChanged.connect(self.refresh_display)
        ids_edit = QLineEdit(comma_separated=True)
        range_edit = QLineEdit(str(self.settings.value(f'display/trail_{which}_frame_ranges', '') or ''), comma_separated=True)
        range_edit.setPlaceholderText(tr('All frames, or 100-300, 500-800'))
        set_help(range_edit, help_message('data.display.trail_frame_ranges'))
        range_edit.editingFinished.connect(self.invalidate_trail_preview_cache)
        setattr(self, which+'_trail_range_edit', range_edit)
        far_at = QLineEdit()
        far_at.setMinimumWidth(0)
        far_at.setMaximumWidth(54)
        far_at.setValidator(QIntValidator(1, 2147483647, far_at))
        far_at.setPlaceholderText(tr('Auto'))
        far_label = QLabel(tr('Far at:'))
        far_help = tr('Frame distance that reaches the far color, opacity and width. Blank: Auto uses Frames, or the shared farthest frame of the displayed IDs when All is enabled. Beyond this distance, the far style stays constant.')
        set_help(far_at, far_help)
        set_help(far_label, far_help)
        far_at.textChanged.connect(self.trail_shader_changed)
        far_at.editingFinished.connect(lambda mode=which, edit=far_at: edit.setText(str(self.trail_far_at(mode) or '')))
        setattr(self, which+'_trail_far_at_edit', far_at)
        setattr(self, which+'_trail_far_at_label', far_label)
        ids_edit.setPlaceholderText(tr("IDs, e.g. 12, 107, 200-203"))
        all_btn = QCheckBox(tr("All IDs"))
        pin_btn = QPushButton(tr("Pin selected"))
        clear_btn = QPushButton(tr("Clear selected"))

        enable.stateChanged.connect(self.refresh_display)
        apply_all.stateChanged.connect(lambda _state, mode=which: self.sync_trail_control_states(mode))
        apply_all.stateChanged.connect(self.refresh_display)
        frames_all.stateChanged.connect(lambda _state, mode=which: self.trail_frames_all_changed(mode))
        simple_check.stateChanged.connect(lambda _state, mode=which: self.trail_simple_changed(mode))
        style.currentTextChanged.connect(self.refresh_display)
        ids_edit.textEdited.connect(lambda _text, mode=which: self.persistent_trails_text_changed(mode))
        ids_edit.editingFinished.connect(lambda mode=which: self.normalize_persistent_trail_text(mode))
        start_color_btn.clicked.connect(lambda _checked=False, mode=which, end=False: self.pick_trail_color(mode, end=end))
        end_color_btn.clicked.connect(lambda _checked=False, mode=which, end=True: self.pick_trail_color(mode, end=end))
        all_btn.stateChanged.connect(lambda _state, mode=which: self.trail_all_ids_changed(mode))
        pin_btn.clicked.connect(lambda _checked=False, mode=which: self.pin_selected_trails(mode))
        clear_btn.clicked.connect(lambda _checked=False, mode=which: self.clear_persistent_trails(mode))

        if which == "before":
            self.trail_before_check = enable
            self.before_style_edit = style
            self.before_apply_color_all_check = apply_all
            self.before_start_color_btn = start_color_btn
            self.before_end_color_btn = end_color_btn
            self.before_start_alpha_spin = start_alpha
            self.before_end_alpha_spin = end_alpha
            self.before_start_width_spin = start_width
            self.before_end_width_spin = end_width
            self.before_trail_frames_spin = frames_spin
            self.before_trail_frames_all_check = frames_all
            self.before_trail_simple_check = simple_check
            self.before_far_hsv_s_edit = far_hsv_s
            self.before_far_hsv_v_edit = far_hsv_v
            self.before_persistent_trail_edit = ids_edit
            self.before_all_trail_btn = all_btn
            self.before_pin_trail_btn = pin_btn
            self.before_clear_trail_btn = clear_btn
        else:
            self.trail_after_check = enable
            self.after_style_edit = style
            self.after_apply_color_all_check = apply_all
            self.after_start_color_btn = start_color_btn
            self.after_end_color_btn = end_color_btn
            self.after_start_alpha_spin = start_alpha
            self.after_end_alpha_spin = end_alpha
            self.after_start_width_spin = start_width
            self.after_end_width_spin = end_width
            self.after_trail_frames_spin = frames_spin
            self.after_trail_frames_all_check = frames_all
            self.after_trail_simple_check = simple_check
            self.after_far_hsv_s_edit = far_hsv_s
            self.after_far_hsv_v_edit = far_hsv_v
            self.after_persistent_trail_edit = ids_edit
            self.after_all_trail_btn = all_btn
            self.after_pin_trail_btn = pin_btn
            self.after_clear_trail_btn = clear_btn

        self.update_color_button(start_color_btn, self.before_start_color if which == "before" else self.after_start_color)
        self.update_color_button(end_color_btn, self.before_end_color if which == "before" else self.after_end_color)

        layout.addWidget(enable, 0, 0)
        layout.addWidget(QLabel(tr("Style:")), 0, 1, alignment=Qt.AlignRight)
        layout.addWidget(style, 0, 2)
        layout.addWidget(apply_all, 0, 3, 1, 2, alignment=Qt.AlignRight)
        layout.addWidget(simple_check, 1, 0)
        layout.addWidget(QLabel(tr("Frames:")), 1, 1, alignment=Qt.AlignRight)
        layout.addWidget(frames_spin, 1, 2)
        layout.addWidget(frames_all, 1, 3, 1, 2, alignment=Qt.AlignCenter)
        layout.addWidget(start_color_btn, 2, 0)
        layout.addWidget(QLabel(tr("alpha:")), 2, 1, alignment=Qt.AlignRight)
        layout.addWidget(start_alpha, 2, 2)
        layout.addWidget(QLabel(tr("width:")), 2, 3, alignment=Qt.AlignRight)
        layout.addWidget(start_width, 2, 4)
        layout.addWidget(end_color_btn, 3, 0)
        layout.addWidget(QLabel(tr("alpha:")), 3, 1, alignment=Qt.AlignRight)
        layout.addWidget(end_alpha, 3, 2)
        layout.addWidget(QLabel(tr("width:")), 3, 3, alignment=Qt.AlignRight)
        layout.addWidget(end_width, 3, 4)
        layout.addWidget(QLabel(tr("far HSV:")), 4, 0)
        layout.addWidget(QLabel(tr("Saturation:")), 4, 1, alignment=Qt.AlignRight)
        layout.addWidget(far_hsv_s, 4, 2)
        layout.addWidget(QLabel(tr("Value:")), 4, 3, alignment=Qt.AlignRight)
        layout.addWidget(far_hsv_v, 4, 4)
        range_label = QLabel(tr('Frame range:'))
        set_help(range_label, help_message('data.display.trail_frame_ranges'))
        range_edit.setMinimumWidth(0)
        layout.addWidget(range_label, 5, 0)
        layout.addWidget(range_edit, 5, 1, 1, 2)
        layout.addWidget(far_label, 5, 3, alignment=Qt.AlignRight)
        layout.addWidget(far_at, 5, 4)
        layout.addWidget(QLabel(tr("Always trail IDs:")), 6, 0)
        layout.addWidget(ids_edit, 6, 1, 1, 4)
        layout.addWidget(all_btn, 7, 0)
        layout.addWidget(pin_btn, 7, 1, 1, 2)
        layout.addWidget(clear_btn, 7, 3, 1, 2)
        return group

    def setting_bool(self, key: str, default: bool = False, *, read=None) -> bool:
        read = self.settings.value if read is None else read
        return str(read(key, "1" if default else "0")).lower() not in {"0", "false", "no", ""}

    def setting_color(self, key: str, default: QColor, *, read=None) -> QColor:
        read = self.settings.value if read is None else read
        raw = str(read(key, self.color_setting(default)) or "").strip()
        if raw.startswith("#"):
            color = QColor(raw)
            return color if color.isValid() else QColor(default)
        parts = [part.strip() for part in raw.replace("，", ",").replace(";", ",").split(",") if part.strip()]
        if len(parts) >= 3:
            try:
                return QColor(max(0, min(255, int(float(parts[0])))), max(0, min(255, int(float(parts[1])))), max(0, min(255, int(float(parts[2])))))
            except Exception:
                pass
        return QColor(default)

    def color_setting(self, color: QColor) -> str:
        return f"{int(color.red())},{int(color.green())},{int(color.blue())}"

    def gpu_overlay_available(self, *, force: bool = False) -> tuple[bool, str]:
        result = (False, "Legacy GUI CUDA raster compositor is not included; use retained OpenGL or Qt/CPU.")
        self._gpu_overlay_available_cache = result
        return result

    def cuda_warp_available(self) -> tuple[bool, str]:
        return self.gpu_overlay_available()

    def overlay_render_mode_changed(self, text: str) -> None:
        mode = str(text).strip().lower()
        use_gpu = mode in {"gpu", "cuda", "auto"}
        self.gpu_overlay_check.blockSignals(True)
        self.gpu_overlay_check.setChecked(use_gpu)
        self.gpu_overlay_check.blockSignals(False)
        if hasattr(self, "gpu_trail_raster_check"):
            self.gpu_trail_raster_check.setEnabled(use_gpu)
        if hasattr(self, "gpu_geometry_check"):
            self.gpu_geometry_check.setEnabled(use_gpu)
        if hasattr(self, "gpu_canvas_warp_check"):
            self.gpu_canvas_warp_check.setEnabled(use_gpu)
        if hasattr(self, "gpu_tf32_check"):
            self.gpu_tf32_check.setEnabled(use_gpu)
        for name in ["overlay_preview_batch_spin", "overlay_prefetch_frames_spin", "trail_color_bucket_spin"]:
            if hasattr(self, name):
                getattr(self, name).setEnabled(use_gpu)
        self.apply_gpu_runtime_settings()
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        self.gpu_overlay_changed(1 if use_gpu else 0)
        self.sync_display_control_states()

    def apply_gpu_runtime_settings(self) -> None:
        allow_tf32 = bool(getattr(self, "gpu_tf32_check", None) is not None and self.gpu_tf32_check.isChecked())
        os.environ["ANNOTATION_REVIEWER_ALLOW_TF32"] = "1" if allow_tf32 else "0"
        signature = (bool(allow_tf32),)
        if getattr(self, "_cuda_runtime_signature", None) != signature:
            self._cuda_runtime_signature = signature
            self._gpu_overlay_available_cache = None

    def apply_trail_alpha_bucket_setting(self, *, refresh: bool = True) -> None:
        step = max(1, min(64, int(self.trail_alpha_bucket_spin.value()) if hasattr(self, "trail_alpha_bucket_spin") else 16))
        set_trail_alpha_bucket_step(step)
        os.environ["ANNOTATION_REVIEWER_TRAIL_ALPHA_BUCKET_STEP"] = str(step)
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        if refresh and not getattr(self, "_loading_display_settings", False):
            self.refresh_display()

    def apply_trail_color_bucket_setting(self, *, refresh: bool = True) -> None:
        step = max(1, min(64, int(self.trail_color_bucket_spin.value()) if hasattr(self, "trail_color_bucket_spin") else 16))
        os.environ["ANNOTATION_REVIEWER_TRAIL_COLOR_BUCKET_STEP"] = str(step)
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        if refresh and not getattr(self, "_loading_display_settings", False):
            self.refresh_display()

    def apply_gpu_layer_cache_limit_setting(self, *, refresh: bool = True) -> None:
        limit = max(0, min(512, int(self.gpu_layer_cache_limit_spin.value()) if hasattr(self, "gpu_layer_cache_limit_spin") else 32))
        set_gpu_layer_tensor_cache_limit(limit)
        os.environ["ANNOTATION_REVIEWER_GPU_LAYER_CACHE_LIMIT"] = str(limit)
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        if refresh and not getattr(self, "_loading_display_settings", False):
            self.refresh_display()

    def set_overlay_render_mode_cpu(self) -> None:
        if hasattr(self, "overlay_render_mode_combo"):
            self.overlay_render_mode_combo.blockSignals(True)
            self.overlay_render_mode_combo.setCurrentText("CPU")
            self.overlay_render_mode_combo.blockSignals(False)
        if hasattr(self, "gpu_overlay_check"):
            self.gpu_overlay_check.blockSignals(True)
            self.gpu_overlay_check.setChecked(False)
            self.gpu_overlay_check.blockSignals(False)
        if hasattr(self, "gpu_trail_raster_check"):
            self.gpu_trail_raster_check.setEnabled(False)
        if hasattr(self, "gpu_geometry_check"):
            self.gpu_geometry_check.setEnabled(False)
        if hasattr(self, "gpu_canvas_warp_check"):
            self.gpu_canvas_warp_check.setEnabled(False)
        if hasattr(self, "gpu_tf32_check"):
            self.gpu_tf32_check.setEnabled(False)
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        self._gpu_overlay_available_cache = None

    def gpu_overlay_changed(self, state: int) -> None:
        enabled = bool(state)
        if not enabled:
            self.refresh_display()
            return
        self._gpu_preview_error_reported = False
        self.begin_loading("Checking GPU overlay...")
        try:
            ok, reason = self.gpu_overlay_available(force=True)
        finally:
            self.end_loading()
        if ok:
            self.statusBar().showMessage(tr('GPU overlay enabled: {v0}', v0=(reason)), 5000)
            self.refresh_display()
            return
        answer = QMessageBox.question(
            self,
            tr("CUDA overlay unavailable"),
            tr('{v0}\n\nFall back to CPU overlay and disable GPU overlay?', v0=(reason)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        self.set_overlay_render_mode_cpu()
        if answer == QMessageBox.StandardButton.Yes:
            self.statusBar().showMessage(tr("GPU overlay disabled; CPU overlay will be used."), 5000)
        else:
            QMessageBox.information(self, tr("GPU overlay disabled"), tr("GPU overlay remains disabled because the requested GPU path is unavailable."))
        self.refresh_display()

    def gpu_overlay_enabled_strict(self, *, prompt: bool = True) -> bool:
        if not hasattr(self, "gpu_overlay_check") or not self.gpu_overlay_check.isChecked():
            return False
        ok, reason = self.gpu_overlay_available()
        if ok:
            return True
        if prompt:
            answer = QMessageBox.question(
                self,
                tr("CUDA overlay unavailable"),
                tr('{v0}\n\nUse CPU overlay for this operation?', v0=(reason)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.set_overlay_render_mode_cpu()
                return False
        raise RuntimeError(f"GPU overlay is enabled but unavailable: {reason}")

    def preview_gpu_overlay_enabled(self) -> bool:
        # Retained OpenGL preview never depends on the legacy CUDA raster
        # compositor. A packet miss or background snapshot build must not
        # launch the PyTorch CUDA probe while playback is running.
        if self.opengl_overlay_requested():
            return False
        if not hasattr(self, "gpu_overlay_check") or not self.gpu_overlay_check.isChecked():
            return False
        ok, reason = self.gpu_overlay_available()
        if ok:
            return True
        if not getattr(self, "_gpu_preview_error_reported", False):
            self._gpu_preview_error_reported = True
            answer = QMessageBox.question(
                self,
                tr("CUDA overlay unavailable"),
                tr('{v0}\n\nFall back to CPU overlay for preview?', v0=(reason)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer != QMessageBox.StandardButton.Yes:
                raise RuntimeError(f"GPU overlay is enabled but unavailable: {reason}")
            self.statusBar().showMessage(tr('GPU overlay disabled for preview: {v0}', v0=(reason)), 8000)
            self.set_overlay_render_mode_cpu()
        return False

    def invalidate_trail_preview_cache(self) -> None:
        if hasattr(self, "cancel_vector_trail_prefetch"):
            self.cancel_vector_trail_prefetch()
        if hasattr(self, "cancel_idle_layer_cache"):
            self.cancel_idle_layer_cache(clear_memory=True)
        self._preview_trail_layer_cache_key = None
        self._preview_trail_layer_cache = []
        if not getattr(self, "_loading_display_settings", False):
            self.refresh_display()

    def set_widget_value_quietly(self, widget: QWidget, value: Any) -> None:
        if widget is getattr(self, 'camera_canvas_expand_check', None):
            self.set_camera_canvas_mode('fixed_canvas' if value else 'fixed_video', refresh=False)
            return
        widget.blockSignals(True)
        try:
            if isinstance(widget, (_I18nNativeQCheckBox, QRadioButton)):
                widget.setChecked(bool(value))
            elif isinstance(widget, QComboBox):
                text = str(value)
                if widget.findText(text) >= 0:
                    widget.setCurrentText(text)
            elif isinstance(widget, SimpleIntEdit):
                widget.setValue(int(value))
            elif isinstance(widget, SimpleFloatEdit):
                widget.setValue(float(value))
            elif isinstance(widget, QLineEdit):
                widget.setText(str(value))
        finally:
            widget.blockSignals(False)

    def display_control_text(self, widget: QWidget) -> str:
        if isinstance(widget, QComboBox):
            return widget.currentText()
        if isinstance(widget, QLineEdit):
            return widget.text()
        return ""

    def _load_display_styles(self, value) -> None:
        self.set_hud_definitions(load_definitions(value('display/hud_items', '')))
        self.color_controls.load(value)
        if hasattr(self, 'camera_motion_marker_check'):
            self.set_camera_marker_state(value('camera/show_anchor', 1))
            self.set_widget_value_quietly(self.camera_motion_hud_scale_spin, safe_float(value('camera/hud_scale', 1.), 1.))
        mode = str(value('display/overlay_render_mode', 'cpu')).strip().lower()
        self.set_widget_value_quietly(self.overlay_render_mode_combo,
            {'gpu': 'CUDA', 'cuda': 'CUDA', 'auto': 'Auto'}.get(mode, 'CPU'))
        preview = str(value('display/overlay_preview_backend', 'OpenGL')).strip().lower()
        self.set_widget_value_quietly(self.overlay_preview_backend_combo,
            {'gl': 'OpenGL', 'opengl': 'OpenGL', 'cpu': 'Qt raster',
             'qt/cpu': 'Qt raster', 'qt raster': 'Qt raster'}.get(preview, 'Auto'))
        canvas_mode = str(value('display/camera_canvas_mode', ''))
        if canvas_mode not in ('fixed_video', 'fixed_canvas'):
            canvas_mode = 'fixed_canvas' if self.setting_bool('display/camera_expanded_canvas', False, read=value) else 'fixed_video'
        self.set_camera_canvas_mode(canvas_mode, refresh=False)
        self.canvas_angle_spin.setValue(safe_float(value("display/canvas_angle", 0.), 0.))
        bool_items = [
            (self.gpu_overlay_check, "display/gpu_overlay", False),
            (self.gpu_tf32_check, "display/gpu_allow_tf32", True),
            (self.gpu_trail_raster_check, "display/gpu_trail_raster", True),
            (self.gpu_geometry_check, "display/gpu_geometry_primitives", False),
            (self.gpu_canvas_warp_check, "display/gpu_canvas_warp", False),
            (self.overlay_cache_layers_check, "display/overlay_cache_layers", True),
            (self.overlay_gpu_text_check, "display/overlay_gpu_text", True),
            (self.overlay_gpu_geometry_check, "display/overlay_gpu_geometry", True),
            (self.overlay_gpu_trail_check, "display/overlay_gpu_trail", True),
            (self.trail_shader_check, "display/trail_shader", True),
            (self.pick_trail_check, "display/pick_trail", True),
            (self.pick_progress_check, "display/pick_progress", False),
            (self.pick_all_check, "display/pick_all", False),
            (self.canvas_rotate_check, "display/canvas_rotate", False),
            (self.canvas_level_check, "display/canvas_level", False),
            (self.canvas_rectify_check, "display/canvas_rectify", False),
            (self.ids_check, "display/show_ids", True),
            (self.track_labels_check, "display/show_labels", True),
            (self.track_ends_check, "display/show_track_ends", True),
            (self.ids_while_playing_check, "display/ids_while_playing", True),
            (self.confidence_check, "display/show_confidence", False),
            (self.confidence_while_playing_check, "display/confidence_while_playing", False),
            (self.box_shape_check, "display/marker_box", True),
            (self.point_shape_check, "display/marker_point", False),
            (self.point_fill_check, "display/point_fill", True),
            (self.point_fill_use_id_check, "display/point_id_fill", True),
            (self.avoid_colors_check, "display/avoid_colors_enabled", False),
            (self.axis_check, "display/axis_enabled", False),
            (self.axis_vectors_check, "display/axis_vectors", False),
            (self.metric_grid_check, "display/metric_grid_enabled", False),
            (self.trail_before_check, "display/trail_before_enabled", False),
            (self.before_apply_color_all_check, "display/trail_before_apply_colors_to_all", False),
            (self.before_trail_frames_all_check, "display/trail_before_all_frames", False),
            (self.before_trail_simple_check, "display/trail_before_simple", False),
            (self.before_all_trail_btn, "display/trail_before_all_ids", False),
            (self.trail_after_check, "display/trail_after_enabled", False),
            (self.after_apply_color_all_check, "display/trail_after_apply_colors_to_all", False),
            (self.after_trail_frames_all_check, "display/trail_after_all_frames", False),
            (self.after_trail_simple_check, "display/trail_after_simple", False),
            (self.after_all_trail_btn, "display/trail_after_all_ids", False),
            (self.selection_arrow_check, "display/selection_arrow", True),
            (self.selection_arrow_always_check, "display/selection_arrow_always", False),
        ]
        for widget, key, default in bool_items:
            self.set_widget_value_quietly(widget, self.setting_bool(key, default, read=value))
        for name, widget in self.hud_checks.items():
            default = HUD_DEFAULTS.get(name, {}).get('enabled', True)
            if name == 'camera':
                default = self.setting_bool('camera/show_hud', default, read=value)
            self.set_widget_value_quietly(widget, self.setting_bool('display/hud_'+name, default, read=value))
        if hasattr(self,'camera_motion_hud_check'):
            self.set_widget_value_quietly(self.camera_motion_hud_check,self.hud_checks['camera'].isChecked())

        self.metric_grid_scope_combo.setCurrentIndex(max(0, self.metric_grid_scope_combo.findData(
            str(value('display/metric_grid_extent', 'canvas')))))

        numeric_items = [
            (self.trail_alpha_bucket_spin, "display/trail_alpha_bucket_step", 16),
            (self.trail_color_bucket_spin, "display/trail_color_bucket_step", 16),
            (self.gpu_layer_cache_limit_spin, "display/gpu_layer_cache_limit", 32),
            (self.overlay_preview_workers_spin, "display/overlay_preview_workers", 1),
            (self.overlay_export_workers_spin, "display/overlay_export_workers", 1),
            (self.overlay_preview_batch_spin, "display/overlay_preview_batch", 1),
            (self.overlay_export_batch_spin, "display/overlay_export_batch", 24),
            (self.overlay_export_decode_queue_spin, "display/overlay_export_decode_queue", 2),
            (self.overlay_prefetch_frames_spin, "display/overlay_prefetch_frames", 0),
            (self.overlay_packet_workers_spin, "display/overlay_packet_workers", 0),
            (self.overlay_packet_prefetch_frames_spin, "display/overlay_packet_prefetch_frames", 12),
            (self.overlay_packet_cache_mib_spin, "display/overlay_packet_cache_mib", PERFORMANCE_DEFAULTS["display/overlay_packet_cache_mib"]),
            (self.pick_before_edit, "display/pick_before_frames", 500),
            (self.pick_after_edit, "display/pick_after_frames", 500),
            (self.box_thickness_spin, "display/box_line", 1.0),
            (self.point_size_spin, "display/point_size", 6.0),
            (self.point_fill_alpha_spin, "display/point_fill_alpha", 150),
            (self.id_font_size_spin, "display/id_font_size", 10.0),
            (self.id_font_weight_spin, "display/id_font_weight", 500),
            (self.id_outline_width_spin, "display/id_outline_width", 0.5),
            (self.axis_width_spin, "display/axis_width", 3.0),
            (self.axis_alpha_spin, "display/axis_alpha", 180),
            (self.axis_outline_width_spin, "display/axis_outline_width", 1.0),
            (self.axis_tick_len_spin, "display/axis_tick_len", 8.0),
            (self.axis_tick_min_spacing_spin, "display/axis_tick_min_spacing", 55.0),
            (self.axis_label_font_spin, "display/axis_label_font_size", 10.0),
            (self.axis_label_outline_spin, "display/axis_label_outline_width", 0.5),
            (self.metric_grid_width_spin, "display/metric_grid_width", 1.5),
            (self.metric_grid_size_spin, "display/metric_grid_size_cm", 5.0),
            (self.metric_grid_outline_spin, "display/metric_grid_outline_width", 0.0),
            (self.before_trail_frames_spin, "display/trail_before_frames", 500),
            (self.before_start_alpha_spin, "display/trail_before_start_alpha", 200),
            (self.before_end_alpha_spin, "display/trail_before_end_alpha", 100),
            (self.before_start_width_spin, "display/trail_before_start_width", 10.0),
            (self.before_end_width_spin, "display/trail_before_end_width", 2.0),
            (self.after_trail_frames_spin, "display/trail_after_frames", 500),
            (self.after_start_alpha_spin, "display/trail_after_start_alpha", 200),
            (self.after_end_alpha_spin, "display/trail_after_end_alpha", 100),
            (self.after_start_width_spin, "display/trail_after_start_width", 10.0),
            (self.after_end_width_spin, "display/trail_after_end_width", 2.0),
        ]
        for name, controls in self.hud_controls.items():
            numeric_items += [(controls['font'], 'display/hud_'+name+'_font_size', HUD_DEFAULTS.get(name, HUD_DEFAULTS['frame'])['font_size']),
                              (controls['outline'], 'display/hud_'+name+'_outline_width', 2)]
        for widget, key, default in numeric_items:
            self.set_widget_value_quietly(widget, safe_float(value(key, str(default)), float(default)))
        # New UI uses an unambiguous 0-100 opacity percentage. Older builds
        # stored Qt alpha in 0-255; preserve custom values and upgrade the
        # former default (120/255) to the clearer 80% recommended default.
        opacity_value = value('display/metric_grid_opacity_percent', None)
        if opacity_value is None:
            opacity_value = legacy_qt_alpha_to_opacity_percent(value('display/metric_grid_alpha', 120))
        self.set_widget_value_quietly(self.metric_grid_opacity_spin, max(0, min(100, safe_int(opacity_value, 80))))

        text_items = [
            (self.avoid_colors_edit, "display/avoid_colors", ""),
            (self.before_style_edit, "display/trail_before_style", "solid"),
            (self.before_far_hsv_s_edit, "display/trail_before_far_hsv_s", "0"),
            (self.before_far_hsv_v_edit, "display/trail_before_far_hsv_v", "0"),
            (self.before_trail_far_at_edit, "display/trail_before_far_at", ""),
            (self.before_trail_range_edit, "display/trail_before_frame_ranges", ""),
            (self.after_style_edit, "display/trail_after_style", "dot"),
            (self.after_far_hsv_s_edit, "display/trail_after_far_hsv_s", "0"),
            (self.after_far_hsv_v_edit, "display/trail_after_far_hsv_v", "0"),
            (self.after_trail_far_at_edit, "display/trail_after_far_at", ""),
            (self.after_trail_range_edit, "display/trail_after_frame_ranges", ""),
        ]
        for widget, key, default in text_items:
            self.set_widget_value_quietly(widget, value(key, default))

        self.set_widget_value_quietly(self.metric_grid_style_combo, value("display/metric_grid_style", "solid"))
        for kind, (combo, x, y) in self.track_text_controls.items():
            default, dx, dy = TEXT_PLACEMENTS[kind]
            parts = str(value(f'display/{kind}_text_position', f'{default} {dx:g} {dy:g}')).split()
            if len(parts) == 3 and (index := combo.findData(parts[0])) >= 0:
                default, dx, dy = parts[0], safe_int(parts[1], dx), safe_int(parts[2], dy)
            combo.setCurrentIndex(combo.findData(default))
            x.setValue(dx)
            y.setValue(dy)

        for name, controls in self.hud_controls.items():
            position = str(value('display/hud_'+name+'_position', HUD_DEFAULTS.get(name, {}).get('position', 'L, T, 1')))
            try:
                horizontal, vertical, priority = parse_hud_position(position)
                position = f'{horizontal}, {vertical}, {priority}'
            except ValueError:
                position = HUD_DEFAULTS.get(name, {}).get('position', 'L, T, 1')
            self.hud_positions[name] = position
            self.set_widget_value_quietly(controls['position'], position)
            self.hud_colors[name] = self.setting_color('display/hud_'+name+'_color', QColor(255, 255, 255), read=value)
            self.hud_outline_colors[name] = self.setting_color('display/hud_'+name+'_outline_color', QColor(0, 0, 0), read=value)
            self.update_color_button(controls['color_btn'], self.hud_colors[name])
            self.update_color_button(controls['outline_color_btn'], self.hud_outline_colors[name])
        self.point_fill_color = self.setting_color("display/point_fill_color", QColor(255, 255, 0), read=value)
        self.id_outline_color = self.setting_color("display/id_outline_color", QColor(0, 0, 0), read=value)
        self.axis_color = self.setting_color("display/axis_color", QColor(255, 255, 255), read=value)
        self.axis_label_color = self.setting_color("display/axis_label_color", QColor(255, 255, 255), read=value)
        self.metric_grid_color = self.setting_color("display/metric_grid_color", QColor(255, 255, 255), read=value)
        self.before_start_color = self.setting_color("display/trail_before_start_color", QColor(255, 255, 0), read=value)
        self.before_end_color = self.setting_color("display/trail_before_end_color", QColor(140, 70, 0), read=value)
        self.after_start_color = self.setting_color("display/trail_after_start_color", QColor(0, 255, 0), read=value)
        self.after_end_color = self.setting_color("display/trail_after_end_color", QColor(0, 255, 255), read=value)
        for button, color in [
            (self.point_fill_color_btn, self.point_fill_color),
            (self.id_outline_color_btn, self.id_outline_color),
            (self.axis_color_btn, self.axis_color),
            (self.axis_label_color_btn, self.axis_label_color),
            (self.metric_grid_color_btn, self.metric_grid_color),
            (self.before_start_color_btn, self.before_start_color),
            (self.before_end_color_btn, self.before_end_color),
            (self.after_start_color_btn, self.after_start_color),
            (self.after_end_color_btn, self.after_end_color),
        ]:
            self.update_color_button(button, color)

        self.trail_frames_all_changed("before")
        self.trail_frames_all_changed("after")
        self.trail_simple_changed("before")
        self.trail_simple_changed("after")
        self.trail_all_ids_changed("before")
        self.trail_all_ids_changed("after")

    def _apply_overlay_styles(self):
        self.gpu_overlay_check.blockSignals(True)
        self.gpu_overlay_check.setChecked(self.overlay_render_mode_combo.currentText().strip().lower() in {"gpu", "cuda", "auto"})
        self.gpu_overlay_check.blockSignals(False)
        for widget in [
            self.gpu_tf32_check,
            self.gpu_trail_raster_check,
            self.gpu_geometry_check,
            self.gpu_canvas_warp_check,
            self.overlay_preview_batch_spin,
            self.overlay_export_batch_spin,
            self.overlay_export_decode_queue_spin,
            self.overlay_prefetch_frames_spin,
        ]:
            widget.setEnabled(self.gpu_overlay_check.isChecked())
        self.apply_gpu_runtime_settings()

        self.trail_all_ids_changed("before")
        self.trail_all_ids_changed("after")
        self.normalize_persistent_trail_text(None)
        self.apply_trail_alpha_bucket_setting(refresh=False)
        self.apply_gpu_layer_cache_limit_setting(refresh=False)

    def load_display_settings_from_ini(self) -> None:
        self._loading_display_settings = True
        s = self.settings
        try:
            if hasattr(self,'pose_panel'):
                self.pose_panel.restore_display(s)
            compact_state = max(0, min(2, safe_int(s.value('display/compact_save', 0), 0)))
            self.compact_save_check.setCheckState(Qt.CheckState(compact_state))
            self.save_target_only_check.setChecked(self.setting_bool('display/save_target_only', False))
            self.use_relative_path_check.setCheckState(Qt.CheckState(max(0, min(2, safe_int(s.value('paths/relative_paths', 2), 2)))))
            self.render_gpu_combo.setCurrentIndex(max(0, self.render_gpu_combo.findData(str(s.value('decoder/render_gpu', 'auto')))))
            gl_mode = str(s.value("decoder/opengl_mode", "auto")).lower()
            index = next((i for i in range(self.opengl_mode_combo.count())
                          if self.opengl_mode_combo.itemText(i).lower() == gl_mode), 0)
            self.opengl_mode_combo.setCurrentIndex(index)
            self.preview_volume_spin.setValue(safe_int(s.value("decoder/volume_percent", 100), 100))
            self.preview_audio_check.setChecked(self.setting_bool("decoder/preview_audio", False))
            self.preview_audio.configure()
            index = self.language_combo.findData(str(s.value('ui/language', 'en')))
            self.language_combo.setCurrentIndex(index if index >= 0 else self.language_combo.findData('en'))
            self.theme_combo.setCurrentIndex(max(0,self.theme_combo.findData(str(s.value('ui/theme','system')))))
            self._load_display_styles(s.value)
            bool_items = [
                (self.auto_open_video_check, "paths/auto_open_video", True),
                (self.mcp_enable_check, "ui/mcp_enabled", True),
                (self.seek_preview_check,"display/seek_preview_enabled",True),
                (self.idle_layer_cache_check, "display/idle_layer_cache", True),
                (self.recovery_enabled_check, "recovery/enabled", True),
            ]
            mcp_was_enabled = self.mcp_enable_check.isChecked()
            for widget, key, default in bool_items:
                self.set_widget_value_quietly(widget, self.setting_bool(key, default))
            if hasattr(self, "reviewer_api") and mcp_was_enabled != self.mcp_enable_check.isChecked():
                from ui.reviewer_bridge import set_mcp_enabled
                set_mcp_enabled(self, self.mcp_enable_check.isChecked())
            playback_policy = str(s.value("playback/frame_policy", "speed")).strip().lower()
            no_drop = playback_policy in {"complete", "no_drop", "no-frame-drop"}
            self.set_widget_value_quietly(self.playback_no_drop_check, no_drop)
            self.set_widget_value_quietly(self.playback_correct_speed_check, not no_drop)

            numeric_items = [
                (self.seek_preview_width,"display/seek_preview_width",240),
                (self.idle_layer_cache_frames_spin, "display/idle_layer_cache_frames", 4),
                (self.idle_layer_cache_mb_spin, "display/idle_layer_cache_mb", PERFORMANCE_DEFAULTS["display/idle_layer_cache_mb"]),
                (self.decoder_threads_spin, "decoder/threads", PERFORMANCE_DEFAULTS["decoder/threads"]),
                (self.decoder_index_workers_spin, "decoder/index_workers", 0),
                (self.decoder_reverse_cache_spin, "decoder/reverse_cache_mib", 0),
                (self.ui_window_width_spin, "ui/window_width", self.width()),
                (self.ui_window_height_spin, "ui/window_height", self.height()),
                (self.ui_right_width_spin, "ui/right_panel_width", 550),
                (self.ui_info_height_spin, "ui/info_panel_height", 240),
            ]
            for widget, key, default in numeric_items:
                self.set_widget_value_quietly(widget, safe_float(s.value(key, str(default)), float(default)))
            worker_settings = load_overlay_worker_settings(s)
            self.set_widget_value_quietly(self.overlay_preview_workers_spin, worker_settings.preview_workers)
            self.set_widget_value_quietly(self.overlay_export_workers_spin, worker_settings.export_workers)

            text_items = [
                (self.before_persistent_trail_edit, "display/trail_before_persistent_ids", ""),
                (self.after_persistent_trail_edit, "display/trail_after_persistent_ids", ""),
                (self.decoder_ffmpeg_edit, "decoder/ffmpeg_path", "ffmpeg.exe" if os.name == "nt" else "ffmpeg"),
                (self.decoder_ffprobe_edit, "decoder/ffprobe_path", "ffprobe.exe" if os.name == "nt" else "ffprobe"),
                (self.libmpv_path_edit, "playback/libmpv_path", ""),
                (self.default_boutlist_edit, "paths/default_boutlist", DEFAULT_BOUTLIST_CONFIG),
                (self.recovery_dir_edit, "paths/recovery_dir", collapse_portable_path(DEFAULT_RECOVERY_DIR)),
                (self.overlay_cache_dir_edit, "paths/overlay_cache_dir", collapse_portable_path(DEFAULT_LAYER_CACHE_DIR)),
            ]
            for widget, key, default in text_items:
                value = s.value(key, default)
                if key in {"paths/default_boutlist"}:
                    value = str(resolve_config_path(value, DEFAULT_BOUTLIST_PATH))
                self.set_widget_value_quietly(widget, value)

            combo_items = [
                (self.decoder_backend_combo, "decoder/backend", "opencv"),
                (self.decoder_hwaccel_combo, "decoder/hwaccel", "none"),
                (self.native_hwaccel_combo, "decoder/native_hwaccel", "auto"),
                (self.decoder_codec_combo, "decoder/video_codec", "auto"),
                (self.decoder_seek_combo, "decoder/ffmpeg_seek", "fast"),
                (self.render_mode_combo, "playback/render_mode", "cpu_frames"),
            ]
            for widget, key, default in combo_items:
                value = s.value(key, default)
                self.set_widget_value_quietly(widget, value)
            self.reload_decoder_devices(str(s.value('decoder/device', 'auto')))
            self.reload_decoder_devices(str(s.value('decoder/native_device', 'auto')), native=True)
            from media.decoding import configure_preview_decoder
            configure_preview_decoder(self.preview_decoder_options())
            self._apply_overlay_styles()
            self.configure_runtime_caches()
            self.seek_preview_options_changed()
            self.reconfigure_overlay_packet_runtime()
        finally:
            self._loading_display_settings = False
        if hasattr(self, 'frame_units_combo'):
            index = max(0,self.frame_units_combo.findData(str(s.value('ui/timeline_units','frame'))))
            self.set_widget_value_quietly(self.frame_units_combo,self.frame_units_combo.itemText(index))
            self.update_navigation_units()
        self.path_format_changed()
        self.sync_display_control_states()

    def set_hud_definitions(self, definitions):
        self.hud_definitions = definitions
        by_key = {item['key']: item for item in definitions}
        for key in set(self.hud_rows) - set(by_key) - set(HUD_TYPES):
            for widget in self.hud_rows.pop(key):
                self.hud_group.layout().removeWidget(widget)
                widget.hide()
                widget.deleteLater()
            for mapping in (self.hud_colors, self.hud_outline_colors, self.hud_controls, self.hud_positions, self.hud_checks):
                mapping.pop(key)
        for key in by_key:
            if key not in self.hud_rows:
                self._add_hud_row(key)
        for key, row in self.hud_rows.items():
            item = by_key.get(key, {})
            if item:
                self.hud_checks[key].setText(tr(item['name']) if item['name'] == key.title() else item['name'])
            for widget in row:
                widget.setVisible(bool(item.get('enabled')))
        if hasattr(self, 'camera_motion_hud_check'):
            self.camera_motion_hud_check.setEnabled(bool(by_key.get('camera', {}).get('enabled')))

    def edit_hud_items(self):
        dialog = HudTypesDialog(self, self.hud_definitions)
        if dialog.exec():
            self.set_hud_definitions(dialog.definitions())
            self.refresh_settings_dirty_state()
            self.refresh_display()
        dialog.deleteLater()

    def reset_hud_positions(self):
        self.export_hud_positions.clear()
        self.remember_project_display_styles()
        self.canvas.update()

    def hud_settings(self, *, export=False) -> dict:
        items = {row['key']: row for row in self.hud_definitions}
        result = {}
        for name, controls in self.hud_controls.items():
            item = items.get(name, {})
            text = item.get('text', '')
            if text == HUD_TEMPLATES.get(name):
                text = tr(text)
            style = result[name] = dict(enabled=bool(item.get('enabled')) and self.hud_checks[name].isChecked(),
                position=self.hud_positions[name], text=text, font_size=controls['font'].value(),
                outline_width=controls['outline'].value(), color=self.color_tuple(self.hud_colors[name]),
                outline_color=self.color_tuple(self.hud_outline_colors[name]))
            if export and name in self.export_hud_positions:
                style['export_position'] = self.export_hud_positions[name]
        result['counts']['classes'] = list(self.class_names)
        return result

    def hud_position_changed(self, name, *, finish=False):
        field = self.hud_controls[name]['position']
        try:
            horizontal, vertical, priority = parse_hud_position(field.text())
        except ValueError:
            if finish:
                self.set_widget_value_quietly(field, self.hud_positions[name])
            return
        self.hud_positions[name] = f'{horizontal}, {vertical}, {priority}'
        if finish:
            self.set_widget_value_quietly(field, self.hud_positions[name])
        self.refresh_display()

    def track_text_placements(self):
        return {kind: (combo.currentData(), x.value(), y.value())
                for kind, (combo, x, y) in self.track_text_controls.items()}

    def display_style_settings_values(self) -> dict:
        values = {
            "display/camera_canvas_mode": self.camera_canvas_mode(),
            "display/camera_expanded_canvas": int(self.camera_canvas_mode() == 'fixed_canvas'),
            "camera/show_anchor": self.camera_motion_marker_check.checkState().value,
            "camera/hud_scale": f"{float(self.camera_motion_hud_scale_spin.value()):.3f}",
            **self.color_controls.values(),
            "display/overlay_render_mode": (
                "auto"
                if self.overlay_render_mode_combo.currentText().strip().lower() == "auto"
                else ("cuda" if self.overlay_render_mode_combo.currentText().strip().lower() in {"gpu", "cuda"} else "cpu")
            ),
            "display/gpu_overlay": int(self.gpu_overlay_check.isChecked()),
            "display/gpu_allow_tf32": int(self.gpu_tf32_check.isChecked()),
            "display/gpu_trail_raster": int(self.gpu_trail_raster_check.isChecked()),
            "display/gpu_geometry_primitives": int(self.gpu_geometry_check.isChecked()),
            "display/gpu_canvas_warp": int(self.gpu_canvas_warp_check.isChecked()),
            "display/trail_alpha_bucket_step": int(self.trail_alpha_bucket_spin.value()),
            "display/trail_color_bucket_step": int(self.trail_color_bucket_spin.value()),
            "display/gpu_layer_cache_limit": int(self.gpu_layer_cache_limit_spin.value()),
            "display/overlay_preview_batch": int(self.overlay_preview_batch_spin.value()),
            "display/overlay_export_batch": int(self.overlay_export_batch_spin.value()),
            "display/overlay_export_decode_queue": int(self.overlay_export_decode_queue_spin.value()),
            "display/overlay_prefetch_frames": int(self.overlay_prefetch_frames_spin.value()),
            "display/overlay_preview_backend": self.preview_overlay_backend(),
            "display/overlay_packet_workers": int(self.overlay_packet_workers_spin.value()),
            "display/overlay_packet_prefetch_frames": int(self.overlay_packet_prefetch_frames_spin.value()),
            "display/overlay_packet_cache_mib": int(self.overlay_packet_cache_mib_spin.value()),
            "display/overlay_gpu_text": int(self.overlay_gpu_text_check.isChecked()),
            "display/overlay_gpu_geometry": int(self.overlay_gpu_geometry_check.isChecked()),
            "display/overlay_gpu_trail": int(self.overlay_gpu_trail_check.isChecked()),
            "display/trail_shader": int(self.trail_shader_check.isChecked()),
            "display/overlay_cache_layers": int(self.overlay_cache_layers_check.isChecked()),
            'display/overlay_preview_workers': self.overlay_preview_workers_spin.value(),
            'display/overlay_export_workers': self.overlay_export_workers_spin.value(),
            'display/pick_trail': int(self.pick_trail_check.isChecked()),
            'display/pick_progress': int(self.pick_progress_check.isChecked()),
            'display/pick_all': int(self.pick_all_check.isChecked()),
            'display/pick_before_frames': self.pick_before_edit.value(),
            'display/pick_after_frames': self.pick_after_edit.value(),
            "display/canvas_angle": self.canvas_angle_spin.value(),
            "display/canvas_rotate": int(self.canvas_rotate_check.isChecked()),
            "display/canvas_level": int(self.canvas_level_check.isChecked()),
            "display/canvas_rectify": int(self.canvas_rectify_check.isChecked()),
            "display/show_ids": int(self.ids_check.isChecked()),
            "display/show_labels": int(self.track_labels_check.isChecked()),
            "display/show_track_ends": int(self.track_ends_check.isChecked()),
            **{f'display/{kind}_text_position': f'{anchor} {dx:g} {dy:g}'
               for kind, (anchor, dx, dy) in self.track_text_placements().items()},
            "display/ids_while_playing": int(self.ids_while_playing_check.isChecked()),
            "display/show_confidence": int(self.confidence_check.isChecked()),
            "display/confidence_while_playing": int(self.confidence_while_playing_check.isChecked()),
            "display/box_line": f"{float(self.box_thickness_spin.value()):.3f}",
            "display/marker_box": int(self.box_shape_check.isChecked()),
            "display/marker_point": int(self.point_shape_check.isChecked()),
            "display/point_size": f"{float(self.point_size_spin.value()):.3f}",
            "display/point_fill": int(self.point_fill_check.isChecked()),
            "display/point_id_fill": int(self.point_fill_use_id_check.isChecked()),
            "display/point_fill_color": self.color_setting(self.point_fill_color),
            "display/point_fill_alpha": int(self.point_fill_alpha_spin.value()),
            "display/id_font_size": f"{float(self.id_font_size_spin.value()):.3f}",
            "display/id_font_weight": int(self.id_font_weight_spin.value()),
            "display/id_outline_width": f"{float(self.id_outline_width_spin.value()):.3f}",
            "display/id_outline_color": self.color_setting(self.id_outline_color),
            "display/avoid_colors_enabled": int(self.avoid_colors_check.isChecked()),
            "display/avoid_colors": self.avoid_colors_edit.text(),
            "display/axis_enabled": int(self.axis_check.isChecked()),
            "display/axis_vectors": int(self.axis_vectors_check.isChecked()),
            "display/axis_width": f"{float(self.axis_width_spin.value()):.3f}",
            "display/axis_color": self.color_setting(self.axis_color),
            "display/axis_alpha": int(self.axis_alpha_spin.value()),
            "display/axis_outline_width": f"{float(self.axis_outline_width_spin.value()):.3f}",
            "display/axis_tick_len": f"{float(self.axis_tick_len_spin.value()):.3f}",
            "display/axis_tick_min_spacing": f"{float(self.axis_tick_min_spacing_spin.value()):.3f}",
            "display/axis_label_font_size": f"{float(self.axis_label_font_spin.value()):.3f}",
            "display/axis_label_color": self.color_setting(self.axis_label_color),
            "display/axis_label_outline_width": f"{float(self.axis_label_outline_spin.value()):.3f}",
            "display/metric_grid_enabled": int(self.metric_grid_check.isChecked()),
            "display/metric_grid_color": self.color_setting(self.metric_grid_color),
            "display/metric_grid_width": f"{float(self.metric_grid_width_spin.value()):.3f}",
            "display/metric_grid_opacity_percent": int(self.metric_grid_opacity_spin.value()),
            "display/metric_grid_alpha": opacity_percent_to_qt_alpha(self.metric_grid_opacity_spin.value()),
            "display/metric_grid_style": self.metric_grid_style_combo.currentText().strip().lower(),
            "display/metric_grid_size_cm": f"{float(self.metric_grid_size_spin.value()):.6f}",
            "display/metric_grid_outline_width": f"{float(self.metric_grid_outline_spin.value()):.3f}",
            "display/metric_grid_extent": self.metric_grid_scope_combo.currentData(),
            "display/trail_before_enabled": int(self.trail_before_check.isChecked()),
            "display/trail_before_frame_ranges": self.before_trail_range_edit.text().strip(),
            "display/trail_before_far_at": str(self.trail_far_at('before') or ''),
            "display/trail_before_style": self.display_control_text(self.before_style_edit),
            "display/trail_before_apply_colors_to_all": int(self.before_apply_color_all_check.isChecked()),
            "display/trail_before_frames": int(self.before_trail_frames_spin.value()),
            "display/trail_before_all_frames": int(self.before_trail_frames_all_check.isChecked()),
            "display/trail_before_simple": int(self.before_trail_simple_check.isChecked()),
            "display/trail_before_all_ids": int(self.before_all_trail_btn.isChecked()),
            "display/trail_before_start_color": self.color_setting(self.before_start_color),
            "display/trail_before_end_color": self.color_setting(self.before_end_color),
            "display/trail_before_start_alpha": int(self.before_start_alpha_spin.value()),
            "display/trail_before_end_alpha": int(self.before_end_alpha_spin.value()),
            "display/trail_before_start_width": f"{float(self.before_start_width_spin.value()):.3f}",
            "display/trail_before_end_width": f"{float(self.before_end_width_spin.value()):.3f}",
            "display/trail_before_far_hsv_s": self.before_far_hsv_s_edit.text().strip() or "0",
            "display/trail_before_far_hsv_v": self.before_far_hsv_v_edit.text().strip() or "0",
            "display/trail_after_enabled": int(self.trail_after_check.isChecked()),
            "display/trail_after_frame_ranges": self.after_trail_range_edit.text().strip(),
            "display/trail_after_far_at": str(self.trail_far_at('after') or ''),
            "display/trail_after_style": self.display_control_text(self.after_style_edit),
            "display/trail_after_apply_colors_to_all": int(self.after_apply_color_all_check.isChecked()),
            "display/trail_after_frames": int(self.after_trail_frames_spin.value()),
            "display/trail_after_all_frames": int(self.after_trail_frames_all_check.isChecked()),
            "display/trail_after_simple": int(self.after_trail_simple_check.isChecked()),
            "display/trail_after_all_ids": int(self.after_all_trail_btn.isChecked()),
            "display/trail_after_start_color": self.color_setting(self.after_start_color),
            "display/trail_after_end_color": self.color_setting(self.after_end_color),
            "display/trail_after_start_alpha": int(self.after_start_alpha_spin.value()),
            "display/trail_after_end_alpha": int(self.after_end_alpha_spin.value()),
            "display/trail_after_start_width": f"{float(self.after_start_width_spin.value()):.3f}",
            "display/trail_after_end_width": f"{float(self.after_end_width_spin.value()):.3f}",
            "display/trail_after_far_hsv_s": self.after_far_hsv_s_edit.text().strip() or "0",
            "display/trail_after_far_hsv_v": self.after_far_hsv_v_edit.text().strip() or "0",
            "display/selection_arrow": int(self.selection_arrow_check.isChecked()),
            "display/selection_arrow_always": int(self.selection_arrow_always_check.isChecked()),
        }
        values['display/hud_items'] = json.dumps(self.hud_definitions, ensure_ascii=False, separators=(',', ':'))
        values.update({'display/hud_'+name: int(check.isChecked()) for name, check in self.hud_checks.items()})
        for name, controls in self.hud_controls.items():
            values.update({
                'display/hud_'+name+'_font_size': float(controls['font'].value()),
                'display/hud_'+name+'_outline_width': float(controls['outline'].value()),
                'display/hud_'+name+'_position': self.hud_positions[name],
                'display/hud_'+name+'_color': self.color_setting(self.hud_colors[name]),
                'display/hud_'+name+'_outline_color': self.color_setting(self.hud_outline_colors[name]),
            })
        return values

    def display_settings_values(self) -> dict:
        values = {
            "ui/timeline_units": self.frame_units_combo.currentData() if hasattr(self, 'frame_units_combo') else self.settings.value('ui/timeline_units', 'frame'),
            **self.display_style_settings_values(),
            **(self.pose_panel.display_settings() if hasattr(self,'pose_panel') else {}),
            "display/trail_before_persistent_ids": "",
            "display/trail_after_persistent_ids": "",
            "camera/enabled": int(self.camera_motion_enable_check.isChecked()),
            "camera/show_hud": int(self.camera_motion_hud_check.isChecked()),
            "camera/anchor_count": int(self.camera_anchor_count),
            "camera/threshold_px": int(self.camera_motion_threshold_spin.value()),
            "decoder/native_hwaccel": self.native_hwaccel_combo.currentText(),
            "decoder/native_device": self.decoder_device_value(native=True),
            "decoder/device": self.decoder_device_value(),
            "decoder/render_gpu": self.render_gpu_combo.currentData(),
            "decoder/opengl_mode": self.opengl_mode_combo.currentText().lower(),
            "decoder/preview_audio": int(self.preview_audio_check.isChecked()),
            "decoder/volume_percent": self.preview_volume_spin.value(),
            "decoder/backend": self.decoder_backend_combo.currentText(),
            "decoder/hwaccel": self.decoder_hwaccel_combo.currentText(),
            "decoder/video_codec": self.decoder_codec_combo.currentText(),
            "decoder/threads": int(self.decoder_threads_spin.value()),
            "decoder/index_workers": int(self.decoder_index_workers_spin.value()),
            "decoder/reverse_cache_mib": int(self.decoder_reverse_cache_spin.value()),
            "decoder/ffmpeg_path": config_path_value(
                self.decoder_ffmpeg_edit.text().strip() or ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            ),
            "decoder/ffprobe_path": config_path_value(
                self.decoder_ffprobe_edit.text().strip() or ("ffprobe.exe" if os.name == "nt" else "ffprobe")
            ),
            "decoder/ffmpeg_seek": self.decoder_seek_combo.currentText(),
            "playback/render_mode": self.render_mode_combo.currentText(),
            "playback/frame_policy": self.playback_frame_policy(),
            "playback/realtime_catchup": int(not self.playback_preserves_every_frame()),
            "playback/loop": int(self.loop_check.isChecked()),
            "playback/reverse": int(self.reverse_play_check.isChecked()),
            "playback/default_speed": self.speed_combo.currentText().strip() or "1",
            "playback/libmpv_path": config_path_value(self.libmpv_path_edit.text().strip()),
            "paths/default_boutlist": config_path_value(self.default_boutlist_edit.text()),
            "ui/theme":self.theme_combo.currentData(),
            "paths/auto_open_video": int(self.auto_open_video_check.isChecked()),
            "paths/relative_paths": self.use_relative_path_check.checkState().value,
            "ui/mcp_enabled": int(self.mcp_enable_check.isChecked()),
            "display/seek_preview_enabled": int(self.seek_preview_check.isChecked()),
            "display/seek_preview_width": self.seek_preview_width.value(),
            "display/compact_save": self.compact_save_check.checkState().value,
            "display/save_target_only": int(self.save_target_only_check.isChecked()),
            "display/idle_layer_cache": int(self.idle_layer_cache_check.isChecked()),
            "display/idle_layer_cache_frames": int(self.idle_layer_cache_frames_spin.value()),
            "display/idle_layer_cache_mb": int(self.idle_layer_cache_mb_spin.value()),
            "paths/recovery_dir": collapse_portable_path(
                self.recovery_dir_edit.text().strip() or DEFAULT_RECOVERY_DIR
            ),
            "paths/overlay_cache_dir": collapse_portable_path(
                self.overlay_cache_dir_edit.text().strip() or DEFAULT_LAYER_CACHE_DIR
            ),
            "recovery/enabled": int(self.recovery_enabled_check.isChecked()),
            "ui/window_width": int(self.ui_window_width_spin.value()),
            "ui/language": self.language_combo.currentData(),
            "ui/window_height": int(self.ui_window_height_spin.value()),
            "ui/right_panel_width": int(self.ui_right_width_spin.value()),
            "ui/info_panel_height": int(self.ui_info_height_spin.value()),
        }
        values.update({
            'export/render_workers': self.overlay_export_workers_spin.value(),
        })
        values['review/verify_before_save'] = int(self.verify_before_save_check.isChecked())
        from core.type_catalog import catalog_settings
        event_table=getattr(self,'event_types_table',None)
        values.update(catalog_settings(event_table.definitions() if event_table is not None else self.event_types,'event_types'))
        values.update(catalog_settings(self.verify_types_table.definitions(),'verify_types'))
        values.update(catalog_settings(self.boutlist_sync_table.definitions(),'boutlist_sync'))
        if self.raster_only:
            # The recovery choices are temporary, even when saving another group.
            for key in ("playback/render_mode", "display/overlay_preview_backend"):
                values.pop(key, None)
        if self.software_decode_only:
            for key in ("decoder/hwaccel", "decoder/video_codec", "decoder/device"):
                values.pop(key, None)
        from app.config import format_settings_path, is_path_setting
        relative = self.use_relative_path_check.checkState() != Qt.CheckState.Unchecked
        return {key: format_settings_path(value, relative=relative) if is_path_setting(key) else value
                for key, value in values.items()}

    def project_display_styles(self) -> dict:
        selection = self._saved_export_selection if self.export_settings_dialog is not None else self.export_selection
        rect = selection.get('frame_rect')
        return {
            'global': self.display_style_settings_values(),
            'trail_ids': [self.before_persistent_trail_edit.text(), self.after_persistent_trail_edit.text()],
            'export': dict(range_text=selection.get('range_text', ''),
                           range_start_end=selection.get('range_start_end', 0),
                           frame_rect=list(rect) if rect else None,
                           hud_positions=dict(self.export_hud_positions)),
            'id_colors': {str(key): list(rgb) for key, rgb in self.id_color_overrides.items()},
            'manual_id_colors': {key: list(rgb) for key, rgb in self.manual_id_color_overrides.items()},
        }

    def sqlite_display_styles(self, styles):
        """Omit settings inherited from the previous view until edited in this document."""
        inherited = getattr(self.session, '_inherited_style_values', self._current_project_display_styles['global'])
        values = {key: value for key, value in styles['global'].items() if inherited.get(key) != value}
        if any(key.startswith('display/hud_custom_') for key in values):
            values['display/hud_items'] = styles['global']['display/hud_items']
        export = styles['export']
        if not (values or any(styles['trail_ids']) or styles['id_colors'] or styles['manual_id_colors']
                or any(export.values())):
            return {}
        return {**styles, 'global': values}

    def remember_project_display_styles(self) -> dict:
        styles = self.project_display_styles()
        if (getattr(self, '_loading_display_settings', False)
                or getattr(self, '_display_styles_session', None) is not self.session):
            return styles
        if styles != self._current_project_display_styles:
            self._current_project_display_styles = styles
            if self.session.annotation_path or self.session.last_saved_path or not self.session.working_df.empty:
                self.session.metadata[PROJECT_DISPLAY_STYLE_KEY] = styles
                self.session.mark_metadata_dirty()
                self.update_window_title()
                self.schedule_recovery_snapshot()
        return styles

    def restore_project_display_styles(self, *, keep_recovered_colors=False) -> None:
        stored = self.session.metadata.get(PROJECT_DISPLAY_STYLE_KEY)
        stored = stored if isinstance(stored, dict) else {}
        values = stored.get('global')
        values = values if isinstance(values, dict) else {}
        current = self.display_style_settings_values()

        def value(key, default):
            saved = values.get(key)
            if isinstance(saved, (str, int, float)):
                return saved
            if key == 'display/metric_grid_opacity_percent' and 'display/metric_grid_alpha' in values:
                return None
            return current.get(key, default)

        self._loading_display_settings = True
        try:
            previous_color = self.color_controls.applied_values
            self._load_display_styles(value)
            trails = stored.get('trail_ids')
            if not isinstance(trails, list) or len(trails) != 2:
                trails = ['', '']
            for edit, text in zip((self.before_persistent_trail_edit, self.after_persistent_trail_edit), trails):
                self.set_widget_value_quietly(edit, str(text))
            self._apply_overlay_styles()
            self.reconfigure_overlay_packet_runtime()
            self.update_camera_keyframe_marks()
            self.reset_export_selection(stored.get('export'))
            if self.cap is not None and self.color_controls.applied_values != previous_color:
                self.reload_preview_decoders()
            if not keep_recovered_colors:
                self.id_color_overrides = self.saved_project_colors(stored.get('id_colors'), int)
                self.manual_id_color_overrides = self.saved_project_colors(stored.get('manual_id_colors'), str)
            self.last_id_color_button_color = None
            self.update_id_color_button()
            self.sync_display_control_states()
            self._display_styles_session = self.session
            self._current_project_display_styles = self.project_display_styles()
            if not keep_recovered_colors or not hasattr(self.session, '_inherited_style_values'):
                explicit = set(values)
                if 'display/metric_grid_alpha' in values:
                    explicit.add('display/metric_grid_opacity_percent')
                self.session._inherited_style_values = {
                    k: v for k, v in self._current_project_display_styles['global'].items() if k not in explicit}
            if not keep_recovered_colors and self.session.annotation_path:
                self.session.metadata[PROJECT_DISPLAY_STYLE_KEY] = self._current_project_display_styles
            self.schedule_settings_dirty_state()
        finally:
            self._loading_display_settings = False

    @staticmethod
    def saved_project_colors(values, key_type):
        colors = {}
        if isinstance(values, dict):
            for key, rgb in values.items():
                if (not isinstance(rgb, (tuple, list)) or len(rgb) != 3
                        or not all(type(channel) is int and 0 <= channel <= 255 for channel in rgb)):
                    continue
                try:
                    colors[key_type(key)] = tuple(rgb)
                except (TypeError, ValueError):
                    continue
        return colors

    def initialize_settings_save_state(self):
        self._display_styles_session = self.session
        self._current_project_display_styles = self.project_display_styles()
        self.session._inherited_style_values = self._current_project_display_styles['global'].copy()
        self._display_ini = Path(self.settings.fileName())
        self._display_ini_stamp = None
        # Older INIs can omit controls. Only those absent keys inherit loader defaults.
        initial = self.display_settings_values()
        self._display_keys = set(initial)
        self._implicit_display_values = {k: v for k, v in initial.items()
                                         if not self.settings.contains(k)}
        self._ini_timer = QTimer(self)
        self._ini_timer.timeout.connect(self._check_display_ini)
        self._ini_timer.start(1000)
        self._settings_dirty_timer = QTimer(self)
        self._settings_dirty_timer.setSingleShot(True)
        self._settings_dirty_timer.setInterval(0)
        self._settings_dirty_timer.timeout.connect(self.refresh_settings_dirty_state)
        for widget in self.findChildren(QtLineEdit):
            if widget not in (self.x_edit, self.y_edit, self.w_edit, self.h_edit):
                widget.textChanged.connect(self.schedule_settings_dirty_state)
        for widget in self.findChildren(QtComboBox):
            widget.currentTextChanged.connect(self.schedule_settings_dirty_state)
        for widget in self.findChildren(QAbstractButton):
            widget.toggled.connect(self.schedule_settings_dirty_state)
            widget.clicked.connect(self.schedule_settings_dirty_state)
        self.compact_save_check.stateChanged.connect(self.schedule_settings_dirty_state)
        self.camera_motion_marker_check.stateChanged.connect(self.schedule_settings_dirty_state)
        self.refresh_settings_dirty_state()

    def schedule_settings_dirty_state(self, *_args):
        if getattr(self, '_settings_dirty_timer', None) is not None:
            self._settings_dirty_timer.start()

    def _display_ini_version(self):
        try:
            stat = self._display_ini.stat()
        except FileNotFoundError:
            return ()
        return stat.st_mtime_ns, stat.st_size, stat.st_ino

    def _check_display_ini(self):
        if self._display_ini_version() != self._display_ini_stamp:
            self.refresh_settings_dirty_state()

    def _read_display_ini(self, current):
        stamp = self._display_ini_version()
        if stamp == self._display_ini_stamp:
            return
        from app.config import format_settings_path, is_path_setting
        # QSettings shares pending writes and typed values by filename. Parse a
        # private snapshot so checking the disk never flushes or changes the live store.
        snapshot = QTemporaryFile()
        if not snapshot.open():
            raise OSError(snapshot.errorString())
        if stamp:
            snapshot.write(self._display_ini.read_bytes())
        snapshot.close()
        disk = QSettings(snapshot.fileName(), QSettings.Format.IniFormat)
        dynamic = ('event_types/', 'verify_types/', 'boutlist_sync/', 'display/hud_custom_')
        values = self._implicit_display_values.copy()
        for key in disk.allKeys():
            if key not in self._display_keys and not key.startswith(dynamic):
                continue
            value = disk.value(key)
            if is_path_setting(key):
                value = format_settings_path(value, relative=self.settings.path_mode != 0)
            elif key == 'display/overlay_preview_backend':
                value = {'gl': 'opengl', 'opengl': 'opengl', 'cpu': 'cpu', 'qt/cpu': 'cpu',
                         'qt raster': 'cpu'}.get(str(value).strip().lower(), 'auto')
            elif (key.startswith(('display/', 'camera/')) and isinstance(current.get(key), str)
                  and re.fullmatch(r'-?\d+\.\d+', current[key])):
                decimals = len(current[key].partition('.')[2])
                value = f'{safe_float(value, float("nan")):.{decimals}f}'
            elif isinstance(current.get(key), (int, float)):
                try:
                    value = type(current[key])(value)
                except (ValueError, TypeError):
                    if str(value).lower() in ('true', 'false'):
                        value = int(str(value).lower() == 'true')
            values[key] = value
        # Both legacy fields have newer controls which take precedence on load.
        if 'display/overlay_export_workers' in values:
            values['export/render_workers'] = values['display/overlay_export_workers']
        if 'display/metric_grid_opacity_percent' in values:
            values['display/metric_grid_alpha'] = opacity_percent_to_qt_alpha(
                values['display/metric_grid_opacity_percent'])
        self._saved_display_values = values
        self._display_ini_stamp = stamp

    def refresh_settings_dirty_state(self):
        self.remember_project_display_styles()
        current = self.display_settings_values()
        self._read_display_ini(current)
        changed = {display_settings_group(key) for key in current.keys() | self._saved_display_values.keys()
                   if current.get(key) != self._saved_display_values.get(key)}
        self.unsaved_settings_groups = [group for group in DISPLAY_SETTINGS_GROUPS if group in changed]
        for prefix,dialog in (('boutlist_sync/',self.sync_fields_dialog),('verify_types/',self.review_fields_dialog)):
            dialog.save_btn.setEnabled(any(current.get(key) != self._saved_display_values.get(key)
                for key in current.keys() | self._saved_display_values.keys() if key.startswith(prefix)))
        self.update_field_settings_summaries()
        groups = ', '.join(tr(group) for group in self.unsaved_settings_groups)
        text = tr('Unsaved: {groups}', groups=groups) if groups else ''
        self.unsaved_settings_label.setText(text)
        self.unsaved_settings_label.setToolTip(text)

    def save_type_settings(self):
        self.save_display_settings(scope='Event types')

    def reset_display_settings(self):
        scope = self.settings_scope_combo.currentText()
        previous_policy = self.playback_frame_policy()
        previous_renderer = self.render_mode_combo.currentText()
        current = self.display_settings_values()
        self._read_display_ini(current)
        values = {key: value for key, value in current.items()
                  if scope != 'All' and display_settings_group(key) != scope}
        for key, value in self._saved_display_values.items():
            if settings_scope_contains(key, scope):
                values[key] = value
        # Pinned IDs belong to this video and are never INI defaults.
        for mode in ('before', 'after'):
            if scope not in ('All', 'Trail '+mode):
                values['display/trail_'+mode+'_persistent_ids'] = getattr(self, mode+'_persistent_trail_edit').text()
        original = self.settings
        # Reuse the normal loader; the temporary overlay retains other groups' drafts.
        with tempfile.TemporaryDirectory(prefix='ar-settings-') as folder:
            restored = QSettings(str(Path(folder)/'settings.ini'), QSettings.Format.IniFormat)
            for key in original.allKeys():
                if not key.startswith('ai/'):
                    restored.setValue(key, original.value(key))
            for group in ('event_types', 'verify_types', 'boutlist_sync'):
                restored.remove(group)
            for key, value in values.items():
                restored.setValue(key, value)
            self.settings = restored
            try:
                self.load_display_settings_from_ini()
                if scope in ('All', 'View Geometry'):
                    self.set_camera_marker_state(restored.value('camera/show_anchor', 1))
                    self.update_camera_keyframe_marks()
                if scope in ('All', 'Trajectory picking'):
                    for key, control in (('trail', self.pick_trail_check), ('progress', self.pick_progress_check),
                                         ('all', self.pick_all_check)):
                        self.set_widget_value_quietly(control, self.setting_bool('display/pick_'+key))
                    self.set_widget_value_quietly(self.pick_before_edit, restored.value('display/pick_before_frames', 500))
                    self.set_widget_value_quietly(self.pick_after_edit, restored.value('display/pick_after_frames', 500))
                from core.type_catalog import load_catalog
                if scope in ('All', 'Event types'):
                    self.event_types = load_catalog(restored, 'event_types', restored)
                    table = getattr(self, 'event_types_table', None)
                    if table is not None:
                        table.reset_definitions(self.event_types)
                    self.refresh_event_type_controls()
                if scope in ('All', 'Boutlist fields'):
                    self.verification_types = load_catalog(restored, 'verify_types', restored)
                    self.verify_types_table.reset_definitions(self.verification_types)
                    self.verify_before_save_check.setChecked(self.setting_bool('review/verify_before_save', True))
                    self.boutlist_sync_types = load_catalog(restored, 'boutlist_sync', restored)
                    self.boutlist_sync_table.reset_definitions(self.boutlist_sync_types)
                    mapping = mapping_from_catalog(self.boutlist_sync_types,self.verification_types)
                    if mapping != self._boutlist_field_mapping:
                        self.selected_boutlist_row_snapshot = None
                    self._boutlist_field_mapping = self.session.boutlist_field_mapping = mapping
                if scope in ('All', 'Others'):
                    index = max(0, self.frame_units_combo.findData(str(restored.value('ui/timeline_units', 'frame'))))
                    self.set_widget_value_quietly(self.frame_units_combo, self.frame_units_combo.itemText(index))
                    self.update_navigation_units()
                    self.class_catalog_editor.reload()
                    self.apply_ui_geometry_from_controls()
            finally:
                self.settings = original
                self.path_format_changed()
                restored.sync()
                del restored
        if self.render_mode_combo.currentText() != previous_renderer:
            self.apply_render_mode(restart=True)
        if self.playback_frame_policy() != previous_policy:
            self.playback_frame_policy_changed(self.playback_frame_policy(), True)
        if scope in ('All', 'Color'):
            self.reload_preview_decoders()
        if scope in ('All','Others'):
            self.apply_ui_language()
        self._accept_style_reset(scope)
        self.refresh_settings_dirty_state()
        self.refresh_display()

    def _accept_style_reset(self, scope):
        """Accept only the reset controls, keeping other unsaved edits visible."""
        if scope in ('All', 'Box'):
            self.id_color_overrides.clear()
            self.manual_id_color_overrides.clear()
            self.update_id_color_button()
        if scope in ('All', 'HUD'):
            self.export_hud_positions.clear()
        current = self.project_display_styles()
        saved = getattr(self.session, '_saved_project_state', None)
        def reset_values(previous):
            kept = {k: v for k, v in previous.items() if not settings_scope_contains(k, scope)}
            kept.update({k: v for k, v in current['global'].items() if settings_scope_contains(k, scope)})
            return kept

        if self._display_styles_session is not self.session:
            return
        self.session._inherited_style_values = reset_values(self.session._inherited_style_values)
        if not saved or not (self.session.annotation_path or self.session.last_saved_path or not self.session.working_df.empty):
            self._current_project_display_styles = current
            return
        baseline = saved[1].get(PROJECT_DISPLAY_STYLE_KEY, self._current_project_display_styles)
        clean = {**baseline, 'global': reset_values(baseline.get('global', {}))}
        if scope in ('All', 'Box'):
            clean.update(id_colors={}, manual_id_colors={})
        if scope in ('All', 'HUD'):
            clean['export'] = dict(baseline.get('export', {}), hud_positions={})
        clean['trail_ids'] = list(baseline.get('trail_ids', ['', '']))
        for i, mode in enumerate(('before', 'after')):
            if scope in ('All', 'Trail '+mode):
                clean['trail_ids'][i] = current['trail_ids'][i]
        if scope in ('All', 'View Geometry'):
            saved[1]['camera_hud_scale'] = self.compact_camera_state()['hud_scale']
        saved[1][PROJECT_DISPLAY_STYLE_KEY] = clean
        self._current_project_display_styles = current
        self.session.metadata[PROJECT_DISPLAY_STYLE_KEY] = current
        self.update_window_title()

    def refresh_event_type_controls(self):
        current=self.info_event_type_combo.currentData()
        self.info_event_type_combo.blockSignals(True)
        self.info_event_type_combo.clear()
        for row in self.event_types:
            if row['enabled']:
                self.info_event_type_combo.addItem(row['name'],row['key'])
                self.info_event_type_combo.setItemData(self.info_event_type_combo.count()-1,QColor(row['color']),Qt.ItemDataRole.ForegroundRole)
                self.info_event_type_combo.setItemData(self.info_event_type_combo.count()-1,row.get('tip',''),Qt.ItemDataRole.ToolTipRole)
        self.info_event_type_combo.setCurrentIndex(max(0,self.info_event_type_combo.findData(current)))
        self.info_event_type_combo.blockSignals(False)
        for button in (self.info_event_start_btn,self.info_event_end_btn):
            button.setEnabled(self.info_event_type_combo.count()>0)
        self.update_info_events_table()
        self.update_slider_marks()
        self.refresh_display()

    def save_display_settings(self, *, scope: str | None = None) -> None:
        scope = self.settings_scope_combo.currentText() if scope is None else scope
        for mode in ('before', 'after'):
            if scope in ('All', 'Trail '+mode) and self.trail_allowed_frame_ranges(mode) == ((0, 0),):
                QMessageBox.warning(self, tr('Invalid trail frame range'), help_message('data.display.trail_frame_ranges'))
                return
        values = {key: value for key, value in self.display_settings_values().items()
                  if settings_scope_contains(key,scope)}
        if 'display/hud_camera' in values or 'camera/show_hud' in values:
            enabled=int(self.hud_checks['camera'].isChecked())
            values.update({'display/hud_camera':enabled,'camera/show_hud':enabled})
        from core.type_catalog import validate_catalog
        events=verification=sync_fields=None
        try:
            if scope in ('All','Event types'):
                table=getattr(self,'event_types_table',None)
                events=validate_catalog(table.definitions() if table is not None else self.event_types,'event_types')
            if scope in ('All','Boutlist fields','Review fields'):
                verification=validate_catalog(self.verify_types_table.definitions(),'verify_types')
            if scope in ('All','Boutlist fields','Boutlist sync fields'):
                sync_fields=validate_catalog(self.boutlist_sync_table.definitions(),'boutlist_sync')
        except (ValueError,TypeError) as exc:
            QMessageBox.warning(self,tr('Invalid type settings'),tr(str(exc)))
            return
        mapping = None
        if verification is not None or sync_fields is not None:
            try:
                mapping = mapping_from_catalog(sync_fields if sync_fields is not None else self.boutlist_sync_types,
                    verification if verification is not None else self.verification_types)
            except ValueError as exc:
                QMessageBox.warning(self, tr('Invalid boutlist fields'), tr(str(exc)))
                return
        if verification is not None:
            for key in list(self.settings.allKeys()):
                if key.startswith('review/ask_'):
                    self.settings.remove(key)
        if sync_fields is not None:
            self.settings.remove('boutlist_fields')
        if "decoder/render_gpu" in values and values["decoder/render_gpu"] != self.settings.value("decoder/render_gpu", "auto"):
            from media.gpu import set_render_preference
            try:
                set_render_preference(values["decoder/render_gpu"])
            except OSError as exc:
                QMessageBox.warning(self, tr("GPU preference failed"), str(exc))
                return
        for group,rows in (('event_types',events),('verify_types',verification),('boutlist_sync',sync_fields)):
            if rows is not None:
                self.settings.remove(group)
        for key, value in values.items():
            self.settings.setValue(key, value)
        if scope in ('All', 'View Geometry'):
            self.settings.remove('camera/active_anchor')
        if scope in ('All', 'HUD'):
            for key in self.settings.allKeys():
                if key.startswith('display/hud_custom_') and key not in values:
                    self.settings.remove(key)
            for key in ('hud_font_size', 'hud_outline_width', 'hud_color', 'hud_outline_color'):
                self.settings.remove('display/'+key)
        if scope in ('All', 'Others'):
            self.save_registered_table_column_widths()
        self.settings.sync()
        if scope in ('All', 'Color'):
            self.color_controls.apply()
        if self.settings.status() != self.settings.Status.NoError:
            QMessageBox.warning(self, tr('Settings save failed'), tr(settings_path_text(self.settings)))
            return
        if events is not None:
            self.event_types=events
            self.refresh_event_type_controls()
            if getattr(self,'event_types_dialog',None) is not None:
                self.event_types_dialog.settings_saved()
        if verification is not None:
            self.verification_types=verification
        if sync_fields is not None:
            self.boutlist_sync_types=sync_fields
        if mapping is not None:
            changed = mapping != self._boutlist_field_mapping
            self._boutlist_field_mapping = mapping
            self.session.boutlist_field_mapping = mapping
            if changed and self.selected_boutlist_row_index is not None:
                self.selected_boutlist_row_snapshot = None
        if scope in ('All', 'Overlay renderer', 'Others'):
            self.configure_runtime_caches()
        if scope in ('All', 'Overlay renderer'):
            self.reconfigure_overlay_packet_runtime()
        self._display_ini_stamp = None
        self.refresh_settings_dirty_state()
        self.statusBar().showMessage(tr('{v0} settings saved to {v1}', v0=(scope), v1=(settings_path_text(self.settings))), 5000)

    def apply_right_panel_width(self, *_args) -> None:
        if getattr(self, '_closing', False) or not hasattr(self, 'main_splitter'):
            return
        right_w = max(80, int(self.ui_right_width_spin.value()))
        available = self.main_splitter.contentsRect().width() - self.main_splitter.handleWidth()
        self.main_splitter.setSizes([max(0, available - right_w), right_w])

    def remember_right_panel_width(self, *_args) -> None:
        if not hasattr(self, 'ui_right_width_spin'):
            return
        field = self.ui_right_width_spin
        blocked = field.blockSignals(True)
        field.setValue(max(80, self.main_splitter.sizes()[1]))
        field.blockSignals(blocked)

    def apply_ui_geometry_from_controls(self, *_args) -> None:
        if getattr(self, "_ui_geometry_guard", False):
            return
        if not all(hasattr(self, name) for name in ["ui_window_width_spin", "ui_window_height_spin", "ui_right_width_spin", "ui_info_height_spin"]):
            return
        self._ui_geometry_guard = True
        try:
            self.resize(int(self.ui_window_width_spin.value()), int(self.ui_window_height_spin.value()))
            if hasattr(self, "main_splitter"):
                self.apply_right_panel_width()
            if hasattr(self, "right_vertical_splitter"):
                info_h = int(self.ui_info_height_spin.value())
                self.right_vertical_splitter.setSizes([max(60, info_h), max(200, self.height() - info_h - 120)])
        finally:
            self._ui_geometry_guard = False

    def sync_ui_geometry_controls(self) -> None:
        if not all(hasattr(self, name) for name in ["ui_window_width_spin", "ui_window_height_spin", "ui_right_width_spin", "ui_info_height_spin"]):
            return
        self._ui_geometry_guard = True
        try:
            self.ui_window_width_spin.setValue(max(80, int(self.width())))
            self.ui_window_height_spin.setValue(max(80, int(self.height())))
            if hasattr(self, "main_splitter"):
                sizes = self.main_splitter.sizes()
                if len(sizes) >= 2:
                    self.ui_right_width_spin.setValue(max(80, int(sizes[1])))
            if hasattr(self, "right_vertical_splitter"):
                sizes = self.right_vertical_splitter.sizes()
                if sizes:
                    self.ui_info_height_spin.setValue(max(80, int(sizes[0])))
        finally:
            self._ui_geometry_guard = False
        self.statusBar().showMessage(tr("Window geometry synced into Display controls."), 3000)

    def trail_frames_all_changed(self, mode: str) -> None:
        if mode == "before":
            checked = self.before_trail_frames_all_check.isChecked()
            simple = self.before_trail_simple_check.isChecked() if hasattr(self, "before_trail_simple_check") else False
            self.before_trail_frames_spin.setEnabled(self.trail_before_check.isChecked() and not checked and not simple)
        else:
            checked = self.after_trail_frames_all_check.isChecked()
            simple = self.after_trail_simple_check.isChecked() if hasattr(self, "after_trail_simple_check") else False
            self.after_trail_frames_spin.setEnabled(self.trail_after_check.isChecked() and not checked and not simple)
        self.refresh_display()

    def trail_simple_changed(self, mode: str) -> None:
        self.sync_trail_control_states(mode)
        self.refresh_display()

    def set_controls_enabled(self, widgets: Iterable[QWidget], enabled: bool) -> None:
        for widget in widgets:
            try:
                widget.setEnabled(bool(enabled))
            except Exception:
                pass

    def sync_trail_control_states(self, mode: str) -> None:
        if mode == "before":
            enabled = self.trail_before_check.isChecked()
            simple = self.before_trail_simple_check.isChecked()
            widgets = [
                self.before_style_edit,
                self.before_apply_color_all_check,
                self.before_start_color_btn,
                self.before_start_alpha_spin,
                self.before_start_width_spin,
                self.before_trail_simple_check,
                self.before_trail_frames_all_check,
                self.before_persistent_trail_edit,
                self.before_all_trail_btn,
                self.before_pin_trail_btn,
                self.before_clear_trail_btn,
            ]
            frames_all = self.before_trail_frames_all_check.isChecked()
        else:
            enabled = self.trail_after_check.isChecked()
            simple = self.after_trail_simple_check.isChecked()
            widgets = [
                self.after_style_edit,
                self.after_apply_color_all_check,
                self.after_start_color_btn,
                self.after_start_alpha_spin,
                self.after_start_width_spin,
                self.after_trail_simple_check,
                self.after_trail_frames_all_check,
                self.after_persistent_trail_edit,
                self.after_all_trail_btn,
                self.after_pin_trail_btn,
                self.after_clear_trail_btn,
            ]
            frames_all = self.after_trail_frames_all_check.isChecked()
        self.set_controls_enabled(widgets, enabled)
        getattr(self, mode+'_trail_range_edit').setEnabled(enabled)
        getattr(self, mode+'_trail_far_at_edit').setEnabled(enabled and not simple)
        getattr(self, mode+'_trail_far_at_label').setEnabled(enabled and not simple)
        if mode == "before":
            simple = self.before_trail_simple_check.isChecked()
            frames_all = self.before_trail_frames_all_check.isChecked()
            self.before_trail_frames_spin.setEnabled(enabled and not frames_all and not simple)
            self.before_trail_frames_all_check.setEnabled(enabled and not simple)
            self.set_controls_enabled(
                [self.before_end_color_btn, self.before_end_alpha_spin, self.before_end_width_spin],
                enabled and not simple,
            )
            self.set_controls_enabled(
                [self.before_far_hsv_s_edit, self.before_far_hsv_v_edit],
                enabled and not simple and not self.before_apply_color_all_check.isChecked(),
            )
        else:
            simple = self.after_trail_simple_check.isChecked()
            frames_all = self.after_trail_frames_all_check.isChecked()
            self.after_trail_frames_spin.setEnabled(enabled and not frames_all and not simple)
            self.after_trail_frames_all_check.setEnabled(enabled and not simple)
            self.set_controls_enabled(
                [self.after_end_color_btn, self.after_end_alpha_spin, self.after_end_width_spin],
                enabled and not simple,
            )
            self.set_controls_enabled(
                [self.after_far_hsv_s_edit, self.after_far_hsv_v_edit],
                enabled and not simple and not self.after_apply_color_all_check.isChecked(),
            )

    def sync_display_control_states(self) -> None:
        if not hasattr(self, "ids_check"):
            return
        preview_legacy = self.preview_overlay_backend() == "cpu"
        self.set_widget_value_quietly(self.overlay_export_backend_combo,
            {'cpu': 'Qt raster', 'opengl': 'OpenGL'}.get(self.preview_overlay_backend(), 'Auto'))
        # The OpenGL export path still reads both settings even without legacy CUDA.
        for control in (self.overlay_export_batch_spin, self.overlay_export_decode_queue_spin):
            control.setEnabled(not preview_legacy)
        legacy_controls_enabled = preview_legacy
        overlay_gpu_enabled = bool(
            legacy_controls_enabled
            and hasattr(self, "gpu_overlay_check")
            and self.gpu_overlay_check.isChecked()
        )
        if hasattr(self, "overlay_legacy_acceleration_label"):
            self.overlay_legacy_acceleration_label.setEnabled(legacy_controls_enabled)
        if hasattr(self, "overlay_render_mode_combo"):
            self.overlay_render_mode_combo.setEnabled(legacy_controls_enabled)
        if hasattr(self, "gpu_tf32_check"):
            self.gpu_tf32_check.setEnabled(overlay_gpu_enabled)
        if hasattr(self, "gpu_trail_raster_check"):
            self.gpu_trail_raster_check.setEnabled(overlay_gpu_enabled)
        if hasattr(self, "gpu_geometry_check"):
            self.gpu_geometry_check.setEnabled(overlay_gpu_enabled)
        if hasattr(self, "gpu_canvas_warp_check"):
            self.gpu_canvas_warp_check.setEnabled(overlay_gpu_enabled)
        if hasattr(self, "gpu_layer_cache_limit_spin"):
            self.gpu_layer_cache_limit_spin.setEnabled(overlay_gpu_enabled)
        for name in (
            "overlay_preview_workers_spin",
            "overlay_preview_batch_spin",
            "overlay_cache_layers_check",
        ):
            if hasattr(self, name):
                getattr(self, name).setEnabled(legacy_controls_enabled)
        trail_controls_enabled = bool(
            (hasattr(self, "overlay_gpu_trail_check") and self.overlay_gpu_trail_check.isChecked())
            or legacy_controls_enabled
        )
        for name in ("overlay_prefetch_frames_spin", "trail_alpha_bucket_spin", "trail_color_bucket_spin"):
            if hasattr(self, name):
                getattr(self, name).setEnabled(trail_controls_enabled)
        label_states = {
            "overlay_cuda_usage_label": overlay_gpu_enabled,
            "overlay_preview_workers_label": legacy_controls_enabled,
            "overlay_preview_batch_label": legacy_controls_enabled,
            "overlay_trail_prefetch_label": trail_controls_enabled,
            "overlay_cache_layers_label": legacy_controls_enabled,
            "overlay_gpu_layer_cache_limit_label": overlay_gpu_enabled,
            "overlay_trail_alpha_bucket_label": trail_controls_enabled,
            "overlay_trail_color_bucket_label": trail_controls_enabled,
        }
        for name, enabled in label_states.items():
            if hasattr(self, name):
                getattr(self, name).setEnabled(bool(enabled))
        ids_enabled = self.ids_check.isChecked()
        self.set_controls_enabled(
            [
                self.ids_while_playing_check,
                self.id_font_size_spin,
                self.id_font_weight_spin,
                self.id_outline_width_spin,
                self.id_outline_color_btn,
            ],
            ids_enabled or self.track_labels_check.isChecked() or self.confidence_check.isChecked(),
        )
        for kind, enabled in (('id', ids_enabled), ('label', self.track_labels_check.isChecked()),
                              ('confidence', self.confidence_check.isChecked())):
            self.set_controls_enabled(self.track_text_controls[kind], enabled)
        self.confidence_while_playing_check.setEnabled(self.confidence_check.isChecked())
        self.box_thickness_spin.setEnabled(self.box_shape_check.isChecked() or self.point_shape_check.isChecked())

        point_enabled = self.point_shape_check.isChecked()
        fill_enabled = point_enabled and self.point_fill_check.isChecked()
        id_fill_enabled = fill_enabled and self.point_fill_use_id_check.isChecked()
        self.point_size_spin.setEnabled(point_enabled)
        self.point_fill_check.setEnabled(point_enabled)
        self.point_fill_use_id_check.setEnabled(fill_enabled)
        self.point_fill_alpha_spin.setEnabled(fill_enabled)
        self.point_fill_color_btn.setEnabled(fill_enabled and not id_fill_enabled)

        axis_enabled = self.axis_check.isChecked()
        self.set_controls_enabled(
            [
                self.axis_width_spin,
                self.axis_color_btn,
                self.axis_outline_width_spin,
                self.axis_alpha_spin,
                self.axis_tick_len_spin,
                self.axis_tick_min_spacing_spin,
                self.axis_label_font_spin,
                self.axis_label_color_btn,
                self.axis_label_outline_spin,
            ],
            axis_enabled,
        )
        grid_enabled = bool(hasattr(self, "metric_grid_check") and self.metric_grid_check.isChecked())
        if hasattr(self, "metric_grid_color_btn"):
            self.set_controls_enabled(
                [
                    self.metric_grid_color_btn,
                    self.metric_grid_width_spin,
                    self.metric_grid_opacity_spin,
                    self.metric_grid_style_combo,
                    self.metric_grid_size_spin,
                    self.metric_grid_outline_spin,
                    self.metric_grid_scope_combo,
                ],
                grid_enabled,
            )
        self.sync_trail_control_states("before")
        self.sync_trail_control_states("after")
        if hasattr(self, "selection_arrow_always_check"):
            self.selection_arrow_always_check.setEnabled(self.selection_arrow_check.isChecked())
            if not self.selection_arrow_check.isChecked() and self.selection_arrow_always_check.isChecked():
                self.selection_arrow_always_check.blockSignals(True)
                self.selection_arrow_always_check.setChecked(False)
                self.selection_arrow_always_check.blockSignals(False)

        self.update_view_geometry_controls()
        if hasattr(self, "render_mode_combo"):
            self.render_mode_combo.setEnabled(True)
        render_mode = self.render_mode_combo.currentText().strip().lower() if hasattr(self, "render_mode_combo") else "cpu_frames"
        mpv_gl = render_mode == "mpv_gl"
        backend = self.decoder_backend_combo.currentText().strip().lower() if hasattr(self, "decoder_backend_combo") else "opencv"
        ffmpeg_backend = backend == "ffmpeg"
        self.decoder_seek_label.setEnabled(ffmpeg_backend)
        self.decoder_seek_combo.setEnabled(ffmpeg_backend)
        self.decoder_hwaccel_combo.setEnabled(ffmpeg_backend and not self.software_decode_only)
        self.decoder_codec_combo.setEnabled(ffmpeg_backend and not self.software_decode_only)
        self.decoder_threads_spin.setEnabled(ffmpeg_backend)
        self.decoder_ffmpeg_edit.setEnabled(ffmpeg_backend)
        self.decoder_ffmpeg_browse_btn.setEnabled(ffmpeg_backend)
        self.native_hwaccel_combo.setEnabled(mpv_gl and not self.raster_only)
        use_libmpv = mpv_gl or self.preview_audio_check.isChecked()
        self.libmpv_path_edit.setEnabled(use_libmpv)
        self.libmpv_path_browse_btn.setEnabled(use_libmpv)
        self.render_gpu_combo.setEnabled(
            self.opengl_mode_combo.currentText() in ("Auto", "Hardware") and self.render_gpu_combo.count() > 1)
        self.update_decoder_device_states()
        self.sync_reverse_playback_state()

    def seek_preview_options_changed(self, _value=None):
        self.seek_preview_width.setEnabled(self.seek_preview_check.isChecked())
        self.seek_preview_width_label.setEnabled(self.seek_preview_check.isChecked())
        if hasattr(self,'seek_thumbnail'):
            self.seek_thumbnail.configure()

    def selection_arrow_options_changed(self, *_args) -> None:
        self.sync_display_control_states()
        if not self.selection_arrow_check.isChecked():
            self.clear_selection_indicator()
            return
        self.request_selection_indicator(self.current_frame)
        self.refresh_display()

    def camera_canvas_mode(self):
        group = getattr(self, '_camera_canvas_buttons', None)
        return 'fixed_canvas' if group is not None and group.checkedId() == 1 else 'fixed_video'

    def set_camera_canvas_mode(self, mode, *, refresh=True, force=False):
        if mode not in ('fixed_video', 'fixed_canvas'):
            raise ValueError('Unknown View Geometry mode')
        previous = self.camera_canvas_mode()
        self._camera_canvas_buttons.button(int(mode == 'fixed_canvas')).setChecked(True)
        if previous != mode or force:
            self._camera_canvas_cache = None
            self._camera_canvas_preview = None
            if refresh:
                self.camera_canvas_expand_changed()

    def camera_canvas_expand_changed(self) -> None:
        if not hasattr(self, "canvas"):
            return
        self.refresh_display()

    def refresh_display(self, *_args) -> None:
        if getattr(self, "_loading_display_settings", False):
            return
        self.sync_display_control_states()
        if hasattr(self, "canvas"):
            self.show_frame(self.current_frame, update_panels=False)

    def marker_mode_changed(self, mode: str) -> None:
        if mode == "box" and self.box_shape_check.isChecked() and self.point_shape_check.isChecked():
            self.point_shape_check.blockSignals(True)
            self.point_shape_check.setChecked(False)
            self.point_shape_check.blockSignals(False)
        elif mode == "point" and self.point_shape_check.isChecked() and self.box_shape_check.isChecked():
            self.box_shape_check.blockSignals(True)
            self.box_shape_check.setChecked(False)
            self.box_shape_check.blockSignals(False)
        self.refresh_display()

    def update_color_button(self, button: QPushButton, color: QColor) -> None:
        style = f"background-color: rgb({color.red()}, {color.green()}, {color.blue()});"
        style += 'color: white;' if color.lightness() < 128 else 'color: black;'
        if any(button is controls[key] for controls in getattr(self, 'hud_controls', {}).values()
               for key in ('color_btn', 'outline_color_btn')):
            style += 'padding: 2px 4px;'
        if button.styleSheet() != style:
            button.setStyleSheet(style)

    def pick_plain_color(self, which: str) -> None:
        current = {
            "id_outline": self.id_outline_color,
            "axis": self.axis_color,
            "axis_label": self.axis_label_color,
            "metric_grid": self.metric_grid_color,
            "point_fill": self.point_fill_color,
        }.get(which, QColor(255, 255, 255))
        color = QColorDialog.getColor(current, self, tr('Pick {which} color',which=tr(which)))
        if not color.isValid():
            return
        if which == "id_outline":
            self.id_outline_color = QColor(color)
            self.update_color_button(self.id_outline_color_btn, self.id_outline_color)
        elif which == "axis":
            self.axis_color = QColor(color)
            self.update_color_button(self.axis_color_btn, self.axis_color)
        elif which == "axis_label":
            self.axis_label_color = QColor(color)
            self.update_color_button(self.axis_label_color_btn, self.axis_label_color)
        elif which == "metric_grid":
            self.metric_grid_color = QColor(color)
            self.update_color_button(self.metric_grid_color_btn, self.metric_grid_color)
        elif which == "point_fill":
            self.point_fill_color = QColor(color)
            self.point_fill_use_id_check.setChecked(False)
            self.update_color_button(self.point_fill_color_btn, self.point_fill_color)
        self.schedule_settings_dirty_state()
        self.refresh_display()

    def pick_hud_color(self, name, *, outline=False):
        colors = self.hud_outline_colors if outline else self.hud_colors
        color = QColorDialog.getColor(colors[name], self, tr('Pick {name} {part} color',name=tr(name),part=tr('outline' if outline else 'font')))
        if color.isValid():
            colors[name] = QColor(color)
            self.update_color_button(self.hud_controls[name]['outline_color_btn' if outline else 'color_btn'], color)
            self.schedule_settings_dirty_state()
            self.refresh_display()

    def pick_trail_color(self, which: str, *, end: bool = False) -> None:
        attr = f"{which}_{'end' if end else 'start'}_color"
        btn = getattr(self, f"{which}_{'end' if end else 'start'}_color_btn")
        current = getattr(self, attr)
        color = QColorDialog.getColor(current, self, tr('Pick {which} {part} trail color',which=tr(which),part=tr('end' if end else 'start')))
        if not color.isValid():
            return
        setattr(self, attr, QColor(color))
        self.update_color_button(btn, QColor(color))
        self.schedule_settings_dirty_state()
        self.refresh_display()

    def parse_id_text(self, text: str) -> set[int]:
        ids: set[int] = set()
        for raw in str(text or "").replace("，", ",").replace(";", ",").split(","):
            part = raw.strip()
            if not part:
                continue
            if "-" in part:
                left, right = part.split("-", 1)
                start = safe_int(left, None)
                end = safe_int(right, None)
                if start is None or end is None:
                    continue
                if start > end:
                    start, end = end, start
                ids.update(range(int(start), int(end) + 1))
            else:
                value = safe_int(part, None)
                if value is not None:
                    ids.add(int(value))
        return ids

    def trail_mode_widgets(self, which: str) -> tuple[QCheckBox, QLineEdit]:
        if which == "before":
            return self.before_all_trail_btn, self.before_persistent_trail_edit
        return self.after_all_trail_btn, self.after_persistent_trail_edit

    def trail_all_ids_changed(self, which: str | None = None) -> None:
        modes = [which] if which in {"before", "after"} else ["before", "after"]
        for mode in modes:
            all_check, edit = self.trail_mode_widgets(mode)
            checked = all_check.isChecked()
            edit.setEnabled(not checked)
            edit.setPlaceholderText(tr("All IDs" if checked else "IDs, e.g. 12, 107, 200-203"))
            if checked:
                edit.blockSignals(True)
                edit.clear()
                edit.blockSignals(False)
        self.persistent_trails_text_changed(which)
        self.sync_display_control_states()

    def persistent_trails_text_changed(self, which: str | None = None) -> None:
        if which in {None, "before"} and hasattr(self, "before_persistent_trail_edit"):
            if getattr(self, "before_all_trail_btn", None) is not None and self.before_all_trail_btn.isChecked():
                self.persistent_before_trail_ids = self.all_track_ids()
                self.persistent_before_trail_manual_names = self.manual_track_name_set()
            else:
                text = self.before_persistent_trail_edit.text()
                self.persistent_before_trail_ids = self.parse_id_text(text) & self.all_track_ids()
                self.persistent_before_trail_manual_names = self.parse_manual_id_text(text)
        if which in {None, "after"} and hasattr(self, "after_persistent_trail_edit"):
            if getattr(self, "after_all_trail_btn", None) is not None and self.after_all_trail_btn.isChecked():
                self.persistent_after_trail_ids = self.all_track_ids()
                self.persistent_after_trail_manual_names = self.manual_track_name_set()
            else:
                text = self.after_persistent_trail_edit.text()
                self.persistent_after_trail_ids = self.parse_id_text(text) & self.all_track_ids()
                self.persistent_after_trail_manual_names = self.parse_manual_id_text(text)
        self.persistent_trail_ids = set(getattr(self, "persistent_before_trail_ids", set())) | set(getattr(self, "persistent_after_trail_ids", set()))
        self.refresh_display()

    def format_id_set(self, ids: set[int]) -> str:
        return ranges_to_text(contiguous_ranges(int(tid) for tid in ids))

    def format_trail_targets(self, ids: set[int], manual_names: set[str]) -> str:
        chunks: list[str] = []
        if ids:
            chunks.append(self.format_id_set(set(int(tid) for tid in ids)))
        chunks.extend(sorted(str(name) for name in manual_names if str(name).strip()))
        return ", ".join(chunks)

    def normalize_persistent_trail_text(self, which: str | None = None) -> None:
        self.persistent_trails_text_changed(which)
        if which in {None, "before"} and hasattr(self, "before_persistent_trail_edit"):
            self.before_persistent_trail_edit.blockSignals(True)
            self.before_persistent_trail_edit.setText("" if self.before_all_trail_btn.isChecked() else self.format_trail_targets(self.persistent_before_trail_ids, self.persistent_before_trail_manual_names))
            self.before_persistent_trail_edit.blockSignals(False)
        if which in {None, "after"} and hasattr(self, "after_persistent_trail_edit"):
            self.after_persistent_trail_edit.blockSignals(True)
            self.after_persistent_trail_edit.setText("" if self.after_all_trail_btn.isChecked() else self.format_trail_targets(self.persistent_after_trail_ids, self.persistent_after_trail_manual_names))
            self.after_persistent_trail_edit.blockSignals(False)

    def pin_selected_trails(self, which: str | None = None) -> None:
        if not (self.trail_before_check.isChecked() or self.trail_after_check.isChecked()):
            QMessageBox.information(self, tr("Trail is off"), tr("Enable Trail before or Trail after first."))
            return
        selected_manual_names = set(self.selected_manual_names())
        if not self.selected_track_ids and not selected_manual_names:
            QMessageBox.information(self, tr("No selected ID"), tr("Select one or more boxes first."))
            return
        target_ids = {int(tid) for tid in self.selected_track_ids}
        modes = [which] if which in {"before", "after"} else []
        if not modes:
            if self.trail_before_check.isChecked():
                modes.append("before")
            if self.trail_after_check.isChecked():
                modes.append("after")
        for mode in modes:
            if mode == "before":
                if self.before_all_trail_btn.isChecked():
                    self.before_all_trail_btn.blockSignals(True)
                    self.before_all_trail_btn.setChecked(False)
                    self.before_all_trail_btn.blockSignals(False)
                    self.before_persistent_trail_edit.setEnabled(True)
                self.persistent_before_trail_ids.update(target_ids)
                self.persistent_before_trail_manual_names.update(selected_manual_names)
                self.before_persistent_trail_edit.blockSignals(True)
                self.before_persistent_trail_edit.setText(self.format_trail_targets(self.persistent_before_trail_ids, self.persistent_before_trail_manual_names))
                self.before_persistent_trail_edit.blockSignals(False)
            elif mode == "after":
                if self.after_all_trail_btn.isChecked():
                    self.after_all_trail_btn.blockSignals(True)
                    self.after_all_trail_btn.setChecked(False)
                    self.after_all_trail_btn.blockSignals(False)
                    self.after_persistent_trail_edit.setEnabled(True)
                self.persistent_after_trail_ids.update(target_ids)
                self.persistent_after_trail_manual_names.update(selected_manual_names)
                self.after_persistent_trail_edit.blockSignals(True)
                self.after_persistent_trail_edit.setText(self.format_trail_targets(self.persistent_after_trail_ids, self.persistent_after_trail_manual_names))
                self.after_persistent_trail_edit.blockSignals(False)
        self.persistent_trail_ids = set(self.persistent_before_trail_ids) | set(self.persistent_after_trail_ids)
        self.refresh_display()

    def pin_all_trails(self, which: str | None = None) -> None:
        target_ids = self.all_track_ids()
        target_manual_names = self.manual_track_name_set()
        if not target_ids and not target_manual_names:
            return
        modes = [which] if which in {"before", "after"} else ["before", "after"]
        for mode in modes:
            if mode == "before":
                self.before_all_trail_btn.setChecked(True)
            elif mode == "after":
                self.after_all_trail_btn.setChecked(True)
        self.persistent_trails_text_changed(which)

    def clear_persistent_trails(self, which: str | None = None) -> None:
        if which in {None, "before"} and hasattr(self, "before_persistent_trail_edit"):
            if self.before_all_trail_btn.isChecked():
                self.before_all_trail_btn.blockSignals(True)
                self.before_all_trail_btn.setChecked(False)
                self.before_all_trail_btn.blockSignals(False)
                self.before_persistent_trail_edit.setEnabled(True)
            self.persistent_before_trail_ids.clear()
            self.persistent_before_trail_manual_names.clear()
            self.before_persistent_trail_edit.clear()
        if which in {None, "after"} and hasattr(self, "after_persistent_trail_edit"):
            if self.after_all_trail_btn.isChecked():
                self.after_all_trail_btn.blockSignals(True)
                self.after_all_trail_btn.setChecked(False)
                self.after_all_trail_btn.blockSignals(False)
                self.after_persistent_trail_edit.setEnabled(True)
            self.persistent_after_trail_ids.clear()
            self.persistent_after_trail_manual_names.clear()
            self.after_persistent_trail_edit.clear()
        self.persistent_trail_ids = set(getattr(self, "persistent_before_trail_ids", set())) | set(getattr(self, "persistent_after_trail_ids", set()))
        self.refresh_display()

    def all_track_ids(self) -> set[int]:
        lab = getattr(getattr(self,'inference_ui',None),'lab',None)
        if lab is not None and lab.active() and not getattr(self,'_preview_native_edit',False):
            return {int(r['track']) for r in lab.source.summaries()}
        revision = self.session.navigation_revision
        if getattr(self, "_all_track_ids_revision", None) == revision:
            return set(self._all_track_ids_cache)
        if self.session.working_df.empty or "track_id" not in self.session.working_df.columns:
            return set()
        values = pd.to_numeric(pd.Series(self.session.working_df["track_id"].unique()), errors="coerce").dropna()
        result = set(values.astype(int))
        self._all_track_ids_cache = frozenset(result)
        self._all_track_ids_revision = revision
        return result

    def target_color_ids(self) -> set[int]:
        if self.selected_track_ids or self.selected_manual_names():
            return set(int(tid) for tid in self.selected_track_ids)
        return self.all_track_ids()

    def target_color_manual_names(self) -> set[str]:
        selected = {str(name).strip() for name in self.selected_manual_names() if str(name).strip()}
        if selected or self.selected_track_ids:
            return selected
        return self.manual_track_name_set()

    def parse_color_text(self, text: str) -> list[tuple[int, int, int]]:
        colors: list[tuple[int, int, int]] = []
        for part in re.split(r"[;\n]+", str(text or "")):
            item = part.strip()
            if not item:
                continue
            hex_match = re.fullmatch(r"#?([0-9a-fA-F]{6})", item)
            if hex_match:
                raw = hex_match.group(1)
                colors.append((int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)))
                continue
            nums = [safe_int(v.strip(), None) for v in item.replace("，", ",").split(",")]
            if len(nums) >= 3 and all(v is not None for v in nums[:3]):
                colors.append(tuple(max(0, min(255, int(v))) for v in nums[:3]))
        return colors

    def rgb_distance(self, a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
        return math.sqrt(sum((int(a[i]) - int(b[i])) ** 2 for i in range(3)))

    def generated_id_color(self, tid: int, avoid: list[tuple[int, int, int]]) -> tuple[int, int, int]:
        from rendering.overlay_data_store import deterministic_track_rgb
        first = deterministic_track_rgb(tid)
        if not avoid:
            return first
        best, best_score = first, -1
        for step in range(32):
            color = deterministic_track_rgb(tid + step * 37)
            score = min(self.rgb_distance(color, other) for other in avoid)
            if score > best_score:
                best, best_score = color, score
            if score >= 90:
                break
        return best

    def generated_manual_id_color(self, name: str, avoid: list[tuple[int, int, int]]) -> tuple[int, int, int]:
        seed = sum((idx + 1) * ord(ch) for idx, ch in enumerate(str(name))) or 1
        reserved = list(avoid) + list(MANUAL_ID_RESERVED_COLORS)
        reserved_state_colors = list(MANUAL_ID_RESERVED_COLORS)
        rng = np.random.default_rng(800000 + int(seed % 900000))
        best = (80, 160, 255)
        best_score = -1.0
        for _ in range(512):
            color = tuple(int(v) for v in rng.integers(35, 236, size=3))
            # Keep manual identities visually separate from confirmed merged
            # bee/hornet boxes even when many manual IDs already occupy the
            # remaining palette. This is a hard state-color exclusion, not
            # merely one term in the best-candidate score.
            if min(self.rgb_distance(color, state_color) for state_color in reserved_state_colors) < 90.0:
                continue
            score = min((self.rgb_distance(color, avoid_color) for avoid_color in reserved), default=255.0)
            if score > best_score:
                best = color
                best_score = score
            if score >= 115:
                break
        return best

    def assign_id_colors(self) -> None:
        ids = self.target_color_ids()
        manual_names = self.target_color_manual_names()
        if not ids and not manual_names:
            return
        avoid = self.parse_color_text(self.avoid_colors_edit.text()) if self.avoid_colors_check.isChecked() else []
        recent = []
        for tid in sorted(ids):
            color = self.generated_id_color(int(tid), avoid + recent[-10:])
            self.id_color_overrides[int(tid)] = color
            recent.append(color)
        manual_avoid = list(avoid)
        manual_avoid.extend(tuple(color) for color in self.manual_id_color_overrides.values())
        for name in sorted(manual_names):
            color = self.generated_manual_id_color(str(name), manual_avoid)
            self.manual_id_color_overrides[str(name)] = color
            manual_avoid.append(color)
        self.last_id_color_button_color = None
        self.update_id_color_button()
        self.schedule_settings_dirty_state()
        self.refresh_display()

    def change_selected_id_color(self) -> None:
        ids = self.target_color_ids()
        manual_names = self.target_color_manual_names()
        if not ids and not manual_names:
            return
        if ids:
            first = next(iter(sorted(ids)))
            current_tuple = self.id_color_overrides.get(first)
            if current_tuple is None:
                bgr = track_color(first)
                current_tuple = (int(bgr[2]), int(bgr[1]), int(bgr[0]))
        else:
            first_name = next(iter(sorted(manual_names)))
            current_tuple = self.manual_name_rgb(first_name)
        current = QColor(*current_tuple)
        color = QColorDialog.getColor(current, self, tr("Choose ID color"))
        if not color.isValid():
            return
        rgb = self.color_tuple(color)
        for tid in ids:
            self.id_color_overrides[int(tid)] = rgb
        for name in manual_names:
            self.manual_id_color_overrides[str(name)] = rgb
        self.last_id_color_button_color = QColor(color)
        self.update_id_color_button()
        self.schedule_settings_dirty_state()
        self.refresh_display()

    def update_id_color_button(self) -> None:
        if not hasattr(self, "change_id_color_btn"):
            return
        ids = set(int(tid) for tid in self.selected_track_ids)
        manual_names = {str(name).strip() for name in self.selected_manual_names() if str(name).strip()}
        if ids or manual_names:
            rgbs: list[tuple[int, int, int]] = []
            for tid in sorted(ids):
                rgb = self.id_color_overrides.get(tid)
                if rgb is None:
                    bgr = track_color(tid)
                    rgb = (int(bgr[2]), int(bgr[1]), int(bgr[0]))
                rgbs.append(rgb)
                if rgb != rgbs[0]:
                    break
            if not rgbs or rgbs[-1] == rgbs[0]:
                for name in sorted(manual_names):
                    rgbs.append(self.manual_name_rgb(name))
                    if rgbs[-1] != rgbs[0]:
                        break
            first_rgb = rgbs[0]
            uniform = rgbs[-1] == first_rgb
            total = len(ids) + len(manual_names)
            if total == 1 and ids:
                label = f"ID {display_track_id(next(iter(sorted(ids))))} color"
            elif total == 1:
                label = f"ID {next(iter(sorted(manual_names)))} color"
            else:
                label = f"{total} ID colors"
            self.change_id_color_btn.setText(tr(label))
            if uniform:
                self.update_color_button(self.change_id_color_btn, QColor(*first_rgb))
            else:
                self.change_id_color_btn.setStyleSheet("")
        elif self.last_id_color_button_color is not None:
            self.change_id_color_btn.setText(tr("ID color"))
            self.update_color_button(self.change_id_color_btn, self.last_id_color_button_color)
        else:
            self.change_id_color_btn.setText(tr("ID color"))
            self.change_id_color_btn.setStyleSheet("")

    def start_pick_avoid_color(self) -> None:
        self.picking_avoid_color = True
        self.statusBar().showMessage(tr("Click a video pixel to append an avoided RGB color."))

    def append_avoid_color(self, rgb: tuple[int, int, int]) -> None:
        text = self.avoid_colors_edit.text().strip()
        addition = f"{int(rgb[0])},{int(rgb[1])},{int(rgb[2])}"
        self.avoid_colors_edit.setText((text + "; " + addition) if text else addition)
        self.avoid_colors_check.setChecked(True)
