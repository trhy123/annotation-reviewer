from __future__ import annotations
from ui.help_text import help_message, set_help
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtCore import QProcess
from PySide6.QtCore import QSize
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtGui import QImage
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QAbstractItemView
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QDialog
from PySide6.QtWidgets import QGridLayout
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QLabel
from PySide6.QtWidgets import QListWidget
from PySide6.QtWidgets import QListWidgetItem
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QPushButton
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QTabWidget
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import parse_frame_ranges
from core.reviewer_core import safe_float
from typing import Any
import cv2
import math
from app.config import DEFAULT_MODEL_PATH, resolve_config_path
from ui.timeline import TrajectoryTimelineMarker
from ui.tracking_widgets import TemplatePreview, TrackingActionBar
from ui.widgets import QComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit


class OperationsTrackingMixin:
    def _build_tracking_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(2, 1, 2, 1)
        layout.setSpacing(2)
        common = QGridLayout()
        panel.track_id = QLineEdit()
        panel.target_label = QLabel("Track ID:")
        panel.track_id.setPlaceholderText("ID")
        panel.confirm_id = QPushButton("Use ID")
        panel.new_id = QPushButton("New")
        for button in (panel.confirm_id, panel.new_id):
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(button.text()) + 14)
        panel.class_name = QComboBox()
        panel.class_name.setEditable(True)
        panel.class_name.addItems(["bee", "hornet"])
        panel.assist = QComboBox()
        panel.assist.addItems(["None", "Edge", "YOLO"])
        set_help(panel.assist, help_message('operations.tracking.assist'))
        for widget, column in ((panel.target_label, 0), (panel.track_id, 1), (panel.confirm_id, 2), (panel.new_id, 3), (QLabel("Class:"), 4), (panel.class_name, 5), (QLabel("Assist:"), 6), (panel.assist, 7)):
            common.addWidget(widget, 0, column)
        panel.identity = [panel.track_id, panel.confirm_id, panel.new_id, panel.class_name]
        panel.box_mode = QComboBox()
        panel.box_mode.addItems(["Fixed box", "Previous box"])
        panel.manual_width, panel.manual_height = SimpleIntEdit(), SimpleIntEdit()
        for edit in (panel.manual_width, panel.manual_height):
            edit.setRange(1, 65535)
            edit.setValue(9)
        panel.auto_next = QCheckBox("Auto next")
        panel.auto_next.setChecked(True)
        set_help(panel.auto_next, help_message('operations.tracking.auto_next'))
        panel.overwrite = QCheckBox("Overwrite")
        set_help(panel.overwrite, help_message('operations.tracking.overwrite'))
        panel.show_trail = QCheckBox("Show trail")
        panel.show_trail.setChecked(self.trail_before_check.isChecked())
        common.addWidget(panel.box_mode, 1, 0, 1, 2)
        common.addWidget(QLabel("Box W/H:"), 1, 2)
        common.addWidget(panel.manual_width, 1, 3)
        common.addWidget(panel.manual_height, 1, 4)
        common.addWidget(panel.auto_next, 1, 5)
        common.addWidget(panel.overwrite, 1, 6, 1, 2)
        panel.status = QLabel("Select a box to reuse its ID/size, or enter an ID. Alt+click adds points.")
        panel.status.setWordWrap(False)
        panel.status.setMinimumWidth(0)
        panel.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        panel.status.setToolTip(panel.status.text())
        common.addWidget(panel.status, 2, 0, 1, 8)
        layout.addLayout(common)
        layout.addSpacing(12)
        panel.subtabs = QTabWidget()
        panel.subtabs.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Ignored)
        layout.addWidget(panel.subtabs)
        corner = TrackingActionBar()
        buttons = QHBoxLayout(corner)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(3)
        panel.cancel, panel.finish, panel.auto_start = QPushButton("Cancel"), QPushButton("Finish"), QPushButton("Start")
        panel.auto_start.setCheckable(True)
        set_help(panel.cancel, help_message('operations.tracking.cancel'))
        set_help(panel.finish, help_message('operations.tracking.finish'))
        set_help(panel.auto_start, help_message('operations.tracking.auto_start'))
        for button in (panel.cancel, panel.finish, panel.auto_start):
            original_width = max(button.sizeHint().width(), button.fontMetrics().horizontalAdvance("Resume Auto" if button is panel.auto_start else button.text()) + 18)
            button.setProperty("compactWidth", round(original_width * 2 / 3))
            button.setFixedHeight(button.sizeHint().height())
            button.setStyleSheet("QPushButton { padding-left: 3px; padding-right: 3px; }")
            buttons.addWidget(button)
        panel.subtabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
        corner.setMinimumSize(buttons.minimumSize())
        panel.manual_start = panel.auto_start

        auto = QWidget()
        ag = QGridLayout(auto)
        panel.keyframe = QPushButton("Add Template")
        panel.keyframe.setCheckable(True)
        set_help(panel.keyframe, help_message('operations.tracking.keyframe'))
        panel.edit_template, panel.edit_search = QPushButton("Template area"), QPushButton("Search area")
        panel.edit_template.setCheckable(True)
        panel.edit_search.setCheckable(True)
        panel.mark_offset = QPushButton("Mark offset")
        panel.mark_offset.setCheckable(True)
        set_help(panel.mark_offset, help_message('operations.tracking.mark_offset'))
        ag.addWidget(QLabel("Template:"), 0, 0)
        ag.addWidget(panel.keyframe, 0, 1, 1, 2)
        ag.addWidget(panel.edit_template, 0, 3, 1, 2)
        ag.addWidget(panel.edit_search, 0, 5, 1, 2)
        ag.addWidget(panel.mark_offset, 0, 7, 1, 2)
        panel.search_mode = QComboBox()
        panel.search_mode.addItems(["Predict", "Follow", "Fixed", "Cursor"])
        panel.rate_label = QLabel("0.00x")
        set_help(panel.rate_label, help_message('operations.tracking.rate_label'))
        ag.addWidget(QLabel("Search:"), 1, 0)
        ag.addWidget(panel.search_mode, 1, 1, 1, 2)
        panel.reverse = QCheckBox("Reverse")
        set_help(panel.reverse, help_message('operations.tracking.reverse'))
        panel.guided = QCheckBox("Mouse guided")
        set_help(panel.guided, help_message('operations.tracking.guided'))
        ag.addWidget(panel.reverse, 1, 3, 1, 1, alignment=Qt.AlignRight)
        ag.addWidget(panel.guided, 1, 4, 1, 2, alignment=Qt.AlignRight)
        ag.addWidget(QLabel("Rate:"), 1, 6, alignment=Qt.AlignRight)
        ag.addWidget(panel.rate_label, 1, 7, 1, 2)
        panel.threshold, panel.margin = SimpleFloatEdit(), SimpleFloatEdit()
        panel.score_value, panel.margin_value = QLabel("Score:  00.0%"), QLabel("Margin: 0.0%")
        set_help(panel.score_value, help_message('operations.tracking.score_value'))
        set_help(panel.margin_value, help_message('operations.tracking.margin_value'))
        ag.addWidget(panel.score_value, 2, 0, 1, 1)
        ag.addWidget(QLabel("≥%:"), 2, 1, alignment=Qt.AlignRight)
        ag.addWidget(panel.threshold, 2, 2)
        ag.addWidget(panel.margin_value, 3, 0, 1, 1)
        ag.addWidget(QLabel("≥%:"), 3, 1, alignment=Qt.AlignRight)
        ag.addWidget(panel.margin, 3, 2)
        panel.evolution, panel.tether = SimpleFloatEdit(), SimpleFloatEdit()
        set_help(panel.evolution, help_message('operations.tracking.evolution'))
        set_help(panel.tether, help_message('operations.tracking.tether'))
        panel.stop_mode = QComboBox()
        panel.stop_mode.addItems(["Poor match", "No match", "Never"])
        ag.addWidget(QLabel("Stop due to:"), 2, 3, alignment=Qt.AlignRight)
        ag.addWidget(panel.stop_mode, 2, 4, 1, 3)
        ag.addWidget(panel.show_trail, 2, 7, 1, 2)
        ag.addWidget(QLabel("Evolution %:"), 3, 3, alignment=Qt.AlignRight)
        ag.addWidget(panel.evolution, 3, 4)
        ag.addWidget(QLabel("Tether %:"), 3, 5, alignment=Qt.AlignRight)
        ag.addWidget(panel.tether, 3, 6)
        panel.delete_range=QPushButton('Delete')
        set_help(panel.delete_range, help_message('operations.tracking.delete_range'))
        ag.addWidget(panel.delete_range,3, 7, 1, 2)
        ag.setAlignment(Qt.AlignmentFlag.AlignTop)
        panel.subtabs.addTab(auto, "Track Motion")

        templates = QWidget()
        tg = QGridLayout(templates)
        panel.template_list = QListWidget()
        panel.template_list.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Ignored)
        panel.template_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        panel.template_list.setIconSize(QSize(56, 42))
        set_help(panel.template_list, help_message('operations.tracking.template_list'))
        panel.template_preview = TemplatePreview()
        panel.template_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        panel.template_preview.setMinimumSize(0, 0)
        panel.template_preview.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        panel.remove_template = QPushButton("Remove selected")
        panel.only_templates = QPushButton("Use selected only")
        panel.enable_templates = QPushButton("Enable all")
        tg.addWidget(panel.remove_template, 0, 0, 1, 3)
        tg.addWidget(panel.only_templates, 0, 3, 1, 3)
        tg.addWidget(panel.enable_templates, 0, 6, 1, 2)
        tg.addWidget(panel.template_list, 1, 0, 2, 5)
        tg.addWidget(panel.template_preview, 1, 5, 2, 3)
        tg.setRowStretch(0, 1)
        panel.subtabs.addTab(templates, "Templates")

        weights = QWidget()
        wg = QGridLayout(weights)
        panel.weights = []
        for index, (name, label, value) in enumerate((("luminance", "Luma %:", 35), ("gradient", "Gradient %:", 30), ("color", "Color %:", 15), ("edge", "Edge %:", 15), ("motion", "Motion %:", 5))):
            edit = SimpleFloatEdit()
            edit.setRange(0, 100)
            edit.setValue(value)
            panel.weights.append(edit)
            setattr(panel, name+"_weight", edit)
            wg.addWidget(QLabel(label), index//4, (index%4)*2, alignment=Qt.AlignRight)
            wg.addWidget(edit, index//4, (index%4)*2+1)
        panel.rotation_search, panel.scale_search = QCheckBox("Rotate ±°:"), QCheckBox("Scale ±%:")
        panel.rotation_range, panel.scale_range = SimpleFloatEdit(), SimpleFloatEdit()
        panel.rotation_range.setRange(0, 180)
        panel.rotation_range.setValue(30)
        panel.scale_range.setRange(0, 75)
        panel.scale_range.setValue(20)
        wg.addWidget(panel.rotation_search, 2, 0, alignment=Qt.AlignRight)
        wg.addWidget(panel.rotation_range, 2, 1)
        wg.addWidget(panel.scale_search, 2, 2, alignment=Qt.AlignRight)
        wg.addWidget(panel.scale_range, 2, 3)
        panel.offset_x, panel.offset_y = SimpleFloatEdit(), SimpleFloatEdit()
        for edit in (panel.offset_x, panel.offset_y):
            edit.setRange(-65535, 65535)
            set_help(edit, help_message('operations.tracking.edit'))
        wg.addWidget(QLabel("Offset X:"), 2, 4, alignment=Qt.AlignRight)
        wg.addWidget(panel.offset_x, 2, 5)
        wg.addWidget(QLabel("Offset Y:"), 2, 6, alignment=Qt.AlignRight)
        wg.addWidget(panel.offset_y, 2, 7)
        panel.prefetch = QCheckBox('Decode ahead')
        panel.prefetch.setChecked(str(self.settings.value('tracking/prefetch','1')).lower() not in ('0','false'))
        set_help(panel.prefetch, help_message('operations.tracking.prefetch'))
        panel.match_workers = SimpleIntEdit()
        panel.match_workers.setRange(1,16)
        panel.match_workers.setValue(int(self.settings.value('tracking/match_workers',4)))
        set_help(panel.match_workers, help_message('operations.tracking.match_workers'))
        wg.addWidget(panel.prefetch, 3, 0, 1, 2)
        wg.addWidget(QLabel('Match workers:'), 3, 2, 1, 1, alignment=Qt.AlignRight)
        wg.addWidget(panel.match_workers, 3, 3)
        panel.prefetch.toggled.connect(lambda value:self.settings.setValue('tracking/prefetch',int(value)))
        panel.match_workers.valueChanged.connect(lambda value:self.settings.setValue('tracking/match_workers',int(value)))
        panel.subtabs.addTab(weights, "Match weights")
        for edit, value in ((panel.threshold, 72), (panel.margin, 6), (panel.evolution, 5), (panel.tether, 10)):
            edit.setRange(0, 100)
            edit.setValue(value)
        for edit in panel.findChildren(SimpleFloatEdit):
            edit.setDecimals(3)
            edit.setDisplayDecimals(2)
        for edit in [*panel.findChildren(SimpleFloatEdit), *panel.findChildren(SimpleIntEdit)]:
            edit.setAutoMinimumWidth(False)
            edit.setPreferredWidth(32)
            edit.setMinimumWidth(0)
        for combo in panel.findChildren(QComboBox):
            combo.setMinimumWidth(0)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(3)
        for grid in (common, ag, tg, wg):
            grid.setContentsMargins(2, 1, 2, 1)
            grid.setHorizontalSpacing(4)
            grid.setVerticalSpacing(2)
            for column in range(8):
                grid.setColumnStretch(column, 1)
        for name in ("pick_trail", "curve_start", "curve_end", "curve_mode", "edit_curve", "add_anchor", "remove_anchor", "apply_curve", "discard_curve", "anchors", "curve_from_current", "curve_to_current"):
            setattr(panel, name, getattr(self.trajectory_panel, name))
        self._tracking_approved_id = None
        panel.track_id.textChanged.connect(lambda _text: setattr(self, "_tracking_approved_id", None))
        return panel

    def connect_tracking_controls(self) -> None:
        ctrl = self.tracking_controller
        panel = ctrl.panel
        panel.new_id.clicked.connect(ctrl.new_id)
        panel.delete_range.clicked.connect(self.show_tracking_delete_range)
        panel.confirm_id.clicked.connect(lambda: ctrl.correct_camera() if ctrl.camera_anchor is not None else self.confirm_tracking_id())
        panel.track_id.returnPressed.connect(self.confirm_tracking_id)
        panel.assist.currentTextChanged.connect(ctrl.assist_changed)
        panel.template_list.itemSelectionChanged.connect(self.preview_tracking_template)
        panel.template_list.itemChanged.connect(self.tracking_template_checked)
        panel.template_list.itemDoubleClicked.connect(lambda item: ctrl.choose_template(item.data(Qt.ItemDataRole.UserRole)))
        panel.remove_template.clicked.connect(self.remove_tracking_templates)
        panel.only_templates.clicked.connect(lambda: self.enable_tracking_templates(selected_only=True))
        panel.enable_templates.clicked.connect(lambda: self.enable_tracking_templates(selected_only=False))
        panel.pick_trail.toggled.connect(lambda: self.tracking_input.set_hover(None))
        tp = self.trajectory_panel
        tp.tool.currentIndexChanged.connect(self.trajectory_tool_changed)
        self.all_frames_check.toggled.connect(self.trajectory_scope_changed)
        tp.pick_segment.toggled.connect(lambda _checked: self.update_tracking_controls())
        tp.kind.currentTextChanged.connect(lambda value: self.trajectory_anchor_option('kind', value))
        tp.lock.toggled.connect(lambda value: self.trajectory_anchor_option('locked', value))
        tp.mapping.currentTextChanged.connect(lambda value: self.trajectory_anchor_option('mapping', value))
        self._trajectory_smooth_timer = QTimer(self)
        self._trajectory_smooth_timer.setSingleShot(True)
        self._trajectory_smooth_timer.setInterval(180)
        self._trajectory_smooth_timer.timeout.connect(self.preview_trajectory_parameters)
        for widget in (tp.smooth_window, tp.smooth_order, tp.strength, tp.tolerance, tp.max_deviation):
            widget.valueChanged.connect(self.schedule_trajectory_fit)
        for field in (tp.influence,tp.acceleration,tp.turns,tp.transition):
            field.valueChanged.connect(self.schedule_trajectory_fit)
        tp.redistribute_preset.currentTextChanged.connect(self.redistribute_preset_changed)
        tp.endpoints.currentTextChanged.connect(self.schedule_trajectory_fit)
        self.redistribute_preset_changed()
        tp.algorithm.currentTextChanged.connect(self.schedule_trajectory_fit)
        tp.corners.toggled.connect(self.schedule_trajectory_fit)
        tp.stabilized.toggled.connect(self.schedule_trajectory_fit)
        for widget in (tp.translate_x,tp.translate_y,tp.center_x,tp.center_y,tp.transform_scale,tp.transform_rotation):
            widget.valueChanged.connect(self.schedule_trajectory_fit)
        tp.reset_transform.clicked.connect(self.reset_trajectory_transform)
        tp.curve_start.textChanged.connect(self.trajectory_scope_changed)
        tp.curve_end.textChanged.connect(self.trajectory_scope_changed)
        tp.pick_center.toggled.connect(lambda checked:self.start_trajectory_edit() if checked and ctrl.curve_preview is None else None)
        for signal in (self.pick_trail_check.toggled, self.pick_progress_check.toggled,
                       self.pick_all_check.toggled, self.pick_before_edit.valueChanged, self.pick_after_edit.valueChanged):
            signal.connect(lambda _value: self.tracking_input.set_hover(None))
        self.trail_before_check.toggled.connect(lambda: self.tracking_input.set_hover(None))
        self.trail_after_check.toggled.connect(lambda: self.tracking_input.set_hover(None))
        panel.mark_offset.toggled.connect(lambda checked: self.tracking_point_tool_changed(panel.mark_offset, checked))
        panel.offset_x.valueChanged.connect(lambda _value: ctrl.offset_changed())
        panel.offset_y.valueChanged.connect(lambda _value: ctrl.offset_changed())
        panel.edit_curve.clicked.connect(self.start_trajectory_edit)
        panel.add_anchor.clicked.connect(lambda: ctrl.curve_anchor())
        panel.remove_anchor.clicked.connect(lambda: ctrl.curve_anchor(remove=True))
        panel.apply_curve.clicked.connect(ctrl.apply_curve)
        panel.discard_curve.clicked.connect(ctrl.discard_curve)
        panel.curve_from_current.clicked.connect(lambda: self.trajectory_endpoint(self.trajectory_panel.curve_start))
        panel.curve_to_current.clicked.connect(lambda: self.trajectory_endpoint(self.trajectory_panel.curve_end))
        panel.anchors.currentIndexChanged.connect(self.tracking_anchor_selected)
        panel.keyframe.clicked.connect(ctrl.arm_keyframe)
        panel.auto_start.clicked.connect(ctrl.start_auto)
        panel.reverse.toggled.connect(ctrl.direction_changed)
        panel.cancel.clicked.connect(ctrl.cancel)
        panel.finish.clicked.connect(ctrl.finish)
        panel.show_trail.toggled.connect(self.trail_before_check.setChecked)
        self.trail_before_check.toggled.connect(panel.show_trail.setChecked)
        panel.edit_template.toggled.connect(lambda checked: self.tracking_box_mode_changed("template", checked))
        panel.edit_search.toggled.connect(lambda checked: self.tracking_box_mode_changed("search", checked))
        panel.guided.toggled.connect(self.tracking_guided_changed)
        panel.search_mode.currentTextChanged.connect(self.tracking_search_mode_changed)
        panel.rotation_search.toggled.connect(lambda _checked: ctrl.pause())
        panel.scale_search.toggled.connect(lambda _checked: ctrl.pause())
        panel.rotation_range.valueChanged.connect(lambda _value: ctrl.pause())
        panel.scale_range.valueChanged.connect(lambda _value: ctrl.pause())
        panel.subtabs.currentChanged.connect(self.tracking_subtab_changed)
        for edit in (panel.threshold, panel.margin):
            edit.valueChanged.connect(lambda _value: self.show_tracking_match(getattr(self, '_tracking_last_match', None)))
        self._tracking_overlay_refresh = QTimer(self)
        self._tracking_overlay_refresh.setSingleShot(True)
        self._tracking_overlay_refresh.setInterval(0)
        self._tracking_overlay_refresh.timeout.connect(lambda: self.show_frame(self.current_frame, update_panels=False) if self.canvas._image is not None else self.canvas.update())
        self.update_tracking_controls()

    def select_tracking_template(self):
        ctrl = self.tracking_controller
        if ctrl.curve_preview is not None:
            ctrl.status("Apply or discard the curve preview first.")
            return
        self.sync_tracking_selection()
        self.command_mode_tabs.setCurrentWidget(ctrl.panel)
        ctrl.panel.subtabs.setCurrentIndex(0)
        if not ctrl.armed:
            ctrl.arm_keyframe()

    def schedule_tracking_overlay_refresh(self):
        if hasattr(self, '_tracking_overlay_refresh') and not self._tracking_overlay_refresh.isActive():
            self._tracking_overlay_refresh.start()
        self.canvas.update()

    def sync_tracking_selection(self):
        if not hasattr(self, 'tracking_controller'):
            return
        ctrl = self.tracking_controller
        if ctrl.buffer is not None or self.active_track_id is None:
            return
        rows = self.session.frame_rows(self.current_frame)
        rows = rows[rows.track_id == self.active_track_id] if 'track_id' in rows else rows.iloc[:0]
        if rows.empty:
            return
        row = rows.iloc[0]
        ctrl.panel.track_id.setText(str(int(self.active_track_id)))
        ctrl.panel.manual_width.setValue(round(float(row['w'])))
        ctrl.panel.manual_height.setValue(round(float(row['h'])))
        ctrl.panel.class_name.setCurrentText(str(row['class']))

    def start_camera_anchor_tracking(self):
        if not self.camera_motion_enable_check.isChecked():
            self.statusBar().showMessage("Enable Camera compensation first.")
            return
        index=self.selected_camera_anchor_index
        if index is None:
            self.statusBar().showMessage("Select a Camera Anchor first.")
            return
        self.tracking_controller.start_camera(index)

    def preview_tracking_template(self):
        ctrl, panel = self.tracking_controller, self.tracking_controller.panel
        item = panel.template_list.currentItem()
        if not ctrl.engine or item is None:
            panel.template_preview.clear()
            panel.template_preview.setText('No template')
            return
        sample = ctrl.engine.templates[item.data(Qt.ItemDataRole.UserRole)]
        rgb = cv2.cvtColor(sample['original'], cv2.COLOR_BGR2RGB)
        pixmap = QPixmap.fromImage(QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0], QImage.Format.Format_RGB888).copy())
        panel.template_preview.setPixmap(pixmap)
        set_help(panel.template_preview, help_message('operations.tracking.template_preview', v0=sample['frame'], v1=rgb.shape[1], v2=rgb.shape[0]))

    def tracking_template_checked(self, item):
        ctrl = self.tracking_controller
        index, enabled = item.data(Qt.ItemDataRole.UserRole), item.checkState() == Qt.CheckState.Checked
        ctrl.pause()
        ctrl.engine.templates[index]['enabled'] = enabled
        self.update_tracking_controls()

    def enable_tracking_templates(self, selected_only=False):
        ctrl = self.tracking_controller
        if not ctrl.engine:
            return
        selected = {item.data(Qt.ItemDataRole.UserRole) for item in ctrl.panel.template_list.selectedItems()}
        ctrl.pause()
        for index, sample in enumerate(ctrl.engine.templates):
            sample['enabled'] = not selected_only or index in selected
        self.update_tracking_controls()

    def remove_tracking_templates(self):
        ctrl = self.tracking_controller
        if not ctrl.engine:
            return
        selected = {item.data(Qt.ItemDataRole.UserRole) for item in ctrl.panel.template_list.selectedItems()}
        if not selected:
            return
        ctrl.pause()
        active = ctrl.engine.templates[ctrl.engine.active_template]
        marked = ctrl.engine.marked_box(ctrl.session.width, ctrl.session.height)
        ctrl.engine.templates = [sample for index, sample in enumerate(ctrl.engine.templates) if index not in selected]
        if not ctrl.engine.templates:
            ctrl.engine = None
            ctrl.template_ready = False
            ctrl.template_box = None
        else:
            ctrl.engine.active_template = next((i for i, sample in enumerate(ctrl.engine.templates) if sample is active), min(ctrl.engine.active_template, len(ctrl.engine.templates)-1))
            ctrl.engine.correct_position(marked['x'], marked['y'], ctrl.engine.predictor.frame)
            ctrl.template_box = dict(ctrl.engine.box)
        ctrl.status('Selected templates removed; annotation points retained.')

    def show_tracking_match(self, match):
        self._tracking_last_match = match
        panel = self.tracking_controller.panel
        for label, name, value, limit in ((panel.score_value, 'Score', match.best_score if match else None, panel.threshold.value()), (panel.margin_value, 'Margin', match.margin if match else None, panel.margin.value())):
            label.setText(f'{name}: {value*100:.1f}%' if value is not None else f'{name}: -')
            label.setStyleSheet('color: #18843b;' if value is not None and value*100 >= limit else 'color: #d33838;' if value is not None else '')
            set_help(label, help_message('operations.tracking.label', v0=name, v1=limit))

    def tracking_yolo_launch_spec(self):
        for proc in self.findChildren(QProcess):
            if proc.property("detection_job") and (proc.property("launch_pending") or proc.state() != QProcess.ProcessState.NotRunning):
                self.tracking_controller.status("YOLO assist unavailable during full-video detection; fixed boxes retained.")
                return None
        model = resolve_config_path(self.detect_model_edit.text().strip(), DEFAULT_MODEL_PATH)
        if not model.is_file():
            self.tracking_controller.status("Choose an existing model in Detection before using YOLO assist; fixed boxes retained.")
            return None
        try:
            program, prefix = self.detection_worker_command()
        except Exception as exc:
            self.tracking_controller.status(f"YOLO assist unavailable: {exc}")
            return None
        args = [*prefix, "--roi-server", "--model", str(model), "--device", self.detect_device_combo.currentText()]
        if self.detect_half_check.isChecked():
            args.append("--half")
        return program, tuple(args), "1" if self.gpu_tf32_check.isChecked() else "0"

    def confirm_tracking_id(self) -> int | None:
        panel = self.tracking_controller.panel
        text = panel.track_id.text().strip()
        if not text.isdecimal():
            self.tracking_controller.status("Enter a non-negative integer Track ID.")
            return None
        track_id = int(text)
        if track_id > 9007199254740991:
            self.tracking_controller.status("Track ID exceeds the exact integer range supported by the annotation data.")
            return None
        signature = (id(self.session), int(self._annotation_revision), track_id)
        if self._tracking_approved_id != signature and track_id in self.session.track_index:
            answer = QMessageBox.question(self, "Existing Track ID",
                f"Track ID {track_id} already exists.\n\nContinue tracking this ID? "
                "Manual corrections replace its boxes on overlapping frames. Auto pauses before existing positions unless Overwrite is enabled. "
                "One Undo restores the previous boxes.\n\nChoose No to clear the ID field and enter another ID.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                panel.track_id.clear()
                return None
        self._tracking_approved_id = signature
        self.tracking_controller.status(f"Track ID {track_id} ready.")
        return track_id

    def tracking_settings(self):
        from tracking.tracking_models import TrackingSettings
        panel = self.tracking_controller.panel
        return TrackingSettings(search_mode=panel.search_mode.currentText(), threshold=panel.threshold.value()/100,
            margin=panel.margin.value()/100, evolution=panel.evolution.value()/100, tether=panel.tether.value()/100,
            stop=panel.stop_mode.currentText(), weights=tuple(edit.value()/100 for edit in panel.weights),
            rotation_range=panel.rotation_range.value() if panel.rotation_search.isChecked() else 0.,
            scale_range=panel.scale_range.value()/100 if panel.scale_search.isChecked() else 0.,
            mark_offset=(panel.offset_x.value(), panel.offset_y.value()),
            prefetch=panel.prefetch.isChecked(),match_workers=panel.match_workers.value())

    def update_tracking_controls(self) -> None:
        if not hasattr(self, "tracking_controller"):
            return
        ctrl = self.tracking_controller
        panel = ctrl.panel
        if ctrl.buffer is None and hasattr(self,'_tracking_delete_dialog') and self._tracking_delete_dialog.isVisible():
            self._tracking_delete_dialog.reject()
        panel.keyframe.setChecked(ctrl.armed)
        panel.auto_start.setChecked(ctrl.running or (ctrl.engine is None and ctrl.manual_active))
        panel.auto_start.setText('Pause' if ctrl.running or (ctrl.engine is None and ctrl.manual_active) else 'Resume Auto' if ctrl.engine and ctrl.auto_paused else 'Run Auto' if ctrl.engine else 'Start')
        corner = panel.subtabs.cornerWidget()
        margins = corner.layout().contentsMargins()
        for button in (panel.cancel, panel.finish, panel.auto_start):
            button.setFixedWidth(max(button.property("compactWidth"), button.fontMetrics().horizontalAdvance(button.text()) + 8))
        width = sum(button.width() for button in (panel.cancel, panel.finish, panel.auto_start)) + 2 * max(0, corner.layout().spacing()) + margins.left() + margins.right()
        if corner.minimumWidth() != width:
            corner.setMinimumWidth(width)
            corner.adjustSize()
            panel.subtabs.setCornerWidget(corner, Qt.Corner.TopRightCorner)
            corner.show()
        camera = ctrl.camera_anchor is not None
        panel.target_label.setText("Target:" if camera else "Track ID:")
        panel.confirm_id.setText("Correct" if camera else "Use ID")
        panel.confirm_id.setEnabled(camera or ctrl.buffer is None)
        panel.assist.setEnabled(not camera)
        if hasattr(self, 'camera_track_anchor_btn'):
            for widget in (self.camera_track_anchor_btn, self.camera_anchor_count_combo, self.camera_active_anchor_combo,
                           self.camera_motion_add_frame_btn, self.camera_motion_clear_frame_btn, self.camera_motion_clear_all_btn, self.camera_motion_auto_btn, self.camera_motion_table):
                widget.setEnabled(not camera)
        panel.cancel.setEnabled(ctrl.buffer is not None)
        panel.finish.setEnabled(ctrl.buffer is not None)
        panel.edit_template.setEnabled(bool(ctrl.template_box) and not ctrl.running)
        panel.edit_search.setEnabled(bool(ctrl.template_box) and not ctrl.running)
        panel.mark_offset.setEnabled(bool(ctrl.engine) and not ctrl.running)
        samples = ctrl.engine.templates if ctrl.engine else []
        signature = (ctrl.engine_token, tuple((sample['frame'], sample['original'].shape, sample.get('enabled', True)) for sample in samples))
        if signature != getattr(panel, '_template_signature', None):
            selected_frames = {item.text().split(' / ')[0] for item in panel.template_list.selectedItems()}
            panel.template_list.blockSignals(True)
            panel.template_list.clear()
            for index, sample in enumerate(samples):
                rgb = cv2.cvtColor(sample['original'], cv2.COLOR_BGR2RGB)
                icon = QIcon(QPixmap.fromImage(QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0], QImage.Format.Format_RGB888).copy()))
                item = QListWidgetItem(icon, f"F{sample['frame']} / {rgb.shape[1]} x {rgb.shape[0]}")
                item.setData(Qt.ItemDataRole.UserRole, index)
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(Qt.CheckState.Checked if sample.get('enabled', True) else Qt.CheckState.Unchecked)
                panel.template_list.addItem(item)
                item.setSelected(item.text().split(' / ')[0] in selected_frames)
            if samples and not panel.template_list.selectedItems():
                panel.template_list.setCurrentRow(ctrl.engine.active_template)
            elif panel.template_list.selectedItems():
                panel.template_list.setCurrentItem(panel.template_list.selectedItems()[0], QItemSelectionModel.SelectionFlag.NoUpdate)
            panel.template_list.blockSignals(False)
            panel._template_signature = signature
            self.preview_tracking_template()
        if ctrl.engine:
            offset = samples[ctrl.engine.active_template]['offset']
            for edit, value in ((panel.offset_x, offset[0]), (panel.offset_y, offset[1])):
                edit.blockSignals(True)
                edit.setValue(value)
                edit.blockSignals(False)
        preview = ctrl.curve_preview
        tp = self.trajectory_panel
        for widget in (panel.curve_mode, tp.fill_gaps):
            widget.setEnabled(preview is None)
        for widget in (panel.curve_start, panel.curve_end):
            widget.setEnabled(preview is None or tp.tool.currentText()!='Edit')
        for widget in (panel.curve_from_current, panel.curve_to_current):
            widget.setEnabled(preview is None or tp.tool.currentText()!='Edit' or not tp.pick_segment.isChecked())
        panel.edit_curve.setEnabled(preview is None or tp.tool.currentText() != 'Edit')
        set_help(panel.edit_curve, help_message('operations.tracking.edit_curve'))
        for widget in (panel.add_anchor, panel.remove_anchor, panel.discard_curve, panel.anchors, tp.kind, tp.lock, tp.mapping):
            widget.setEnabled(preview is not None)
        panel.apply_curve.setEnabled(preview is not None and not ctrl.curve_busy)
        panel.anchors.blockSignals(True)
        panel.anchors.clear()
        if preview:
            for frame in sorted(preview.anchors):
                panel.anchors.addItem(f"F{frame}", frame)
            panel.anchors.setCurrentIndex(panel.anchors.findData(preview.selected))
            for widget, value in ((tp.kind, preview.anchors[preview.selected]['kind']), (tp.lock, preview.anchors[preview.selected]['locked'])):
                widget.blockSignals(True)
                widget.setChecked(value) if widget is tp.lock else widget.setCurrentText(value)
                widget.blockSignals(False)
        panel.anchors.blockSignals(False)
        self.update_tracking_timeline()
        self.command_mode_tabs.updateGeometry()
        panel.subtabs.updateGeometry()

    def tracking_anchor_selected(self, index):
        ctrl = self.tracking_controller
        if ctrl.curve_preview is not None and index >= 0:
            ctrl.curve_preview.selected = int(ctrl.panel.anchors.itemData(index))
            self.update_tracking_controls()
            self.canvas.update()

    def confirm_tracking_overwrite(self, frame):
        ctrl = self.tracking_controller
        track_id = f"Camera Anchor {ctrl.camera_anchor+1}" if ctrl.camera_anchor is not None else ctrl.buffer.track_id
        return QMessageBox.question(self, "Overwrite existing positions",
            f"Track ID {track_id} already has a position at frame {frame}.\n\nAllow this Auto run to replace existing positions? Pausing ends this permission. Other IDs are unaffected; Undo restores previous positions.\n\nEnable Overwrite to allow this without asking on future runs.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def tracking_box_mode_changed(self, kind: str, checked: bool) -> None:
        ctrl = self.tracking_controller
        if checked:
            ctrl.pause()
            ctrl.armed = False
            ctrl.panel.mark_offset.setChecked(False)
            other = ctrl.panel.edit_search if kind == "template" else ctrl.panel.edit_template
            other.setChecked(False)
        self.tracking_input.cancel_drag()
        self.canvas.update()

    def reset_tracking_canvas_tools(self):
        panel = self.tracking_controller.panel
        for widget in (panel.mark_offset, panel.edit_template, panel.edit_search):
            widget.setChecked(False)

    def tracking_point_tool_changed(self, selected, checked):
        if checked:
            ctrl = self.tracking_controller
            ctrl.pause()
            ctrl.armed = False
            for widget in (ctrl.panel.mark_offset, ctrl.panel.edit_template, ctrl.panel.edit_search):
                if widget is not selected:
                    widget.setChecked(False)
            self.update_tracking_controls()

    def tracking_guided_changed(self, checked: bool) -> None:
        ctrl = self.tracking_controller
        ctrl.pause()
        if checked:
            ctrl.panel.edit_template.setChecked(False)
            ctrl.panel.edit_search.setChecked(False)
        if checked:
            ctrl.panel.search_mode.setCurrentText("Cursor")
        elif ctrl.panel.search_mode.currentText() == "Cursor":
            ctrl.panel.search_mode.setCurrentText("Predict")

    def tracking_search_mode_changed(self, text: str) -> None:
        ctrl = self.tracking_controller
        ctrl.pause()
        ctrl.panel.guided.blockSignals(True)
        ctrl.panel.guided.setChecked(text == "Cursor")
        ctrl.panel.guided.blockSignals(False)
        if text == "Cursor":
            ctrl.panel.edit_template.setChecked(False)
            ctrl.panel.edit_search.setChecked(False)

    def tracking_subtab_changed(self, index: int) -> None:
        ctrl = self.tracking_controller
        ctrl.pause()
        ctrl.armed = False
        ctrl.manual_active = False
        self.tracking_input.cancel_drag()
        self.update_tracking_controls()

    def tracking_trails(self) -> list[dict[str, Any]]:
        ctrl = self.tracking_controller
        if ctrl.buffer is None or not self.trail_before_check.isChecked():
            return []
        frame = self.current_frame
        buffer = ctrl.buffer
        simple = self.before_trail_simple_check.isChecked()
        limit = self.trail_frame_limit("before")
        first = buffer.first_frame if buffer.first_frame is not None else frame
        last = buffer.last_frame if buffer.last_frame is not None else frame
        start = first if simple or limit is None else max(first, frame - limit - 2)
        end = last if simple else frame
        points = []
        frames = sorted(buffer.original.keys() | buffer.rows.keys()) if simple or limit is None else range(start, end + 1)
        for f in frames:
            if not start <= f <= end or f in buffer.deleted:
                continue
            row = buffer.rows.get(f) or (buffer.original[f][0] if f in buffer.original else None)
            if row and math.isfinite(safe_float(row.get("x"))) and math.isfinite(safe_float(row.get("y"))):
                points.append((f, float(row["x"]), float(row["y"])))
        groups, smoothed, _frames = self.smoothed_trail_group_cache(points)
        style = self.before_style_edit.currentText() if isinstance(self.before_style_edit, QComboBox) else self.before_style_edit.text()
        if simple:
            color = self.color_tuple(self.before_start_color) if self.before_apply_color_all_check.isChecked() else self.id_rgb(buffer.track_id)
            return [dict(track_id=buffer.track_id, points=[(x, y) for _f, x, y in group],
                style=style, alpha=self.before_start_alpha_spin.value(), thickness=self.before_start_width_spin.value(), color=color)
                for group in groups if len(group) > 1]
        trails = []
        self.append_dynamic_trails_from_segment_table(trails, self.trail_segment_table_from_smoothed_groups(smoothed),
            entity_key=buffer.track_id, frame_id=frame, mode="before", frame_limit=limit,
            first_frame=first, last_frame=last, start_alpha=self.before_start_alpha_spin.value(),
            end_alpha=self.before_end_alpha_spin.value(), start_width=self.before_start_width_spin.value(),
            end_width=self.before_end_width_spin.value(), style=style,
            color_fn=lambda ratio: self.interpolated_trail_color(buffer.track_id, ratio, 1, "before"))
        return trails

    def finish_tracking(self) -> bool:
        return not hasattr(self, "tracking_controller") or self.tracking_controller.finish()

    def tracking_delete_ranges(self):
        dialog=getattr(self,'_tracking_delete_dialog',None)
        if dialog is None or not dialog.isVisible():return []
        try:
            ranges=parse_frame_ranges(self._tracking_delete_edit.text(),min_frame=1,max_frame=self.session.total_frames,
                default_start=self.current_frame,default_end=self.current_frame)
            self._tracking_delete_apply.setEnabled(bool(ranges))
            return ranges
        except ValueError:
            self._tracking_delete_apply.setEnabled(False)
            return []

    def show_tracking_delete_range(self):
        ctrl=self.tracking_controller
        if ctrl.curve_preview is not None:return
        self.sync_tracking_selection()
        if not ctrl.begin('Manual'):return
        ctrl.pause()
        if not hasattr(self,'_tracking_delete_dialog'):
            dialog=QDialog(self,Qt.WindowType.Tool)
            dialog.setWindowTitle('Delete track range')
            row=QHBoxLayout(dialog)
            row.addWidget(QLabel('Frames:'))
            self._tracking_delete_edit=QLineEdit()
            set_help(self._tracking_delete_edit, help_message('operations.tracking._tracking_delete_edit'))
            row.addWidget(self._tracking_delete_edit)
            self._tracking_delete_apply=QPushButton('Delete')
            row.addWidget(self._tracking_delete_apply)
            self._tracking_delete_apply.clicked.connect(self.apply_tracking_delete_range)
            self._tracking_delete_edit.textChanged.connect(self.update_tracking_timeline)
            dialog.finished.connect(self.update_tracking_timeline)
            self._tracking_delete_dialog=dialog
        self._tracking_delete_edit.setText(str(self.current_frame))
        self._tracking_delete_dialog.show();self._tracking_delete_dialog.raise_()
        self.update_tracking_timeline()

    def apply_tracking_delete_range(self):
        ranges=self.tracking_delete_ranges()
        if ranges and self.tracking_controller.delete_ranges(ranges):
            self._tracking_delete_dialog.accept()
        self.update_tracking_timeline()

    def update_tracking_timeline(self,*_args):
        if not hasattr(self,'slider') or not hasattr(self,'tracking_controller'):return
        ctrl=self.tracking_controller
        if not hasattr(self,'_trajectory_marker'):self._trajectory_marker=TrajectoryTimelineMarker(self.slider)
        marker=self._trajectory_marker;bands=[]
        if self.command_mode_tabs.currentWidget() is ctrl.panel and ctrl.buffer is not None:
            buffer=ctrl.buffer
            if hasattr(buffer, 'visible_intervals'):
                visible_ranges = buffer.visible_intervals.ranges
                pending_ranges = buffer.pending_intervals.ranges
            else:
                visible_ranges = contiguous_ranges(sorted((buffer.original.keys() | buffer.rows.keys())-buffer.deleted))
                pending_ranges = contiguous_ranges(sorted(buffer.rows))
            if ctrl.camera_anchor is None:
                self.selected_track_ids.add(buffer.track_id)
                if self.active_track_id is None:self.active_track_id=buffer.track_id
            self.slider.id_ranges=list(visible_ranges)
            delete=self.tracking_delete_ranges()
            overlap=[(max(a,c),min(b,d)) for a,b in visible_ranges for c,d in delete if max(a,c)<=min(b,d)]
            bands=[(list(pending_ranges),(40,210,80),10),(delete,(0,0,0),15),(overlap,(255,40,40),20)]
        elif self.command_mode_tabs.currentWidget() is self.edit_tab_widget and self.edit_tabs.currentWidget() is self.trajectory_panel:
            tp=self.trajectory_panel
            if ctrl.curve_preview is not None or self.active_track_id is not None:
                bounds = self.trajectory_range()
                bands=[([bounds],(70,140,255),10)] if bounds else []
        self.slider.set_extra_bands(bands)
        marker.raise_();marker.update();self.slider.update()
