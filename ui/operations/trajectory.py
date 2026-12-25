from __future__ import annotations
from app.i18n import tr
from ui.help_text import help_message, set_help
from PySide6.QtCore import QEvent, Qt, QTimer, Signal, QSignalBlocker
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import QApplication
from ui.widgets import QCheckBox
from PySide6.QtWidgets import QFrame
from PySide6.QtWidgets import QGridLayout
from PySide6.QtWidgets import QHBoxLayout
from ui.widgets import QLabel
from ui.widgets import QPushButton
from PySide6.QtWidgets import QScrollArea
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QStackedWidget
from PySide6.QtWidgets import QWidget
from core.reviewer_core import safe_int
from ui.widgets import OptionalFrameEdit, QComboBox, QLineEdit, SimpleFloatEdit, SimpleIntEdit


def _size_action_button(button, *labels):
    metrics = button.fontMetrics()
    width = max(metrics.horizontalAdvance(text) for text in (button.text(), *labels))
    button.setMinimumWidth(width + 18)
    button.setMaximumWidth(width + 28)


class TrajectoryWindowButton(QPushButton):
    radiusChanged = Signal(int)

    def __init__(self):
        super().__init__('<500>')
        self.radius=500
        self.setCheckable(True)
        self.click_timer=QTimer(self)
        self.click_timer.setSingleShot(True)
        self.click_timer.timeout.connect(self.click)
        self.editor=QLineEdit(self)
        self.editor.setValidator(QIntValidator(1,2147483647,self.editor))
        self.editor.hide()
        self.editor.installEventFilter(self)
        self.editor.editingFinished.connect(self.finish_radius)

    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:
            self.setDown(False)
            if not self.editor.isVisible() and self.rect().contains(event.position().toPoint()):
                self.click_timer.start(QApplication.doubleClickInterval())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:
            self.click_timer.stop()
            self.setDown(False)
            self.editor.setGeometry(self.rect())
            self.editor.setText(str(self.radius))
            self.editor.show();self.editor.setFocus();self.editor.selectAll()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def finish_radius(self):
        if not self.editor.isVisible():
            return
        text=self.editor.text()
        self.editor.hide()
        if text.isdecimal() and 0<int(text)<=2147483647 and int(text)!=self.radius:
            self.radius=int(text)
            self.setText(tr('<{v0}>', v0=(self.radius)))
            _size_action_button(self)
            self.radiusChanged.emit(self.radius)

    def eventFilter(self,watched,event):
        if watched is self.editor and event.type()==QEvent.Type.KeyPress:
            if event.key()==Qt.Key.Key_Escape:
                self.editor.hide()
                return True
            if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                self.finish_radius()
                return True
        return super().eventFilter(watched,event)


class OperationsTrajectoryMixin:
    def _build_trajectory_panel(self):
        panel = QWidget()
        grid = QGridLayout(panel)
        grid.setContentsMargins(4, 3, 4, 3)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(2)
        panel.pick_trail = self.pick_trail_check
        set_help(panel.pick_trail, help_message('operations.trajectory.pick_trail'))
        panel.tool = QComboBox()
        panel.tool.addItems(["Edit", "Draw", "Smooth", "Redistribute", "Transform"])
        panel.tool.setProperty('clipCurrentText', True)
        panel.curve_start, panel.curve_end = OptionalFrameEdit(), OptionalFrameEdit()
        for edit in (panel.curve_start, panel.curve_end):
            edit.setPreferredWidth(edit.fontMetrics().horizontalAdvance('8888') + 12)
            edit.setRange(1, 2147483647)
        panel.curve_start.clear()
        panel.curve_end.clear()
        panel.whole_curve = TrajectoryWindowButton()
        panel.whole_curve.setCheckable(True)
        set_help(panel.whole_curve, help_message('operations.trajectory.whole_curve'))
        panel.pick_segment = QPushButton(tr("Set"))
        panel.pick_segment.setCheckable(True)
        panel.pick_segment.setChecked(True)
        set_help(panel.pick_segment, help_message('operations.trajectory.pick_segment'))
        panel.apply_curve, panel.edit_curve = QPushButton(tr("Apply")), QPushButton(tr("Preview"))
        panel.apply_curve.setCheckable(True)
        panel.edit_curve.setCheckable(True)
        panel.curve_mode = QComboBox()
        panel.curve_mode.addItems(["Bezier", "Polyline"])
        panel.anchors = QComboBox()
        panel.anchors.setPlaceholderText(tr("Anchor"))
        panel.add_anchor, panel.remove_anchor = QPushButton(tr("Add")), QPushButton(tr("Remove"))
        set_help(panel.add_anchor, help_message('operations.trajectory.add_anchor'))
        panel.kind = QComboBox()
        panel.kind.addItems(["Corner", "Smooth"])
        panel.lock = QCheckBox(tr("Lock"))
        panel.soft_move = QCheckBox(tr('Soft'))
        panel.soft_radius = SimpleIntEdit()
        panel.soft_radius.setRange(1,1000000);panel.soft_radius.setValue(25)
        panel.soft_radius.setPreferredWidth(40);panel.soft_radius.setAutoMinimumWidth(False)
        set_help(panel.soft_move,help_message('operations.trajectory.soft_move'))
        panel.mapping = QComboBox()
        panel.mapping.addItems(["Keep timing", "Project ordered"])
        set_help(panel.mapping, help_message('operations.trajectory.mapping'))
        panel.fill_gaps = QCheckBox(tr("Fill gaps"))
        set_help(panel.fill_gaps, help_message('operations.trajectory.fill_gaps'))
        panel.curve_from_current, panel.curve_to_current = QPushButton(tr("A:")), QPushButton(tr("B:"))
        for button in (panel.curve_from_current,panel.curve_to_current):
            set_help(button, help_message('operations.trajectory.button'))
        panel.options = QStackedWidget()
        edit_options = QWidget()
        eg = QGridLayout(edit_options)
        eg.addWidget(panel.curve_mode,0,0,1,2)
        eg.addWidget(panel.anchors,0,2,1,2)
        eg.addWidget(panel.kind,0,4,1,2)
        eg.addWidget(panel.lock,0,6)
        eg.addWidget(panel.soft_move,0,7,1,2,alignment=Qt.AlignRight)
        eg.addWidget(panel.soft_radius,0,9)
        eg.addWidget(panel.mapping,1,0,1,2)
        eg.addWidget(panel.fill_gaps,1,2,1,2)
        eg.addWidget(panel.add_anchor,1,4,1,3)
        eg.addWidget(panel.remove_anchor,1,7,1,3)
        smooth_options=QWidget()
        sg=QGridLayout(smooth_options)
        panel.algorithm=QComboBox()
        panel.algorithm.addItems(["Median","Savitzky-Golay","Smoothing spline","Simplify controls"])
        panel.smooth_window, panel.smooth_order=SimpleIntEdit(),SimpleIntEdit()
        panel.smooth_window.setRange(3,501); panel.smooth_window.setValue(7)
        panel.smooth_order.setRange(1,5); panel.smooth_order.setValue(2)
        for field in (panel.smooth_window,panel.smooth_order):
            field.setPreferredWidth(36);field.setAutoMinimumWidth(False);field.setMinimumWidth(0)
        panel.strength,panel.tolerance,panel.max_deviation=SimpleFloatEdit(),SimpleFloatEdit(),SimpleFloatEdit()
        for field,value in ((panel.strength,1),(panel.tolerance,1),(panel.max_deviation,10)):
            field.setRange(0,10000);field.setValue(value);field.setPreferredWidth(36);field.setAutoMinimumWidth(False)
        panel.corners=QCheckBox(tr("Keep corners"));panel.corners.setChecked(True)
        set_help(panel.corners, help_message('operations.trajectory.corners'))
        set_help(panel.algorithm, help_message('operations.trajectory.algorithm'))
        set_help(panel.strength, help_message('operations.trajectory.strength'))
        set_help(panel.tolerance, help_message('operations.trajectory.tolerance'))
        set_help(panel.max_deviation, help_message('operations.trajectory.max_deviation'))
        panel.stabilized=QCheckBox(tr("Stabilized"))
        set_help(panel.stabilized, help_message('operations.trajectory.stabilized'))
        sg.addWidget(panel.algorithm,0,0,1,2)
        sg.addWidget(QLabel(tr('Window:')),0,2)
        sg.addWidget(panel.smooth_window,0,3)
        sg.addWidget(QLabel(tr('Order:')),0,4)
        sg.addWidget(panel.smooth_order,0,5)
        sg.addWidget(panel.corners,0,6,1,2)
        sg.addWidget(QLabel(tr('Strength:')),1,0)
        sg.addWidget(panel.strength,1,1)
        sg.addWidget(QLabel(tr('Tolerance:')),1,2)
        sg.addWidget(panel.tolerance,1,3)
        sg.addWidget(QLabel(tr('Max px:')),1,4)
        sg.addWidget(panel.max_deviation,1,5)
        sg.addWidget(panel.stabilized,1,6,1,2)
        transform_options=QWidget()
        xg=QGridLayout(transform_options)
        panel.translate_x,panel.translate_y,panel.center_x,panel.center_y,panel.transform_scale,panel.transform_rotation=[SimpleFloatEdit() for _ in range(6)]
        for field in (panel.translate_x,panel.translate_y,panel.center_x,panel.center_y,panel.transform_rotation):
            field.setRange(-1000000,1000000)
        panel.transform_scale.setRange(.01,100000);panel.transform_scale.setValue(100)
        for field in (panel.translate_x,panel.translate_y,panel.center_x,panel.center_y,panel.transform_scale,panel.transform_rotation):
            field.setPreferredWidth(36);field.setAutoMinimumWidth(False);field.setMinimumWidth(0)
        xg.addWidget(QLabel(tr('X offset:')),0,0,alignment=Qt.AlignRight)
        xg.addWidget(panel.translate_x,0,1)
        xg.addWidget(QLabel(tr('Y offset:')),0,2,alignment=Qt.AlignRight)
        xg.addWidget(panel.translate_y,0,3)
        xg.addWidget(QLabel(tr('Scale %:')),0,4,alignment=Qt.AlignRight)
        xg.addWidget(panel.transform_scale,0,5)
        xg.addWidget(QLabel(tr('Rotate °:')),0,6,alignment=Qt.AlignRight)
        xg.addWidget(panel.transform_rotation,0,7)
        xg.addWidget(QLabel(tr('Center X:')),1,0,alignment=Qt.AlignRight)
        xg.addWidget(panel.center_x,1,1)
        xg.addWidget(QLabel(tr('Center Y:')),1,2,alignment=Qt.AlignRight)
        xg.addWidget(panel.center_y,1,3)
        panel.pick_center=QPushButton(tr('Pick center'));panel.pick_center.setCheckable(True)
        panel.reset_transform=QPushButton(tr('Reset'))
        set_help(panel.pick_center, help_message('operations.trajectory.pick_center'))
        xg.addWidget(panel.pick_center,1,4,1,2);xg.addWidget(panel.reset_transform,1,6,1,2)
        draw_options = QWidget()
        dg = QGridLayout(draw_options)
        panel.draw_endpoints = QCheckBox(tr('Keep endpoints'));panel.draw_endpoints.setChecked(True)
        panel.draw_tolerance = SimpleFloatEdit();panel.draw_tolerance.setRange(0,100);panel.draw_tolerance.setValue(1)
        panel.draw_tolerance.setPreferredWidth(36);panel.draw_tolerance.setAutoMinimumWidth(False)
        dg.addWidget(panel.draw_endpoints,0,0,1,2)
        dg.addWidget(QLabel(tr('Controls px:')),0,2,1,2,alignment=Qt.AlignRight);dg.addWidget(panel.draw_tolerance,0,4)
        hint = QLabel(tr('Preview, then drag on the video. Apply commits the stroke.'))
        hint.setMinimumWidth(0);hint.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        set_help(hint, help_message('operations.trajectory.hint'))
        dg.addWidget(hint,1,0,1,7)
        redistribute_options = QWidget()
        rg = QGridLayout(redistribute_options)
        panel.redistribute_preset = QComboBox()
        panel.redistribute_preset.addItems(['Uniform speed','Constant acceleration','Ease in/out','Curvature-aware'])
        panel.influence,panel.acceleration,panel.turns,panel.transition = [SimpleFloatEdit() for _ in range(4)]
        for field,value in ((panel.influence,50),(panel.acceleration,0),(panel.turns,50),(panel.transition,50)):
            field.setRange(-100 if field is panel.acceleration else 0,100);field.setValue(value)
            field.setPreferredWidth(36);field.setAutoMinimumWidth(False);field.setMinimumWidth(0)
        panel.endpoints = QComboBox();panel.endpoints.addItems(['Keep','Stop'])
        panel.redistribute_parameter_label=QLabel(tr('Acceleration %:'))
        panel.redistribute_parameter=QStackedWidget()
        panel.redistribute_parameter.addWidget(panel.acceleration);panel.redistribute_parameter.addWidget(panel.turns)
        panel.redistribute_transition_label=QLabel(tr('Transition %:'))
        rg.addWidget(QLabel(tr('Preset:')),0,0,alignment=Qt.AlignRight);rg.addWidget(panel.redistribute_preset,0,1,1,2)
        rg.addWidget(QLabel(tr('Influence %:')),0,3,1,1,alignment=Qt.AlignRight);rg.addWidget(panel.influence,0,4,1,3)
        rg.addWidget(panel.redistribute_parameter_label,1,0,1,2,alignment=Qt.AlignRight);rg.addWidget(panel.redistribute_parameter,1,2)
        rg.addWidget(panel.redistribute_transition_label,1,3,1,1,alignment=Qt.AlignRight);rg.addWidget(panel.transition,1,4)
        panel.redistribute_endpoints_label=QLabel(tr('Ends:'))
        rg.addWidget(panel.redistribute_endpoints_label,1,5,alignment=Qt.AlignRight);rg.addWidget(panel.endpoints,1,6)
        set_help(panel.influence, help_message('operations.trajectory.influence'))
        set_help(panel.acceleration, help_message('operations.trajectory.acceleration'))
        set_help(panel.turns, help_message('operations.trajectory.turns'))
        set_help(panel.transition, help_message('operations.trajectory.transition'))
        set_help(panel.endpoints, help_message('operations.trajectory.endpoints'))
        for group in (eg,dg,sg,rg,xg):
            group.setContentsMargins(0,0,0,0);group.setSpacing(2)
            group.setRowStretch(0,1)
            group.setRowStretch(1,1)
            for col in range(10 if group is eg else 8): group.setColumnStretch(col,1)
        panel.options.addWidget(edit_options);panel.options.addWidget(draw_options);panel.options.addWidget(smooth_options);panel.options.addWidget(redistribute_options);panel.options.addWidget(transform_options)
        area=QScrollArea()
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidgetResizable(True)
        area.setWidget(panel.options)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setMinimumHeight(max(panel.curve_start.sizeHint().height(),panel.redistribute_preset.sizeHint().height())*2+4)
        grid.setRowStretch(1,2)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        for button, letters in ((panel.pick_segment, 4), (panel.curve_from_current, 2),
                                (panel.curve_to_current, 2)):
            metrics = button.fontMetrics()
            text_width = max(metrics.horizontalAdvance(button.text()), letters * metrics.averageCharWidth())
            button.setFixedWidth(text_width + 16)
        for button in (panel.whole_curve, panel.apply_curve, panel.edit_curve):
            button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        _size_action_button(panel.whole_curve)
        _size_action_button(panel.apply_curve, 'Apply')
        _size_action_button(panel.edit_curve, 'Preview', 'Discard')
        row.addWidget(panel.pick_segment, 0)
        row.addWidget(panel.curve_from_current, 0)
        row.addWidget(panel.curve_start, 1)
        row.addWidget(panel.curve_to_current, 0)
        row.addWidget(panel.curve_end, 1)
        row.addWidget(panel.whole_curve, 0)
        row.addWidget(panel.tool, 0)
        panel.pose_scope = QComboBox()
        for key,label in [('whole','Both'),('point','Point only'),('box','Box only')]:
            panel.pose_scope.add_translated_item(tr(label),key)
        panel.pose_scope.setToolTip(tr('Apply trajectory edits to the instance, one keypoint or the box.'))
        panel.pose_ref = QComboBox()
        panel.pose_ref.setProperty('translateChoices',False)
        panel.pose_ref.add_translated_item(tr('Box center'),None)
        panel.pose_ref.setToolTip(tr('Reference point'))
        panel.pose_scope.currentIndexChanged.connect(self.change_pose_trajectory)
        panel.pose_ref.currentIndexChanged.connect(self.change_pose_trajectory)
        for box in (panel.pose_ref, panel.pose_scope):
            box.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            box.setMinimumContentsLength(3)
            box.setMinimumWidth(65)
        panel.pose_ref.setFixedWidth(92)
        panel.pose_scope.setMinimumWidth(91)
        row.addWidget(panel.apply_curve, 0)
        row.addWidget(panel.edit_curve, 0)
        grid.addLayout(row, 0, 0, 1, 8)
        grid.addWidget(area, 1, 0, 1, 8)
        panel.tool.currentIndexChanged.connect(panel.options.setCurrentIndex)
        for combo in panel.findChildren(QComboBox):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(2);combo.setMinimumWidth(0)
        panel.tool.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        panel.tool.setMinimumWidth(26)
        panel.tool.setMaximumWidth(96)
        panel.tool.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        for column in range(8): grid.setColumnStretch(column,1)
        return panel

    def update_pose_trajectory(self):
        if not hasattr(self,'pose_panel'):
            return
        panel, pose = self.trajectory_panel,self.pose_panel
        tid = self.trajectory_target_id()
        preview = self.tracking_controller.curve_preview
        for box in (panel.pose_scope,panel.pose_ref,self.box_pose_mode):
            box.setEnabled(False)
        if preview is not None:
            return
        key = (self.session, self._annotation_revision, tid)
        if getattr(panel,'pose_key',None)!=key:
            from core.pose import decode
            panel.pose_key = key
            with QSignalBlocker(panel.pose_ref):
                while panel.pose_ref.count()>1:
                    panel.pose_ref.removeItem(1)
                if tid is not None and 'pose_json' in self.session.working_df:
                    rows = self.session.track_rows(tid,kept_only=True)
                    template = next((p for s in rows.get('pose_json',()) if (p:=decode(s))),None)
                    if template:
                        for name,label in pose.labels(template).items():
                            panel.pose_ref.addItem(label,name)
        available = panel.pose_ref.count()>1
        self.box_pose_mode.setEnabled(True)
        for i in range(self.box_pose_mode.count()):
            item = self.box_pose_mode.model().item(i)
            item.setEnabled(self.box_pose_mode.itemData(i)=='add' or not available or pose.curve_scope=='whole')
        if not available:
            pose.reference,pose.curve_scope = None,'whole'
            with QSignalBlocker(panel.pose_scope):
                panel.pose_scope.setCurrentIndex(0)
            return
        if panel.pose_ref.findData(pose.reference)<0:
            pose.reference,pose.curve_scope = None,'whole'
        with QSignalBlocker(panel.pose_ref), QSignalBlocker(panel.pose_scope):
            panel.pose_scope.setCurrentIndex(panel.pose_scope.findData(pose.curve_scope))
            panel.pose_ref.setCurrentIndex(panel.pose_ref.findData(pose.reference))
            panel.pose_ref.model().item(0).setEnabled(pose.curve_scope!='point')
        panel.pose_scope.setEnabled(True)
        panel.pose_ref.setEnabled(pose.curve_scope!='box')
        panel.pose_ref.setToolTip(panel.pose_ref.currentText())

    def change_pose_trajectory(self):
        panel = self.trajectory_panel
        scope,ref = panel.pose_scope.currentData(),panel.pose_ref.currentData()
        if scope=='box':
            ref = None
        elif scope=='point' and ref is None:
            ref = panel.pose_ref.itemData(1)
        pose = self.pose_panel
        pose.reference,pose.curve_scope = ref,scope
        if pose.isVisible():
            with QSignalBlocker(pose.move):
                pose.move.setChecked(bool(ref and scope=='whole'))
        if pose.node.count():
            with QSignalBlocker(pose.node):
                pose.node.setCurrentIndex(pose.node.findData(ref) if ref else -1)
            pose.describe()
        self.update_pose_trajectory()
        pose.sync_reference_fields(self.current_active_row())
        self.canvas.update()

    def trajectory_target_id(self):
        ids = self.parse_id_text(self.id_edit.text())
        return next(iter(ids)) if len(ids) == 1 else self.active_track_id if self.active_track_id in ids else None

    def start_trajectory_edit(self):
        ctrl = self.tracking_controller
        target = self.trajectory_target_id()
        if target is None:
            self.update_tracking_controls()
            return
        if ctrl.camera_anchor is None and ctrl.curve_preview is None and target is not None:
            if ctrl.buffer is not None and ctrl.buffer.track_id!=int(target):
                if not ctrl.finish():
                    return
                self.active_track_id=int(target)
                self.selected_track_ids={int(target)}
            if ctrl.buffer is None:
                ctrl.panel.track_id.setText(str(int(target)))
        self.active_track_id=int(target)
        self.sync_tracking_selection()
        if self.active_track_id is not None and ctrl.buffer is None:
            self._tracking_approved_id = (id(self.session), int(self._annotation_revision), int(self.active_track_id))
        if self.trajectory_panel.tool.currentText() == "Smooth":
            ctrl.smooth_curve()
        elif self.trajectory_panel.tool.currentText() == "Redistribute":
            ctrl.redistribute_curve()
        elif self.trajectory_panel.tool.currentText() == "Transform":
            ctrl.transform_curve()
        elif ctrl.curve_preview is None:
            ctrl.start_curve()
        else:
            ctrl.status(tr("Drag the preview, then Apply or Discard."))

    def toggle_trajectory_preview(self):
        if self.tracking_controller.curve_preview is not None:
            self.tracking_controller.discard_curve()
        else:
            self.start_trajectory_edit()
        self.update_tracking_controls()

    def trajectory_id_changed(self):
        ctrl = self.tracking_controller
        if ctrl.curve_preview is not None and self.trajectory_target_id() != ctrl.buffer.track_id:
            ctrl.discard_curve()
        self.update_trajectory_controls()

    def trajectory_endpoint(self, field):
        if not self.trajectory_panel.pick_segment.isChecked():
            if field.text().strip():
                self.seek_frame(field.value())
        else:
            self.all_frames_check.setChecked(False)
            field.setValue(self.current_frame)

    def trajectory_range(self):
        panel = self.trajectory_panel
        if panel.whole_curve.isChecked():
            return (max(1,self.current_frame-panel.whole_curve.radius),
                    min(self.session.total_frames,self.current_frame+panel.whole_curve.radius))
        if self.all_frames_check.isChecked():
            ctrl = self.tracking_controller
            target = self.trajectory_target_id()
            if target is None:
                return None
            ranges = (ctrl.buffer.visible_intervals.ranges if ctrl.buffer is not None and ctrl.buffer.track_id == target
                      else self.session.track_summary(target)['ranges'])
            return (ranges[0][0],ranges[-1][1]) if ranges else None
        if not panel.curve_start.text().strip() or not panel.curve_end.text().strip():
            return None
        return tuple(sorted((panel.curve_start.value(), panel.curve_end.value())))

    def trajectory_common_ranges(self):
        if self.trajectory_panel.whole_curve.isChecked() or safe_int(self.id_edit.text(), None) is None:
            return []
        return self.explicit_multi_frame_ranges()

    def trajectory_range_text_changed(self, _text):
        if self.edit_tabs.currentWidget() is self.trajectory_panel and self.tracking_controller.curve_preview is None:
            self.update_trajectory_controls()
        if getattr(self, '_local_box_selection', None):
            self.canvas.update()

    def update_trajectory_window(self):
        if not hasattr(self,'trajectory_panel') or not self.trajectory_panel.whole_curve.isChecked():
            return
        ctrl=self.tracking_controller
        preview=ctrl.curve_preview
        bounds=self.trajectory_range()
        if preview is None:
            self.update_tracking_timeline()
            return
        if preview.scope==bounds:
            return
        self._trajectory_smooth_timer.stop()
        ctrl.curve_worker.cancel();ctrl.curve_busy=False
        self.tracking_input.cancel_drag()
        self.tracking_input.draw_stroke=None
        preview.set_scope(*bounds)
        self.tracking_input.set_preview_hover(None)
        self.update_tracking_controls()
        self.canvas.update()

    def trajectory_tool_changed(self, _index):
        self._trajectory_smooth_timer.stop()
        self.tracking_controller.curve_worker.cancel();self.tracking_controller.curve_busy=False
        self.tracking_input.segment_start=None
        self.tracking_input.draw_stroke=None
        self.trajectory_panel.pick_center.setChecked(False)
        self.trajectory_panel.center_ready=False
        self.tracking_controller.transform_revision=None
        self.schedule_trajectory_fit()
        self.update_tracking_controls()

    def schedule_trajectory_fit(self, _value=None):
        if self.trajectory_panel.tool.currentText() in ('Smooth','Redistribute','Transform') and self.tracking_controller.curve_preview is not None:
            self._trajectory_smooth_timer.start()

    def redistribute_preset_changed(self, _value=None):
        tp=self.trajectory_panel
        preset=tp.redistribute_preset.currentText()
        tp.redistribute_parameter.setCurrentIndex(1 if preset=='Curvature-aware' else 0)
        tp.redistribute_parameter_label.setText(tr('Turns %:' if preset=='Curvature-aware' else 'Acceleration %:'))
        for widget in (tp.redistribute_parameter,tp.redistribute_parameter_label):
            widget.setEnabled(preset in ('Constant acceleration','Curvature-aware'))
        for widget in (tp.transition,tp.redistribute_transition_label,tp.endpoints,tp.redistribute_endpoints_label):
            widget.setEnabled(preset in ('Ease in/out','Curvature-aware'))
        self.schedule_trajectory_fit()

    def preview_trajectory_parameters(self):
        if self.tracking_controller.curve_preview is not None:
            self.start_trajectory_edit()

    def trajectory_scope_changed(self,_value=None):
        ctrl=self.tracking_controller
        if self.trajectory_panel.whole_curve.isChecked() and self.sender() is not self.trajectory_panel.whole_curve:
            self.update_tracking_controls()
            return
        if ctrl.curve_preview is not None:
            ctrl.discard_curve()
        self.update_tracking_controls()

    def reset_trajectory_transform(self):
        tp=self.trajectory_panel
        for field,value in ((tp.translate_x,0),(tp.translate_y,0),(tp.transform_scale,100),(tp.transform_rotation,0)):
            field.blockSignals(True);field.setValue(value);field.blockSignals(False)
        self.schedule_trajectory_fit()

    def trajectory_anchor_option(self, name, value):
        ctrl=self.tracking_controller
        preview=ctrl.curve_preview
        if preview is None:
            return
        if name in ('kind','locked') and preview.selected not in preview.edit_anchors:
            return
        ctrl.curve_worker.cancel();ctrl.curve_busy=False
        if name=='kind': preview.set_anchor_kind(value)
        elif name=='locked': preview.set_locked(value)
        else:
            preview.begin_edit();preview.mapping=value;preview.end_edit()
        self.update_tracking_controls()
        self.canvas.update()
