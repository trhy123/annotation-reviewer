"""The compact Scale panel shares evidence with the canvas editor."""
from contextlib import ExitStack
import math

import numpy as np
from PySide6.QtCore import QEvent, QObject, QRect, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QDoubleValidator, QIntValidator
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QRubberBand, QScrollArea,
                               QSizePolicy, QStyle, QVBoxLayout, QWidget)

from app.i18n import tr
from ui.help_text import set_help
from ui.scale_review_state import proportional_button_rows, scale_point_display, saved_scale_mode, saved_scale_click_sigma, scale_bar_role
from core.scale_calibration import calibration_lines, calibration_constraints, calibration_type
from ui.widgets import (CompactTextButton, QCheckBox, QComboBox, QDialog, QLabel, QLineEdit,
                        QMenu, QPushButton, ResolvedComboBox)


SCALE_AREAS = (('coverage', 'Video coverage'), ('canvas', 'Expanded canvas'),
               ('view', 'Current view'), ('manual', 'Custom area'))


class ScaleRoleComboBox(QComboBox):
    def displayText(self, value):
        return tr('Direction', context='Scale') if value == 'Direction' else super().displayText(value)


class ScalePanel(QScrollArea):
    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.content = QWidget()
        self.rows = []
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(3, 3, 3, 3)
        self.body.setSpacing(3)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(self.content)
        # Let the tab pane paint through both layers of the scroll area.
        for widget in (self, self.viewport(), self.content):
            widget.setAutoFillBackground(False)
        self._resize_timer = QTimer(self, singleShot=True, interval=0)
        self._resize_timer.timeout.connect(self.resize_buttons)
        self.viewport().installEventFilter(self)
        self.content.installEventFilter(self)

    def add_row(self, *items):
        row = QHBoxLayout()
        row.setSpacing(3)
        self.body.addLayout(row)
        for widget in items:
            stretch = int(isinstance(widget, (QComboBox, QLineEdit, QLabel)) and
                          widget.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Ignored)
            row.addWidget(widget, stretch)
            widget.installEventFilter(self)
        self.rows.append(items)
        self._resize_timer.start()

    def eventFilter(self, watched, event):
        kind = event.type()
        resizes = (kind in (QEvent.Type.LanguageChange, QEvent.Type.FontChange, QEvent.Type.StyleChange)
                   or watched is self.content and kind == QEvent.Type.LayoutRequest
                   or watched is self.viewport() and kind == QEvent.Type.Resize)
        if resizes and not self._resize_timer.isActive():
            self._resize_timer.start()
        return super().eventFilter(watched, event)

    def resize_buttons(self):
        rows = []
        changed = False
        chrome = self.body.contentsMargins().left() + self.body.contentsMargins().right()
        for index, items in enumerate(self.rows):
            for widget in items:
                labels = getattr(widget, 'scale_width_labels', ())
                if labels:
                    text_width = max(widget.fontMetrics().horizontalAdvance(tr(label)) for label in labels)
                    width = max(widget.scale_minimum_width, text_width + 34)
                    if widget.minimumWidth() != width:
                        widget.setMinimumWidth(width)
                        changed = True
            buttons = [w for w in items if isinstance(w, CompactTextButton)]
            if not buttons:
                continue
            widths = [self.button_width(w) for w in buttons]
            spacing = self.body.itemAt(index).layout().spacing()
            fixed = chrome + spacing * (len(items) - 1) + sum(
                w.minimumWidth() if w.sizePolicy().horizontalPolicy() == QSizePolicy.Policy.Ignored
                else w.minimumSizeHint().width() for w in items if w not in buttons)
            rows.append((buttons, widths, fixed))
        minimum = max((fixed + sum(widths) for _, widths, fixed in rows), default=0)
        width = max(self.viewport().width(), minimum)
        if self.content.minimumWidth() != minimum:
            self.content.setMinimumWidth(minimum)
            changed = True
        values = proportional_button_rows([widths for _, widths, _ in rows], [width - fixed for _, _, fixed in rows])
        for (buttons, _, _), widths in zip(rows, values or ()):
            for button, desired in zip(buttons, widths):
                if button.minimumWidth() != desired:
                    button.setFixedWidth(desired)
                    changed = True
        if changed:
            self.body.activate()

    @staticmethod
    def button_width(button):
        metrics = button.fontMetrics()
        alternate = button.property('alternateCaption')
        menu = button.style().pixelMetric(QStyle.PixelMetric.PM_MenuButtonIndicator) if button.menu() else 0
        return max(metrics.horizontalAdvance(button.text()),
                   metrics.horizontalAdvance(tr(alternate)) if alternate else 0) + 18 + menu


class ScaleAreaPicker(QObject):
    def __init__(self, reviewer):
        super().__init__(reviewer)
        self.reviewer = reviewer
        self.band = QRubberBand(QRubberBand.Shape.Rectangle, reviewer.canvas)
        self.start = None

    def set_active(self, enabled):
        canvas = self.reviewer.canvas
        self.start = None
        self.band.hide()
        if enabled:
            canvas.installEventFilter(self)
            canvas.setFocus()
        else:
            canvas.removeEventFilter(self)

    def eventFilter(self, canvas, event):
        w = self.reviewer
        kind = event.type()
        if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            w.scale_draw_btn.setChecked(False)
            return True
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self.start = event.position().toPoint()
            return True
        if self.start is not None and kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            rect = QRect(self.start, event.position().toPoint()).normalized()
            if kind == QEvent.Type.MouseMove:
                self.band.setGeometry(rect)
                self.band.show()
            else:
                w.scale_draw_btn.setChecked(False)
                if rect.width() > 2 and rect.height() > 2:
                    w.set_scale_area('manual', drawn=rect)
            return True
        return False


class ScalePanelMixin:
    def _build_scale_panel(self):
        panel = ScalePanel()
        self.scale_panel = panel

        def caption(text, first=False):
            label = QLabel(tr(text))
            label.setAlignment((Qt.AlignLeft if first else Qt.AlignRight) | Qt.AlignVCenter)
            return label

        def flexible(widget, minimum):
            widget.setMinimumWidth(minimum)
            widget.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            return widget

        def combo(choices=(), width=45, resolved=False, *, width_labels=(), box_type=QComboBox):
            box = flexible(ResolvedComboBox() if resolved else box_type(), width)
            box.setProperty('clipCurrentText', True)
            box.scale_minimum_width = width
            box.scale_width_labels = tuple(label for _, label in choices) + tuple(width_labels)
            for key, title in choices:
                box.addItem(title, key)
            return box

        def button(label, action, *, checkable=False):
            btn = CompactTextButton(tr(label))
            btn.setCheckable(checkable)
            (btn.toggled if checkable else btn.clicked).connect(action)
            return btn

        def edit(width, *, integer=False):
            field = flexible(QLineEdit(), width)
            validator = (QIntValidator(-1000000000, 1000000000, field) if integer else
                         QDoubleValidator(0., 1000000000., 9, field))
            field.setValidator(validator)
            field.setAlignment(Qt.AlignCenter)
            return field

        self.point_scale_edit = edit(70)
        self.point_scale_edit.validator().setDecimals(16)
        self.point_scale_edit.setReadOnly(True)
        self.point_scale_edit.textEdited.connect(self.scale_text_edited)
        self.scale_model_combo = combo((('auto', 'Auto'), ('uniform', 'Uniform'), ('ruler_1d', 'Ruler 1D'),
                                       ('restricted', 'Ruler-based 2D'), ('affine', 'Affine'),
                                       ('homography', 'Homography'), ('local_field', 'Local field')), 110, True,
                                      width_labels=('Auto (Homography)', 'Auto (Ruler 2D)', 'Auto (Pending)', 'Auto (Choose model)'))
        self.scale_model_combo.currentIndexChanged.connect(self.scale_model_changed)
        self.apply_point_scale_btn = CompactTextButton(tr('Edit'))
        self.apply_point_scale_btn.setProperty('alternateCaption', 'Apply')
        self.apply_point_scale_btn.setCheckable(True)
        self.apply_point_scale_btn.clicked.connect(self.apply_point_scale)
        self.scale_cancel_btn = button('Cancel', self.cancel_scale_edit)
        panel.add_row(caption('px/cm:', True), self.point_scale_edit, caption('Model:'), self.scale_model_combo,
                      self.apply_point_scale_btn, self.scale_cancel_btn)

        self.scale_area_combo = combo(SCALE_AREAS, 90)
        set_help(self.scale_area_combo, tr('Expanded canvas includes registered annotations and markers where the mapping remains valid. Custom area keeps fixed bounds.'))
        self.scale_area_combo.setPlaceholderText('—')
        self.scale_area_combo.activated.connect(lambda _: self.set_scale_area(self.scale_area_combo.currentData()))
        self.scale_draw_btn = button('Draw', self.change_scale_draw, checkable=True)
        self.scale_cross_combo = combo(((True, 'Equal P1'), (False, 'Measured')), 65)
        self.scale_cross_combo.setPlaceholderText('—')
        self.scale_cross_combo.activated.connect(lambda _: self.set_scale_option(
            'cross_axis_equal_first_tick', self.scale_cross_combo.currentData()))
        self.scale_sigma_edit = edit(32)
        self.scale_sigma_edit.setPlaceholderText('—')
        self.scale_sigma_edit.editingFinished.connect(self.change_scale_sigma)
        scale_settings = CompactTextButton('⚙')
        set_help(scale_settings, tr('Scale settings'))
        self.scale_settings_menu = QMenu(scale_settings)
        scale_settings.setMenu(self.scale_settings_menu)
        self.scale_settings_menu.addAction(tr('Advanced settings'), lambda: self.show_scale_details(edit=True))
        self.pin_scale_bar_btn = self.scale_settings_menu.addAction(tr('Rebind to Camera reference'), self.pin_scale_bar)
        self.scale_all_point_labels = self.scale_settings_menu.addAction(tr('Show all tick labels'))
        self.scale_all_point_labels.setCheckable(True)
        self.scale_all_point_labels.toggled.connect(lambda _: self.refresh_scale_bar_overlay())
        self.snap_tick_action = self.scale_settings_menu.addAction(tr('Align selected tick'), lambda: self.snap_ruler(True))
        self.snap_bar_action = self.scale_settings_menu.addAction(tr('Align entire bar'), lambda: self.snap_ruler(False))
        self.scale_settings_menu.aboutToShow.connect(self.update_snap_actions)
        self.scale_settings_menu.addAction(tr('Undo'), lambda: self.undo_scale_draft())
        self.scale_settings_menu.addAction(tr('Redo'), lambda: self.undo_scale_draft(redo=True))
        self.scale_settings_menu.addAction(tr('Select bars'), self.select_scale_rulers)
        set_help(self.scale_sigma_edit, tr('Click uncertainty (one standard deviation, in Scale reference pixels). Larger values tolerate less precise observations, not greater guaranteed accuracy.'))

        self.scale_bar_combo = combo(width=48, width_labels=('L888 ×', 'Multiple…', '20 bars'))
        self.scale_bar_combo.activated.connect(self.select_scale_bar_from_panel)
        self.add_scale_bar_btn = button('Add bar', self.add_scale_bar)
        self.scale_role_combo = combo((('metric_ruler', 'Metric'), ('direction_only', 'Direction')),
                                      width=68, box_type=ScaleRoleComboBox)
        self.scale_role_combo.activated.connect(lambda index: self.change_scale_role(self.scale_role_combo.itemData(index)))
        self.scale_enable_btn = button('Enable', lambda: self.set_scale_selection_enabled(True))
        self.scale_disable_btn = button('Disable', lambda: self.set_scale_selection_enabled(False))
        self.delete_scale_bar_btn = button('Delete', self.scale_delete_selection)
        set_help(self.delete_scale_bar_btn, tr('Delete the selected point or selected bars. Deleting a point on a two-point bar deletes that bar.'))
        panel.add_row(caption('Bar:', True), self.scale_bar_combo, self.add_scale_bar_btn,
                      self.scale_role_combo, self.scale_enable_btn,
                      self.scale_disable_btn, self.delete_scale_bar_btn)

        self.scale_point_combo = combo(width=45, width_labels=('P888',))
        self.scale_point_combo.activated.connect(self.select_scale_point_from_panel)
        self.scale_source_edits = [edit(39, integer=True) for _ in range(3)]
        for field in self.scale_source_edits:
            field.editingFinished.connect(self.change_scale_source_observation)
        self.scale_locate_btn = button('Locate', self.locate_scale_point)
        self.scale_add_point_btn = button('Add point', self.add_scale_point_from_panel)
        x, y, frame = self.scale_source_edits
        self.scale_frame_caption = caption('Frame:')
        panel.add_row(caption('Point:', True), self.scale_point_combo, caption('X:'), x, caption('Y:'), y,
                      self.scale_frame_caption, frame, self.scale_locate_btn, self.scale_add_point_btn)

        self.scale_constraint_combo = combo(width=95, width_labels=('L88:P88–P89', 'L88 ∠ L89'))
        self.scale_constraint_combo.activated.connect(self.select_scale_constraint)
        self.scale_constraint_edit = edit(45)
        self.scale_constraint_edit.editingFinished.connect(self.apply_scale_constraint_value)
        self.scale_constraint_unit = QLabel('cm/°')
        self.scale_intervals_btn = button('Set intervals', self.set_scale_intervals)
        self.scale_add_angle_btn = button('Add angle', self.add_scale_angle_from_panel)
        self.scale_clear_constraint_btn = button('Clear', lambda: self.apply_scale_constraint_value(clear=True))
        panel.add_row(caption('Constraint:', True), self.scale_constraint_combo, self.scale_constraint_edit,
                      self.scale_constraint_unit, self.scale_intervals_btn, self.scale_add_angle_btn,
                      self.scale_clear_constraint_btn)
        panel.add_row(caption('Area:', True), self.scale_area_combo, self.scale_draw_btn, caption('Cross:'),
                      self.scale_cross_combo, caption('Click σ (px):'), self.scale_sigma_edit, scale_settings)

        self.scale_need_label = flexible(QLabel(), 0)
        self.scale_need_label.setTextFormat(Qt.TextFormat.RichText)
        self.scale_need_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.scale_need_label.linkActivated.connect(self.follow_scale_link)
        self.scale_rank_label = flexible(QLabel(), 0)
        self.scale_rank_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.scale_rank_label.linkActivated.connect(self.follow_scale_link)
        summary = QWidget()
        status = QVBoxLayout(summary)
        status.setContentsMargins(0, 0, 0, 0)
        status.setSpacing(0)
        status.addWidget(self.scale_need_label)
        status.addWidget(self.scale_rank_label)
        panel.add_row(summary)
        self.scale_review_header = QWidget()
        header = QHBoxLayout(self.scale_review_header)
        header.setContentsMargins(2, 0, 2, 0)
        header.setSpacing(4)
        self.review_scale_btn = button('Review Scale', lambda: self.open_geometry_review())
        self.scale_guide_btn = button('Guide', self.show_scale_guidance)
        self.scale_guide_btn.setEnabled(False)
        header.addWidget(self.scale_guide_btn)
        header.addWidget(self.review_scale_btn)
        return panel

    def show_scale_guidance(self):
        from ui.scale_guidance import correction_rows, needs_independent_bar, suggested_bars

        result = self.scale_draft.validated()
        bars, constraints, excluded = self.scale_panel_evidence()
        bars = [bar for bar in bars if bar['id'] not in excluded]
        menu = QMenu(self.scale_guide_btn)
        menu.setProperty('reviewerChoices', True)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        corrections = correction_rows(result.diagnostics) if result else []
        if corrections:
            menu.addSection(tr('Check the source measurements. Predictions are not known lengths.'))
            for text, key, target in corrections:
                menu.addAction(text, lambda checked=False, k=key, t=target: self.focus_scale_evidence(k, t))
        for line in bars:
            if scale_bar_role(line, constraints) == 'direction_only':
                continue
            lengths = self.scale_length_map(line)
            for segment in range(len(line['points']) - 1):
                if segment not in lengths:
                    text = tr('{bar}:P{a}–P{b} · enter the measured length',
                              bar=line['id'], a=segment+1, b=segment+2)
                    menu.addAction(text, lambda checked=False, k=line['id'], i=segment: self.focus_scale_evidence(k, i))
        from ui.geometry_diagnostics import validation_only
        current = result.calibration if result else self.current_display_scale_calibration()
        if validation_only(current):
            menu.addAction(tr('2D complete')).setEnabled(False)
            menu.popup(self.scale_guide_btn.mapToGlobal(self.scale_guide_btn.rect().bottomLeft()))
            return
        if result and needs_independent_bar(result.calibration, result.diagnostics):
            menu.addSection(tr('Keep the existing bars. Add independent measurements.'))
        else:
            menu.addSection(tr('Use real landmarks of known length on the same plane.'))
        for name, pair in suggested_bars(bars, self.session.annotation_view_size()):
            text = tr('Show a suggested {direction} bar', direction=tr(name))
            menu.addAction(text, lambda checked=False, points=pair: self.show_suggested_bar(points))
        if getattr(self, '_suggested_bar', None):
            menu.addAction(tr('Hide suggestion'), lambda: self.show_suggested_bar(None))
        menu.popup(self.scale_guide_btn.mapToGlobal(self.scale_guide_btn.rect().bottomLeft()))

    def offer_suggested_bar(self, calibration, diagnostics=None):
        from ui.scale_guidance import needs_independent_bar, suggested_bars

        if (not self.scale_edit_active or not self.scale_calibration_page_visible()
                or self.scale_segment_editor is not None or self.scale_angle_editor is not None
                or getattr(self, '_suggested_generation', None) == self.scale_draft.generation
                or not needs_independent_bar(calibration, diagnostics)):
            return
        bars, constraints = self.scale_review_observations()
        if not bars or any(scale_bar_role(b, constraints) != 'direction_only'
                           and len(self.scale_length_map(b)) < len(b['points']) - 1 for b in bars):
            return
        choices = suggested_bars(bars, self.session.annotation_view_size())
        if choices:
            self.show_suggested_bar(choices[0][1])

    def show_suggested_bar(self, points):
        self._suggested_generation = self.scale_draft.generation
        self._suggested_bar = points
        self._suggestion_drag = None
        self.refresh_scale_bar_overlay()
        if points:
            self.statusBar().showMessage(tr('Click or drag the green line to add a bar, then enter its measured length. Click elsewhere to dismiss.'), 8000)

    def suggestion_position(self, pos):
        try:
            source = self.canvas.widget_to_source_float(pos, allow_outside=True)
        except ValueError:  # Outside the valid inverse of a rectified Local field.
            return None
        return self.scale_space_point_from_source(*source)

    def handle_bar_suggestion(self, obj, event):
        c = self.canvas
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress:
            if obj is self.scale_guide_btn:
                return False
            self._suggestion_drag = None
            if (obj is c and event.button() == Qt.MouseButton.LeftButton and c.scale_bar_edit_enabled
                    and not event.modifiers() and not self.scale_draw_btn.isChecked()
                    and c.suggested_bar and all(p is not None for p in c.suggested_bar)):
                pos = event.position()
                ends = [c.video_to_widget_float(*p) for p in c.suggested_bar]
                a, b = [(p.x(), p.y()) for p in ends]
                _, _, _, distance = self.scale_point_segment_projection((pos.x(), pos.y()), a, b)
                if distance <= 10 and c.hit_scale_point_marker(pos.toPoint()) is None:
                    start = self.suggestion_position(pos)
                    if start is not None and self.scale_hit_test(*start) is None:
                        end = next((i for i, p in enumerate((a, b)) if math.dist(p, (pos.x(), pos.y())) <= 12), None)
                        self._suggestion_drag = (np.asarray(self._suggested_bar, float), start, end, self.current_frame)
                        return True
            self.show_suggested_bar(None)
            return False
        if obj is not c or kind not in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            return False
        points, origin, end, frame = self._suggestion_drag
        if frame != self.current_frame or not self.scale_edit_active:
            self.show_suggested_bar(None)
            return True
        current = self.suggestion_position(event.position())
        if current is None:
            self.show_suggested_bar(None)
            return True
        moved = points.copy()
        delta = np.subtract(current, origin)
        if end is None:
            moved += delta
        else:
            moved[end] += delta
        if math.dist(*moved) > 1:
            self._suggested_bar = moved.tolist()
        if kind == QEvent.Type.MouseButtonRelease:
            self._suggestion_drag = None
            self.add_scale_bar(suggested=self._suggested_bar)
        else:
            self.refresh_scale_bar_overlay(interactive=True)
        return True

    def follow_scale_link(self, link):
        from ui.geometry_diagnostics import evidence_target
        if not self.scale_edit_active:
            self.begin_scale_edit()
        if link == 'guide':
            self.show_scale_guidance()
            return
        target = evidence_target(link)
        self.focus_scale_evidence(*target[:2], point=len(target) == 2)

    def focus_scale_evidence(self, key, target, *, point=False):
        ids = [bar['id'] for bar in self.scale_pending_bars]
        if not self.scale_edit_active or key not in ids:
            return
        i = ids.index(key)
        self._suggested_bar = None
        if isinstance(target, str):
            if target in ids:
                self.scale_selected_point = None
                self.scale_selected_lines = [i, ids.index(target)]
                self.finish_scale_bar_selection()
            return
        line = self.scale_pending_bars[i]
        if not 0 <= target < len(line['points']) - (0 if point else 1):
            return
        self.scale_selected_lines = [i]
        self.scale_selected_point = (i, target)
        self.refresh_scale_bar_overlay()
        self.locate_scale_point()
        xy = line['points'][target] if point else np.mean(line['points'][target:target+2], axis=0)
        display = self.scale_space_point_to_display(*xy, space=self.scale_pending_space)
        if display is not None:
            self.center_view_on_marker(*display)
            if not point:
                self.select_scale_constraint_identity(('length', key, target))
                self.select_scale_constraint()
                self.open_scale_segment_editor(i, target, *display)

    def scale_selected_bar_indexes(self):
        selected = set(self.scale_selected_lines)
        if self.scale_selected_point is not None:
            selected.add(self.scale_selected_point[0])
        return sorted(i for i in selected if 0 <= i < len(self.scale_pending_bars))

    def sync_scale_panel(self):
        if not hasattr(self, 'scale_area_combo'):
            return
        active = self.scale_edit_active
        options = self.scale_draft_options if active else self.saved_scale_panel_options()
        bars, constraints, excluded = self.scale_panel_evidence()
        if active:
            selection = self.scale_selected_bar_indexes()
            point = self.scale_selected_point
        else:
            self._reset_scale_inspection_if_needed()
            name = getattr(self, '_scale_inspect_bar', None)
            selection = [i for i, bar in enumerate(bars) if bar['id'] == name]
            index = getattr(self, '_scale_inspect_point', None)
            point = (selection[0], index) if selection and index is not None and 0 <= index < len(bars[selection[0]]['points']) else None
        single = bars[selection[0]] if len(selection) == 1 else None
        if single is None:
            point = None
        chosen = self.scale_constraint_combo.currentData()
        key = (id(self.session), getattr(self, '_document_load_generation', 0), active,
               id(self.scale_pending_bars) if active else id(getattr(self.session, 'scale_calibration', None)),
               self.scale_draft.generation, tuple(selection), point, chosen, self.session.max_frame, tuple(options.items()))
        if key == getattr(self, '_scale_panel_key', None):
            return
        self._scale_panel_key = key
        controls = (self.scale_model_combo, self.scale_area_combo, self.scale_cross_combo, self.scale_bar_combo, self.scale_point_combo,
                    self.scale_constraint_combo, self.scale_role_combo)
        with ExitStack() as stack:
            for control in controls:
                stack.enter_context(QSignalBlocker(control))
            if not active:
                self.scale_model_combo.setCurrentIndex(self.scale_model_combo.findData(saved_scale_mode(self.current_committed_scale_calibration())))
            committed = self.current_committed_scale_calibration() if not active else None
            saved = committed if isinstance(committed, dict) else {}
            has_area = active or (bool(saved.get('measurement_roi_px') or saved.get('field_domain_px'))
                                  and (saved.get('scale_editor') or {}).get('area') in dict(SCALE_AREAS))
            has_cross = active or saved.get('cross_scale_assumption') in ('equal_at_first_tick', 'measured')
            self.scale_area_combo.setCurrentIndex(self.scale_area_combo.findData(options.get('area_policy', 'canvas')) if has_area else -1)
            self.scale_cross_combo.setCurrentIndex(self.scale_cross_combo.findData(options.get('cross_axis_equal_first_tick', True)) if has_cross else -1)
            if not active or not self.scale_sigma_edit.hasFocus():
                sigma = options['click_sigma_px'] if active else saved_scale_click_sigma(committed)
                self.scale_sigma_edit.setText(f'{float(sigma):g}' if sigma is not None else '')
                self.scale_sigma_edit.setModified(False)
            self.scale_bar_combo.clear()
            self.scale_bar_combo.addItem(tr('Multiple…') if active and bars else '—', None)
            for i, bar in enumerate(bars):
                caption = bar['id'] + (' ×' if bar['id'] in excluded else '')
                self.scale_bar_combo.addItem(caption, bar['id'])
            self.scale_bar_combo.setCurrentIndex(self.scale_bar_combo.findData(single['id']) if single else 0)
            if len(selection) > 1:
                self.scale_bar_combo.setItemText(0, tr('{count} bars', count=len(selection)))
                self.scale_bar_combo.setItemData(0, ', '.join(bars[i]['id'] for i in selection), Qt.ItemDataRole.ToolTipRole)
            roles = {scale_bar_role(bars[i], constraints) for i in selection}
            self.scale_role_combo.setCurrentIndex(
                self.scale_role_combo.findData(next(iter(roles))) if len(roles) == 1 else -1)
            self.scale_point_combo.clear()
            self.scale_point_combo.addItem('—', None)
            if single:
                for i in range(len(single['points'])):
                    self.scale_point_combo.addItem(f'P{i + 1}', i)
            self.scale_point_combo.setCurrentIndex(point[1] + 1 if point else 0)
            self.scale_constraint_combo.clear()
            self.scale_constraint_combo.addItem('—', None)
            if single and scale_bar_role(single, constraints) != 'direction_only':
                for i in range(len(single['points']) - 1):
                    self.scale_constraint_combo.addItem(f"{single['id']}:P{i+1}–P{i+2}", ('length', single['id'], i))
            for con in constraints:
                a, b = con['line_a'], con['line_b']
                self.scale_constraint_combo.addItem(f'{a} ∠ {b}', ('angle', a, b))
            self.select_scale_constraint_identity(chosen)
        for btn in (self.scale_area_combo, self.scale_cross_combo, self.scale_sigma_edit, self.scale_cancel_btn,
                    self.scale_draw_btn):
            btn.setEnabled(active)
        self.scale_bar_combo.setEnabled(bool(bars))
        self.scale_point_combo.setEnabled(single is not None)
        self.scale_add_point_btn.setEnabled(active and single is not None)
        self.scale_intervals_btn.setEnabled(active and single is not None and 'direction_only' not in roles)
        self.scale_add_angle_btn.setEnabled(active and len(bars) >= 2)
        self.scale_role_combo.setEnabled(active and bool(roles))
        self.scale_enable_btn.setEnabled(active and any(bars[i]['id'] in excluded for i in selection))
        self.scale_disable_btn.setEnabled(active and any(bars[i]['id'] not in excluded for i in selection))
        self.scale_constraint_combo.setEnabled(self.scale_constraint_combo.count() > 1)
        # Headless menu actions need the same availability as a freshly opened menu.
        self.update_snap_actions()
        self.set_scale_source_fields([bars[i] for i in selection] or bars, point)
        self.select_scale_constraint()

    def scale_panel_evidence(self):
        if self.scale_edit_active:
            return self.scale_pending_bars, self.scale_pending_constraints, self._excluded_scale_ids
        raw = getattr(self.session, 'scale_calibration', None)
        key = (id(self.session), getattr(self, '_document_load_generation', 0), str(getattr(self.session, 'scale_px_per_cm', '')))
        cached = getattr(self, '_scale_panel_saved_evidence', None)
        if cached is not None and cached[0] is raw and cached[1] == key:
            return cached[2]
        cal = self.current_committed_scale_calibration()
        bars, constraints = calibration_lines(cal), calibration_constraints(cal)
        extra = cal.get('excluded_lines', []) if isinstance(cal, dict) else []
        if extra:
            bars.extend(extra)
            constraints = cal.get('original_constraints', constraints)
        value = (bars, constraints, {bar['id'] for bar in extra})
        self._scale_panel_saved_evidence = (raw, key, value)
        return value

    def _reset_scale_inspection_if_needed(self):
        key = (id(self.session), getattr(self, '_document_load_generation', 0),
               id(getattr(self.session, 'scale_calibration', None)))
        if key != getattr(self, '_scale_inspection_key', None):
            self._scale_inspection_key = key
            self._scale_inspect_bar = self._scale_inspect_point = None

    def select_scale_bar_from_panel(self, _index):
        name = self.scale_bar_combo.currentData()
        if not self.scale_edit_active:
            self._scale_inspect_bar, self._scale_inspect_point = name, None
            self._scale_panel_key = None
            self.sync_scale_panel()
            return
        if name is None:
            self.select_scale_rulers()
            return
        self.scale_selected_point = None
        self.scale_selected_lines = [next(i for i, bar in enumerate(self.scale_pending_bars) if bar['id'] == name)]
        self.finish_scale_bar_selection()

    def select_scale_rulers(self):
        if not self.scale_edit_active or not self.scale_pending_bars:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Select bars'))
        layout = QVBoxLayout(dialog)
        selected = self.scale_selected_bar_indexes()
        checks = []
        for i, bar in enumerate(self.scale_pending_bars):
            check = QCheckBox(bar['id'])
            check.setChecked(i in selected)
            layout.addWidget(check)
            checks.append(check)
        apply = QPushButton(tr('Apply selection'))
        apply.clicked.connect(dialog.accept)
        layout.addWidget(apply)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.scale_selected_point = None
            self.scale_selected_lines = [i for i, check in enumerate(checks) if check.isChecked()]
            self.finish_scale_bar_selection()

    def select_scale_point_from_panel(self, _index):
        if not self.scale_edit_active:
            self._scale_inspect_point = self.scale_point_combo.currentData()
            self._scale_panel_key = None
            self.sync_scale_panel()
            return
        selected = self.scale_selected_bar_indexes()
        point = self.scale_point_combo.currentData()
        if len(selected) == 1:
            self.scale_selected_point = (selected[0], point) if point is not None else None
            self.scale_selected_lines = selected if point is None else []
            self.refresh_scale_bar_overlay()

    def change_scale_role(self, role):
        for index in self.scale_selected_bar_indexes():
            self.scale_pending_bars[index]['role'] = role
        self.scale_evidence_changed()
        self.refresh_scale_bar_overlay()

    def set_scale_source_fields(self, bars, point):
        frames = set()
        values, kind = scale_point_display(bars[0], point[1]) if point else ((None,) * 3, 'none')
        if bars and point is None:
            observations = [scale_point_display(bar, i) for bar in bars for i in range(len(bar['points']))]
            frames = {coords[2] for coords, _ in observations}
            kinds = {source for _, source in observations}
            kind = next(iter(kinds)) if len(kinds) == 1 else 'mixed'
            values = (None, None, next(iter(frames)) if len(frames) == 1 else None)
        numeric = not bars and (self.scale_edit_active or
                                calibration_type(self.current_committed_scale_calibration()) == 'uniform')
        if numeric:
            values = (None, None, self.numeric_scale_frame())
        self.scale_frame_caption.setText(tr('Ref:' if not self.scale_edit_active and kind in ('reference', 'unknown') else 'Frame:'))
        tip = (tr('Source picture pixels and frame') if kind == 'source' else
               tr('Reference pixels and reference frame; original point observation unavailable. Re-place the point to record a source observation.') if kind == 'reference' else
               tr('Reference pixels; original point observation and reference frame unavailable.') if kind in ('mixed', 'unknown') else
               tr('Select a bar and point to inspect its observation.'))
        frame = self.scale_source_edits[2]
        for field, value in zip(self.scale_source_edits, values):
            if not self.scale_edit_active or not field.hasFocus() or not field.isModified():
                field.setText('' if value is None else str(round(value)))
                field.setModified(False)
            field.setEnabled(bool(bars) or numeric if field is frame else point is not None)
            field.setReadOnly(not self.scale_edit_active or (field is not frame and kind != 'source'))
            field.setToolTip(tip)
        self._scale_locate_frame = values[2]
        if numeric:
            tip = tr('Placement frame for the numeric scale. The ratio stays unchanged.')
        elif self.scale_edit_active and bars:
            tip = tr('Change the selected point, selected bars or all bars when none are selected. Coordinates are reprojected through Camera.')
            if point and kind == 'source':
                observation = self.scale_point_observation(bars[0], point[1])
                original = observation.get('original_observation')
                if original:
                    tip = tr('Reprojected from frame {frame}. Editing X or Y records an observation in the displayed frame.',
                             frame=original['frame'])
        frame.setToolTip(tip)
        self.scale_frame_caption.setToolTip(tip)
        if len(frames) > 1:
            frame.setPlaceholderText(tr('Multiple'))
        else:
            frame.setPlaceholderText('?' if kind == 'unknown' else '—')
        frame.validator().setRange(1, max(1, int(self.session.max_frame)))
        self.scale_locate_btn.setEnabled(values[2] is not None and 1 <= int(values[2]) <= self.session.max_frame)

    @staticmethod
    def scale_point_observation(bar, index):
        observations = bar.get('raw_observations') or ()
        return observations[index] if index < len(observations) else None

    @staticmethod
    def ruler_guide(bar, tick=None):
        """Project onto a straight line in the common registered picture."""
        raw = np.asarray(bar.get('raw_click_points') or bar['points'], float)
        if len(raw) < 3 or not np.isfinite(raw).all():
            return None
        support = raw if tick is None else np.delete(raw, tick, axis=0)
        center = support.mean(axis=0)
        axis = np.linalg.svd(support-center, full_matrices=False)[2][0]
        along = (raw-center) @ axis
        if not ((np.diff(along) > 0).all() or (np.diff(along) < 0).all()):
            return None
        proposed = center + along[:, None] * axis
        changed = np.linalg.norm(proposed - raw, axis=1)
        if (changed.max() if tick is None else changed[tick]) < .5:
            return None
        return proposed.tolist()

    def update_snap_actions(self):
        selected = self.scale_selected_bar_indexes() if self.scale_edit_active else []
        bar = self.scale_pending_bars[selected[0]] if len(selected) == 1 else None
        point = self.scale_selected_point
        self.snap_tick_action.setEnabled(bool(bar and point and self.ruler_guide(bar, point[1])))
        self.snap_bar_action.setEnabled(bool(bar and self.ruler_guide(bar)))

    def snap_ruler(self, single):
        index, = self.scale_selected_bar_indexes()
        bar = self.scale_pending_bars[index]
        tick = self.scale_selected_point[1] if single else None
        proposed = self.ruler_guide(bar, tick)
        if proposed is None:
            return
        width, height = self.session.annotation_view_size()
        raw = list(bar.get('raw_click_points') or bar['points'])
        observations = list(bar.get('raw_observations') or [None]*len(raw))
        for i in ([tick] if single else range(len(raw))):
            if self.scale_pending_space == 'source':
                prior = observations[i] or {}
                frame = prior.get('frame', self.scale_reference_frame())
                matrix = self.camera_reference_matrix(self.scale_reference_frame(), frame, expanded=False)
                mapped = self.camera_canvas_transform_point(matrix, *proposed[i])
                if mapped is None or not (0 <= mapped[0] < width and 0 <= mapped[1] < height):
                    self.statusBar().showMessage(tr('Alignment falls outside the observation frame.'), 5000)
                    return
                observations[i] = dict(self.geometry_observation(mapped, frame), derived='manual_alignment',
                                       before_alignment=prior.get('before_alignment', prior))
            raw[i] = proposed[i]
        bar.update(points=list(raw), raw_click_points=raw)
        if self.scale_pending_space == 'source':
            bar['raw_observations'] = observations
        bar.pop('fit', None)
        self.scale_text_user_dirty = False
        self.scale_evidence_changed()
        self.refresh_scale_bar_overlay()

    def numeric_scale_frame(self):
        if self.scale_edit_active:
            return self.scale_draft_options.get('placement_frame')
        cal = self.current_committed_scale_calibration()
        return cal.get('placement_frame') if isinstance(cal, dict) else None

    def reframe_scale_selection(self, frame):
        """Prepare every projection before modifying anything in the draft."""
        bars = self.scale_pending_bars
        selected = self.scale_selected_bar_indexes() or range(len(bars))
        if not bars:
            self.set_scale_option('placement_frame', frame)
            return True
        targets = ([self.scale_selected_point] if self.scale_selected_point is not None and len(selected) == 1 else
                   [(i, j) for i in selected for j in range(len(bars[i]['points']))])
        width, height = self.session.annotation_view_size()
        changes = []
        for index, point in targets:
            observation = self.scale_point_observation(bars[index], point)
            if observation is None:
                (x, y, ref), _ = scale_point_display(bars[index], point)
                if (ref is None and self.camera_motion_enable_check.isChecked()
                        and (self.camera_motion_keyframes or self.camera_motion_by_frame)):
                    self.statusBar().showMessage(tr('Source frame · registration unavailable'), 5000)
                    return False
                source = dict(self.geometry_observation((x, y), ref or frame), derived='reference')
            else:
                if observation['frame'] == frame:
                    continue
                source = observation.get('original_observation', observation)
            matrix = self.camera_reference_matrix(source['frame'], frame, expanded=False)
            mapped = self.camera_canvas_transform_point(matrix, *source['source_px'])
            if mapped is None or not (0 <= mapped[0] < width and 0 <= mapped[1] < height):
                self.statusBar().showMessage(tr('Cannot change frame. A point is unregistered or outside the target picture.'), 5000)
                return False
            revised = source
            if frame != source['frame']:
                revised = dict(self.geometry_observation(mapped, frame), derived='reprojection', original_observation=source)
            changes.append((index, point, revised))
        for index, point, revised in changes:
            bar = bars[index]
            bar.setdefault('raw_observations', [None]*len(bar['points']))[point] = revised
        for index in {i for i, _, _ in changes}:
            bar = bars[index]
            if all(obs and obs['frame'] == frame for obs in bar['raw_observations']):
                bar['placement_frame'] = frame
            else:
                bar.pop('placement_frame', None)
        if changes:
            self.scale_evidence_changed()
        return True

    def change_scale_source_observation(self):
        if not self.scale_edit_active:
            return
        frame = self.scale_source_edits[2]
        if frame.isModified() and frame.hasAcceptableInput():
            frame.setModified(False)
            self.reframe_scale_selection(int(frame.text()))
            self._scale_panel_key = None
            self.refresh_scale_bar_overlay()
            return
        if self.scale_selected_point is None:
            return
        index, point = self.scale_selected_point
        bar = self.scale_pending_bars[index]
        source = self.scale_point_observation(bar, point)
        if source is None:
            return
        old = source['source_px']
        values = [int(field.text()) if field.isModified() and field.hasAcceptableInput() else value
                  for field, value in zip(self.scale_source_edits, old)]
        if values == list(old):
            return
        x, y = values
        matrix = self.camera_reference_matrix(source['frame'], self.scale_reference_frame(), expanded=False)
        mapped = self.camera_canvas_transform_point(matrix, x, y)
        if mapped is None:
            self.statusBar().showMessage(tr('Source frame · registration unavailable'), 3500)
        else:
            self.move_scale_point_to(index, point, *mapped, source_point=(x, y), observation_frame=source['frame'])
        for field in self.scale_source_edits:
            field.setModified(False)
        self._scale_panel_key = None
        self.refresh_scale_bar_overlay()

    def locate_scale_point(self):
        frame = self._scale_locate_frame
        if frame is not None and 1 <= int(frame) <= self.session.max_frame:
            self.sync_video_to_frame(int(frame), update_panels=True)
            self.refresh_scale_bar_overlay()

    def add_scale_point_from_panel(self):
        selected = self.scale_selected_bar_indexes()
        if len(selected) != 1:
            return
        index = selected[0]
        bar = self.scale_pending_bars[index]
        chosen = self.scale_constraint_combo.currentData()
        segment = (chosen[2] if chosen and chosen[:2] == ('length', bar['id']) else
                   min(self.scale_selected_point[1], len(bar['points']) - 2) if self.scale_selected_point else 0)
        middle = np.mean(bar['points'][segment:segment+2], axis=0)
        matrix = self.camera_reference_matrix(self.scale_reference_frame(), self.current_frame, expanded=False)
        source = self.camera_canvas_transform_point(matrix, *middle)
        if source is None:
            self.statusBar().showMessage(tr('Source frame · registration unavailable'), 3500)
        else:
            self.scale_insert_middle_point(index, segment, middle, source_point=source)
            self.refresh_scale_bar_overlay()

    def scale_constraint(self):
        target = self.scale_constraint_combo.currentData()
        if target is None:
            return None, None, None
        kind, name, other = target
        bars, constraints, _ = self.scale_panel_evidence()
        if kind == 'length':
            bar = next((bar for bar in bars if bar['id'] == name), None)
            if bar is not None and scale_bar_role(bar, constraints) != 'direction_only':
                return kind, (bar, other), self.scale_length_map(bar).get(other)
        else:
            for i, con in enumerate(constraints):
                if (name, other) == (con['line_a'], con['line_b']):
                    return kind, i, con['deg']
        return None, None, None

    def select_scale_constraint_identity(self, target):
        combo = self.scale_constraint_combo
        combo.setCurrentIndex(next((i for i in range(combo.count()) if combo.itemData(i) == target), 0))

    def select_scale_constraint(self, *_):
        kind, _, value = self.scale_constraint()
        self.scale_constraint_unit.setText('°' if kind == 'angle' else 'cm' if kind == 'length' else 'cm/°')
        if not self.scale_edit_active or not self.scale_constraint_edit.hasFocus() or not self.scale_constraint_edit.isModified():
            self.scale_constraint_edit.setText(f'{value:.9g}' if value is not None else '')
            self.scale_constraint_edit.setModified(False)
        self.scale_constraint_edit.setEnabled(bool(kind))
        self.scale_constraint_edit.setReadOnly(not self.scale_edit_active)
        self.scale_clear_constraint_btn.setEnabled(self.scale_edit_active and value is not None)

    def apply_scale_constraint_value(self, *, clear=False):
        if not self.scale_edit_active:
            return
        kind, target, _ = self.scale_constraint()
        field = self.scale_constraint_edit
        if not kind or (not clear and not field.isModified()):
            return
        try:
            value = None if clear else float(field.text())
            if value is not None and not (0. < value < (180. if kind == 'angle' else math.inf)):
                raise ValueError
        except ValueError:
            field.setModified(False)
            self.select_scale_constraint()
            return
        if kind == 'length':
            bar, index = target
            lengths = self.scale_length_map(bar)
            if value is None:
                lengths.pop(index, None)
            else:
                lengths[index] = value
            self.write_scale_length_map(bar, lengths)
        elif value is None:
            self.scale_pending_constraints.pop(target)
        else:
            self.scale_pending_constraints[target]['deg'] = value
        field.setModified(False)
        self.scale_evidence_changed()
        self.refresh_scale_bar_overlay()

    def set_scale_intervals(self):
        selected = self.scale_selected_bar_indexes()
        if len(selected) != 1:
            return
        bar = self.scale_pending_bars[selected[0]]
        result = self.scale_review_options('Set intervals',
            'Enter the common length only if the actual ruler intervals are equal.',
            [('cm', 'Length (cm)', '')])
        if result:
            try:
                length = float(result['cm'])
                if not math.isfinite(length) or length <= 0:
                    raise ValueError
            except ValueError:
                self.statusBar().showMessage(tr('Enter a positive length in cm.'), 3500)
                return
            self.write_scale_length_map(bar, dict.fromkeys(range(len(bar['points']) - 1), length))
            self.scale_evidence_changed()
            self.refresh_scale_bar_overlay()

    def add_scale_angle_from_panel(self):
        selected = self.scale_selected_bar_indexes()
        if len(selected) == 2:
            self.open_scale_angle_editor(*selected)
            return
        result = self.scale_review_options('Add angle', 'Select two distinct bars.',
                                           [('a', 'First bar', tuple(b['id'] for b in self.scale_pending_bars)),
                                            ('b', 'Second bar', tuple(b['id'] for b in self.scale_pending_bars))])
        if result and result['a'] != result['b']:
            self.open_scale_angle_editor(result['a'], result['b'])
