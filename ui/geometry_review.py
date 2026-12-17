"""Non-modal Scale and migration review. Candidate geometry is kept outside the session."""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QRect, QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import (QAbstractItemView, QFormLayout, QHBoxLayout, QHeaderView,
                               QRubberBand, QTableWidgetItem, QTextBrowser, QVBoxLayout)

from app.i18n import bind_text, display_text, join_text, tr
from ui.geometry_diagnostics import (diagnostic_html, evidence_label, evidence_links, evidence_target,
                                     geometry_issue_text, scale_status_style, validation_only, ruler_warning)
from ui.help_text import set_help
from ui.scale_fit import conditional_scale_reasons
from ui.scale_review_state import SCALE_MODE_KEYS, saved_scale_mode, saved_ruler_highlights, compatible_plane_choices
from core.annotation_geometry import registered_annotation_rows
from core.camera_geometry import camera_geometry_fingerprint, saved_camera_motion
from core.camera_solution import freeze_camera_solution
from core.scale_calibration import RULER_PLANE
from core.scale_calibration import (RulerAngleConflict, RulerIntervalError, RulerLengthConflict, RulerObservationError, RulerPointError,
                                    calibration_to_json_value)
from ui.widgets import QCheckBox, QComboBox, QDialog, QLabel, QLineEdit, QPushButton, QTableWidget, QToolButton, ResolvedComboBox


class ReviewDetails(QTextBrowser):
    def setHtml(self, text):
        super().setHtml(display_text(text))
        bind_text(self, 'content', text, 'setHtml', 'toHtml')


class GeometryReviewDialog(QDialog):
    def __init__(self, window, report=None):
        super().__init__(window)
        self.reviewer = window
        self.session = window.session
        self.document = getattr(window, '_document_load_generation', 0)
        self.report = report
        self.preview = None
        self.review_highlights = {}
        self.review_actions = []
        self.signature = None
        self.start_point = None
        self._reading_draft = False
        self.pick_band = QRubberBand(QRubberBand.Shape.Rectangle, window.canvas)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle(tr('Review Scale'))
        self.resize(660, 0)
        self._controls_height = None
        body = QVBoxLayout(self)

        self.status = QLabel()
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        self.status.setToolTip(tr('A valid candidate is previewed on the main canvas. This window is for choosing a model and reviewing diagnostics; previewing does not change the saved calibration.'))
        self.status.setStyleSheet('font-weight: 600')
        modes = QHBoxLayout()
        body.addLayout(modes)
        modes.addWidget(QLabel(tr('Model:')))
        self.model = ResolvedComboBox(self)
        self.viewing_saved = False
        choices = [('auto', 'Auto'), ('uniform', 'Uniform'),
                   ('ruler_1d', 'Ruler 1D'), ('restricted', 'Ruler-based 2D'), ('affine', 'Affine'),
                   ('homography', 'Homography'), ('local_field', 'Local field')]
        camera = None if not report else report.get('camera_candidate') or (report.get('candidate') or {}).get('camera_anchor_keyframes')
        self.camera_preview = QPushButton(tr('Preview Camera'), self)
        self.camera_preview.setCheckable(True)
        self.camera_preview.setVisible(bool(camera and camera != window.compact_camera_state()))
        self.camera_preview.clicked.connect(lambda checked: self.select_model('camera' if checked else 'saved'))
        for key, label in choices:
            self.model.addItem(label, key)
        modes.addWidget(self.model, 1)
        modes.addWidget(self.camera_preview)
        self.edit_evidence = QPushButton(tr('Edit bars'), self)
        self.edit_evidence.clicked.connect(self.open_rulers)
        modes.addWidget(self.edit_evidence)
        self.reset_preview = QPushButton(tr('Revert preview'), self)
        self.reset_preview.clicked.connect(lambda: self.select_model('saved'))
        modes.addWidget(self.reset_preview)

        self.advanced = QToolButton(self)
        self.advanced.setText(tr('Advanced'))
        self.advanced.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.advanced.setArrowType(Qt.ArrowType.RightArrow)
        self.advanced.setCheckable(True)
        modes.addWidget(self.advanced)
        self.advanced.toggled.connect(self.advanced_changed)
        self.form = QFormLayout()
        body.addLayout(self.form)
        self.inputs = {}
        fields = window.scale_review_fields()
        for key, label, value in fields:
            if key == 'click_sigma_px':
                continue
            if key == 'sigma':
                label = 'Click uncertainty (Scale reference px)'
            if window.scale_edit_active:
                value = window.scale_draft_options.get('click_sigma_px' if key == 'sigma' else key, value)
            if key in ('direction', 'axes'):
                field = QComboBox(self)
                choices = ('Reference image +X', 'Along bar') if key == 'axes' else ('First to last tick', 'Last to first tick')
                field.addItems(choices)
                if key == 'axes':
                    set_help(field, tr('Choose the output direction for Ruler-based 2D. Changing axes can change X/Y, bearings and signed components.'))
                field.setCurrentIndex(int(value))
                field.currentIndexChanged.connect(self.inputs_changed)
            else:
                field = QLineEdit(str(value), self)
                field.textChanged.connect(self.inputs_changed)
            self.form.addRow(QLabel(tr('{label}:', label=tr(label))), field)
            self.inputs[key] = field
        self.extents = QComboBox(self)
        for key, label in [('manual', 'Custom area'), ('view', 'Current view'), ('coverage', 'Video coverage'),
                           ('canvas', 'Expanded canvas'), ('draw', 'Draw area')]:
            self.extents.addItem(label, key)
        self.inputs['click_sigma_px'] = self.inputs['sigma']
        self._extent_mode = (window.scale_draft_options['area_policy'] if window.scale_edit_active
                             else window.saved_scale_panel_options()['area_policy'])
        self.remember_extent(self._extent_mode)
        self.extents.activated.connect(self.select_extent)
        self.form.addRow(QLabel(tr('Area:')), self.extents)
        self.cross_axis_assumption = QCheckBox(tr('Equal cross scale at first tick'))
        self.cross_axis_assumption.setChecked(window.scale_draft_options['cross_axis_equal_first_tick']
                                               if window.scale_edit_active else window.scale_ruler_assumption_default())
        self.cross_axis_assumption.setToolTip(tr('Assume that the perpendicular scale at the first tick equals the along-ruler scale there.'))
        self.cross_axis_assumption.stateChanged.connect(self.inputs_changed)
        self.form.addRow(self.cross_axis_assumption)
        self.locate = QComboBox(self)
        self.locate.activated.connect(self.locate_ruler)
        self.form.addRow(self.locate)

        self.next_step = QLabel()
        self.next_step.setWordWrap(True)
        self.next_step.setTextFormat(Qt.TextFormat.RichText)
        self.next_step.linkActivated.connect(self.follow_link)
        body.addWidget(self.next_step)
        self.diagnostics = ReviewDetails()
        self.diagnostics.setOpenLinks(False)
        self.diagnostics.anchorClicked.connect(lambda url: self.follow_link(url.toString()))
        self.diagnostics.setMinimumHeight(125)
        body.addWidget(self.diagnostics, 1)
        self.findings = QTableWidget(0, 2)
        self.findings.setHorizontalHeaderLabels([tr('Observation or constraint'), tr('Finding')])
        self.findings.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.findings.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.findings.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.findings.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.findings.setMinimumHeight(95)
        self.findings.hide()
        self.findings.cellClicked.connect(
            lambda row, _: self.locate_target(self.findings.item(row, 0).data(Qt.ItemDataRole.UserRole)))
        self.diagnostic_rows = []
        body.addWidget(self.findings)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.TextFormat.RichText)
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.summary.linkActivated.connect(self.follow_link)
        body.addWidget(self.summary)
        footer = QHBoxLayout()
        body.addLayout(footer)
        self.preview_button = QPushButton(tr('Recalculate'), self)
        self.preview_button.clicked.connect(self.force_recalculate)
        self.confirm_button = QPushButton(tr('Apply selection'), self)
        self.confirm_button.clicked.connect(self.apply_choice)
        self.cancel_button = QPushButton(tr('Cancel'), self)
        self.cancel_button.clicked.connect(self.reject)
        footer.addWidget(self.preview_button)
        footer.addStretch()
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.confirm_button)

        self.pending = QTimer(self)
        self.pending.setSingleShot(True)
        self.pending.timeout.connect(self.recalculate)
        self.watch = QTimer(self)
        self.watch.timeout.connect(self.watch_evidence)
        self.watch.start(350)
        self.model.currentIndexChanged.connect(self.choose_model)
        self.model.activated.connect(lambda _: (self.viewing_saved or self.camera_preview.isChecked()) and self.choose_model())
        self.finished.connect(self.clear_preview)
        window.canvas.installEventFilter(self)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and hasattr(self, 'diagnostic_rows'):
            self.refresh_findings()

    def fit_controls(self):
        layout = self.layout()
        layout.activate()
        height = layout.totalHeightForWidth(self.width()) if layout.hasHeightForWidth() else layout.sizeHint().height()
        height = max(height, self.minimumSizeHint().height())
        if height != self._controls_height:
            self._controls_height = height
            self.resize(self.width(), height)

    def owns_project(self):
        w = self.reviewer
        return (w.session is self.session and self.document == getattr(w, '_document_load_generation', 0)
                and not w._closing and getattr(w, '_geometry_review_dialog', None) is self)

    def review_mode(self):
        if self.camera_preview.isChecked():
            return 'camera'
        return 'saved' if self.viewing_saved else self.model.currentData()

    def select_model(self, key):
        selected = saved_scale_mode(self.reviewer.current_committed_scale_calibration()) if key in ('saved', 'camera') else key
        index = self.model.findData(selected)
        if index >= 0:
            with QSignalBlocker(self.model):
                self.model.setCurrentIndex(index)
            self.choose_model(saved=key == 'saved', camera=key == 'camera')

    def choose_model(self, *_args, saved=False, camera=False):
        self.camera_preview.setChecked(camera)
        self.viewing_saved = saved
        self.reset_preview.setEnabled(not saved)
        mode = self.review_mode()
        if mode in SCALE_MODE_KEYS:
            w = self.reviewer
            if w.scale_edit_active and self.owns_project() and mode != w.scale_model_combo.currentData():
                with QSignalBlocker(w.scale_model_combo):
                    w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData(mode))
                w.scale_evidence_changed()
        self.model.setResolution('Auto', tr('Pending'))
        self.set_field_visibility(self.solve_mode())
        self.schedule()

    def solve_mode(self):
        mode = self.review_mode()
        if mode == 'auto':
            if self.uses_scale_draft():
                result = self.reviewer.scale_draft.result
                return result.diagnostics.get('selected_mode', 'auto') if result is not None else 'auto'
            return self.reviewer.automatic_scale_review_mode(self.settings())
        return mode

    def uses_scale_draft(self):
        return self.reviewer.scale_edit_active and self.review_mode() in SCALE_MODE_KEYS

    def read_draft_options(self):
        w = self.reviewer
        options = w.scale_draft_options
        for name, field in self.inputs.items():
            if name == 'sigma':
                continue
            with QSignalBlocker(field):
                if isinstance(field, QComboBox):
                    field.setCurrentIndex(int(options[name]))
                elif name == 'roi' and options['area_policy'] in ('coverage', 'canvas') and w.scale_draft.result and w.scale_draft.result.area:
                    field.setText(w.format_scale_area(w.scale_draft.result.area))
                else:
                    field.setText(str(options[name]))
        with QSignalBlocker(self.cross_axis_assumption):
            self.cross_axis_assumption.setChecked(options['cross_axis_equal_first_tick'])
        self.remember_extent(options['area_policy'])

    def inputs_changed(self, *_):
        if not self.owns_project():
            return
        if self.uses_scale_draft():
            w = self.reviewer
            values = self.settings()
            values.pop('sigma')
            if self.sender() is self.inputs['roi'] and values['roi'] != w.scale_draft_options['roi']:
                self.remember_extent('manual')
                values['area_policy'] = 'manual'
            elif values['area_policy'] in ('coverage', 'canvas'):
                values['roi'] = w.scale_draft_options['roi']
            if any(w.scale_draft_options.get(k) != val for k, val in values.items()):
                w.scale_draft_options.update(values)
                w.scale_evidence_changed()
        elif self.sender() is self.inputs['roi']:
            self.remember_extent('manual')
        self.set_field_visibility(self.solve_mode())
        self.schedule()

    def set_field_visibility(self, key):
        # Keep single-ruler controls available even when incomplete evidence has
        # no recommendation yet. Never hide a field needed to repair a failure.
        evidence, _ = self.reviewer.scale_review_observations()
        directional_auto = self.review_mode() == 'auto' and (len(evidence) == 1 or key in ('restricted', 'uniform'))
        planar = key in ('auto', 'uniform', 'affine', 'homography') and not directional_auto
        ruler = key in ('ruler_1d', 'restricted') or directional_auto
        advanced = self.advanced.isChecked()
        use_assumption = self.cross_axis_assumption.isChecked()
        for name, field in self.inputs.items():
            if name == 'click_sigma_px':
                continue
            manual_cross = name in ('angle', 'scale', 'reference', 'basis') and (key == 'restricted' or directional_auto) and not use_assumption
            visible = (advanced and (name == 'roi' and key in ('auto', 'uniform', 'affine', 'homography', 'restricted', 'local_field')
                       or name == 'axes' and (key == 'restricted' or directional_auto)
                       or name == 'direction' and (key == 'ruler_1d' or (ruler and self.inputs['axes'].currentIndex() == 1))
                       or name == 'sigma' and (ruler or planar)
                       or name in ('length_rel_tol', 'angle_deg_tol', 'model_disagreement_rel') and planar)
                       or manual_cross)
            self.form.setRowVisible(field, visible)
        self.form.setRowVisible(self.extents, self.form.isRowVisible(self.inputs['roi']))
        self.form.setRowVisible(self.cross_axis_assumption, key == 'restricted' or directional_auto)

    def advanced_changed(self, *_):
        self.set_field_visibility(self.solve_mode())
        self.advanced.setArrowType(Qt.ArrowType.DownArrow if self.advanced.isChecked() else Qt.ArrowType.RightArrow)
        self.diagnostics.setVisible(self.advanced.isChecked())
        self.refresh_findings()
        self.fit_controls()

    def settings(self):
        values = {name: (field.currentIndex() if isinstance(field, QComboBox) else field.text())
                  for name, field in self.inputs.items()}
        values['cross_axis_equal_first_tick'] = self.cross_axis_assumption.isChecked()
        values['area_policy'] = self._extent_mode
        return values

    def evidence_key(self):
        if self.uses_scale_draft():
            return self.reviewer.scale_draft.generation, self.review_mode()
        return self.reviewer.geometry_review_key(), self.review_mode(), tuple(self.settings().items())

    def schedule(self, *_):
        if hasattr(self, 'pending'):
            key = self.evidence_key()
            if self.pending.isActive() and getattr(self, '_scheduled_key', None) == key:
                return  # video repaint must not postpone a pending review forever
            self._scheduled_key = key
            self.confirm_button.setEnabled(False)
            self.status.setText(tr('Updating'))
            self.pending.start(180)  # debounce typing, dragging and evidence edits
            if self.preview is not None and self.signature != key and not self.uses_scale_draft():
                self.preview = None
                self.summary.clear()
                self.next_step.hide()
                self.diagnostics.clear()
                self.findings.setRowCount(0)
                self.reviewer.refresh_geometry_review_preview()

    def watch_evidence(self):
        if not self.owns_project():
            self.reject()
        elif not self.uses_scale_draft() and not self.pending.isActive() and self.signature != self.evidence_key():
            self.schedule()

    def open_rulers(self):
        if not self.owns_project():
            return
        w = self.reviewer
        if self.review_mode() not in SCALE_MODE_KEYS:
            self.select_model(w.scale_model_combo.currentData() if w.scale_edit_active
                              else saved_scale_mode(w.current_committed_scale_calibration()))
        w.show_calibration_page(w.scale_tab_widget)
        if not w.scale_edit_active:
            w.begin_scale_edit()
            self.read_draft_options()
        self.schedule()

    def show_next_step(self, mode, calibration, bars, actions, ready):
        from ui.scale_guidance import correction_rows, needs_independent_bar, suggested_bars
        self.suggested_pair = None
        steps = []
        if mode == 'camera':
            if not ready:
                steps.append(tr('Check anchors at the affected frames, or keep the current Camera.'))
        else:
            if actions:
                labels = list(dict.fromkeys(evidence_label(t) for t in actions))
                steps.append(evidence_links(tr('Click to check or edit {targets}', targets=' · '.join(labels[:4]))))
            if corrections := correction_rows(self.fit_report):
                steps.append(evidence_links(corrections[0][0]))
            if bars and needs_independent_bar(calibration, self.fit_report):
                choices = suggested_bars(bars, self.session.annotation_view_size())
                if choices:
                    name, self.suggested_pair = choices[0]
                    show = tr('Show a suggested {direction} bar', direction=tr(name))
                    steps.append(tr('Keep the existing bars. Add independent measurements.') + ' <a href="suggest">' + show + '</a>')
            if not steps and not ready and mode != 'saved':
                steps.append(tr('Open Advanced to check the constraints and model options.'))
        self.next_step.setVisible(bool(steps))
        self.next_step.setText('<b>' + tr('Next step') + '</b> · ' + join_text('<br>', steps))

    def follow_link(self, link):
        if not self.owns_project():
            return
        if link == 'suggest' and self.suggested_pair:
            self.open_rulers()
            self.reviewer.show_suggested_bar(self.suggested_pair)
        else:
            self.locate_target(evidence_target(link))

    def locate_ruler(self, index):
        if index <= 0:
            return
        identity = self.locate.itemData(index)
        self.locate.setCurrentIndex(0)
        self.locate_target(identity)

    def locate_target(self, identity):
        if identity is None or not self.owns_project():
            return
        if isinstance(identity, tuple) and len(identity) == 3 and identity[2] == 'angle':
            self.open_rulers()
            w = self.reviewer
            ids = {bar['id']: i for i, bar in enumerate(w.scale_pending_bars)}
            if identity[0] in ids and identity[1] in ids:
                pair = [ids[identity[0]], ids[identity[1]]]
                w.scale_selected_lines, w.scale_selected_point = pair, None
                bar = w.scale_pending_bars[pair[0]]
                observed = next((point for point in bar.get('raw_observations', ()) if point), None)
                if observed:
                    w.sync_video_to_frame(int(observed['frame']), update_panels=True)
                w.open_scale_angle_editor(*pair)
                w.refresh_scale_bar_overlay()
            return
        line_id, point_index = identity[:2] if isinstance(identity, tuple) else (identity, None)
        interval = isinstance(identity, tuple) and len(identity) == 3 and identity[2] == 'interval'
        self.open_rulers()
        w = self.reviewer
        for i, line in enumerate(w.scale_pending_bars):
            if line['id'] == line_id:
                w.scale_selected_lines = [i]
                w.scale_selected_point = (i, int(point_index)) if point_index is not None and not interval else None
                observations = line.get('raw_observations') or []
                observed = observations[int(point_index)] if point_index is not None and int(point_index) < len(observations) else None
                observed = observed or {}
                frame = observed.get('source_observation_frame') or observed.get('frame')
                if frame is not None:
                    w.sync_video_to_frame(int(frame), update_panels=True)
                else:
                    frame = w.current_frame
                w.refresh_scale_bar_overlay()
                if interval:
                    w.select_scale_constraint_identity(('length', line_id, int(point_index)))
                    w.select_scale_constraint()
                if interval and int(point_index) + 1 < len(line['points']):
                    mid = np.mean(line['points'][int(point_index):int(point_index) + 2], axis=0)
                    display = w.scale_space_point_to_display(*mid, space=w.scale_pending_space,
                        frame_id=int(frame), reference_frame=line.get('reference_frame'))
                    if display is not None:
                        w.open_scale_segment_editor(i, int(point_index), *display)
                break

    def select_extent(self, index):
        mode = self.extents.itemData(index)
        if self.uses_scale_draft():
            w = self.reviewer
            if mode == 'draw':
                w.show_calibration_page(w.scale_tab_widget)
                w.scale_draw_btn.setChecked(True)
            else:
                w.set_scale_area(mode)
            self.read_draft_options()
            return
        if mode == 'draw':
            self.remember_extent(self._extent_mode)
            self.start_point = QPoint()
            self.pick_band.hide()
            self.summary.setText(tr('Drag a rectangle on the video. Press Esc to stop drawing.'))
        elif mode == 'view':
            self.set_extent(mode)
        else:
            self.remember_extent(mode)
            self.schedule()

    def remember_extent(self, mode):
        self._extent_mode = mode
        with QSignalBlocker(self.extents):
            self.extents.setCurrentIndex(self.extents.findData(mode))

    def set_extent(self, mode, rect=None):
        try:
            bounds = self.reviewer.scale_view_extent(rect)
            self.inputs['roi'].setText(', '.join(f'{v:.8g}' for v in bounds))
            self.remember_extent('manual' if rect is not None else mode)
        except ValueError as exc:
            self.remember_extent(self._extent_mode)
            self.summary.setText(tr(str(exc)))

    def eventFilter(self, obj, event):
        if self.start_point is None or obj is not self.reviewer.canvas or not self.owns_project():
            return False
        kind = event.type()
        if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self.start_point = None
            self.pick_band.hide()
            return True
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            self.start_point = event.position().toPoint()
            self.pick_band.setGeometry(QRect(self.start_point, self.start_point))
            self.pick_band.show()
            return True
        if self.pick_band.isVisible() and kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            rect = QRect(self.start_point, event.position().toPoint()).normalized()
            self.pick_band.setGeometry(rect)
            if kind == QEvent.Type.MouseButtonRelease:
                self.start_point = None
                self.pick_band.hide()
                self.set_extent('view', rect)
            return True
        return False

    def force_recalculate(self):
        if self.owns_project() and self.uses_scale_draft():
            self.reviewer.scale_evidence_changed(record=False)
        self.recalculate()

    def recalculate(self):
        self.pending.stop()
        if self._reading_draft or not self.owns_project():
            return
        w = self.reviewer
        if getattr(w, '_scale_drag_active', False):
            self.schedule()
            return
        draft = self.uses_scale_draft()
        outcome = None
        if draft:
            self._reading_draft = True
            try:
                outcome = w.scale_draft.request_now()
            finally:
                self._reading_draft = False
            if outcome is None:
                self.preview = None
                self.confirm_button.setEnabled(False)
                self.status.setText(tr('Updating'))
                return
            self.read_draft_options()
        self.signature = self.evidence_key()
        self.preview = None
        mode = self.review_mode()
        solve_mode = self.solve_mode()
        self.set_field_visibility(solve_mode)
        active = w.current_committed_scale_calibration()
        details, proposed, camera = [], None, None
        self.fit_report = {}
        self.review_highlights, self.review_actions = {}, []
        self.diagnostic_rows = []
        failed_ruler_point = None
        missing_intervals = []
        conditional_reasons = []
        ready = False
        if self.report and mode != 'camera':
            issues = [] if self.report.get('activated') else self.report.get('issues', [])
            details.extend(dict(text=geometry_issue_text(issue), severity='warning') for issue in issues)
            camera_issues = self.report.get('camera_review_issues', [])
            if camera_issues:
                details.append(tr('Optional Camera revision — the current Camera is retained:'))
                details.extend(dict(text=geometry_issue_text(code), severity='warning') for code in camera_issues)
            if issues or camera_issues:
                details.append(tr('Scale and Camera can be reviewed separately. Choosing a Scale model keeps the currently saved Camera.'))
        if mode == 'saved':
            self.review_highlights = saved_ruler_highlights(active)
            if isinstance(active, dict) and active.get('diagnostics'):
                diag = active['diagnostics']
                self.fit_report = diag
                if diag.get('status') and diag.get('candidates'):
                    details.extend(self.fit_details(diag))
                else:
                    details.extend(self.observation_details(diag))
                    details.extend(self.constraint_details(diag))
        else:
            try:
                if mode == 'camera':
                    from core.geometry_revision import inspect_revision
                    evidence = dict(self.session.metadata, scale_calibration=w.compact_scale_calibration(),
                                    camera_anchor_keyframes=w.compact_camera_state())
                    fresh = inspect_revision(evidence)
                    camera = fresh.get('camera_candidate') or (fresh.get('candidate') or {}).get('camera_anchor_keyframes')
                    if not camera or camera == evidence['camera_anchor_keyframes']:
                        raise ValueError('No alternate Camera revision is available for these anchors.')
                    proposed, ready = w.scale_for_camera_revision(active, camera)
                    coverage = fresh.get('camera_comparison', {})
                    if coverage:
                        details.append(tr('Comparable Camera frames: {paired} / {total}', **coverage))
                        counts = join_text(', ', [tr('{status} {count}', status=geometry_issue_text(status), count=count) for status, count in coverage['candidate'].items()])
                        details.append(tr('Preview Camera status: {counts}', counts=counts))
                    if not ready:
                        details.append(tr('Camera can be previewed. Re-register the rulers from their source observations before applying.'))
                elif draft:
                    if outcome.error is not None:
                        raise outcome.error
                    proposed = outcome.display_calibration
                    ready = outcome.state in ('accepted', 'conditional')
                    if outcome.notice:
                        details.append(dict(text=tr(outcome.notice), severity='warning'))
                    details.extend(self.fit_details(outcome.diagnostics))
                else:
                    if solve_mode == 'restricted' and self.cross_axis_assumption.isChecked():
                        try:
                            preset = w.scale_ruler_preset(float(self.inputs['sigma'].text()))
                            details.append(tr('Default transverse assumption: equal scale at the first tick; angle {angle:.3f}°, scale {scale:.4g} px/cm, reference ({x}, {y}).',
                                angle=preset['angle'], scale=preset['scale'],
                                x=preset['reference'].split(',')[0].strip(),
                                y=preset['reference'].split(',')[1].strip()))
                            if preset.get('provisional'):
                                details.append(tr(str(preset['basis'])))
                        except (ValueError, ArithmeticError) as exc:
                            details.append(tr(str(exc)))
                    outcome = w.solve_scale_review(mode, self.settings())
                    if outcome.area and self._extent_mode in ('coverage', 'canvas'):
                        with QSignalBlocker(self.inputs['roi']):
                            self.inputs['roi'].setText(w.format_scale_area(outcome.area))
                        self.signature = self.evidence_key()
                    if outcome.error is not None:
                        raise outcome.error
                    proposed, result = outcome.display_calibration, outcome.diagnostics
                    ready = outcome.state in ('accepted', 'conditional')
                    if ready:
                        conditional_reasons = conditional_scale_reasons(proposed, result['status'])
                    if outcome.notice:
                        details.append(dict(text=tr(outcome.notice), severity='warning'))
                        conditional_reasons.append(outcome.notice)
                    if ready and mode == 'auto':
                        details.append(tr('Auto recommends: {model}', model=w.scale_model_name(proposed)))
                    details.extend(self.fit_details(result))
                if proposed is not None or camera is not None:
                    self.preview = dict(calibration=proposed, camera=camera, ready=ready,
                                        conditional_reasons=conditional_reasons)
                    if camera is not None:
                        motion = saved_camera_motion(camera)
                        motion.key = ('geometry-review', camera_geometry_fingerprint(camera))
                        self.preview['motion'] = motion
            except (TypeError, ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
                if isinstance(exc, RulerIntervalError):
                    details.append(tr('{ruler}: enter lengths for intervals {intervals}.', ruler=exc.ruler_id,
                                      intervals=', '.join(str(i + 1) for i in exc.missing_segments)))
                    missing_intervals = [(exc.ruler_id, i, 'interval') for i in exc.missing_segments]
                elif isinstance(exc, RulerPointError):
                    details.append(tr('{ruler}: place ticks {points} before applying.', ruler=exc.ruler_id,
                                      points=', '.join(str(i + 1) for i in exc.missing_points)))
                    failed_ruler_point = (exc.ruler_id, exc.missing_points[0])
                    for point in exc.missing_points[1:]:
                        self.review_actions.append((tr('Locate {ruler} point {point} (check evidence)',
                            ruler=exc.ruler_id, point=point + 1), (exc.ruler_id, point)))
                elif isinstance(exc, RulerLengthConflict):
                    details.append(tr('{ruler} interval {interval}: expected {expected:.4g} cm, reference predicts {predicted:.4g} cm.',
                                      ruler=exc.ruler_id, interval=exc.segment + 1,
                                      expected=exc.expected_cm, predicted=exc.predicted_cm))
                    missing_intervals = [(exc.ruler_id, exc.segment, 'interval')]
                elif isinstance(exc, RulerAngleConflict):
                    details.append(tr('{first} ∠ {second}: {expected:.4g}° → {predicted:.4g}°; accepted limit {limit:.4g}°. Check both direction bars.',
                        first=exc.line_a, second=exc.line_b, expected=exc.expected_deg,
                        predicted=exc.predicted_deg, limit=exc.limit_deg))
                    for ruler in (exc.line_a, exc.line_b):
                        self._highlight_ruler(ruler, 'error')
                    self.review_actions.append((tr('Inspect angle {first} ∠ {second}',
                        first=exc.line_a, second=exc.line_b), (exc.line_a, exc.line_b, 'angle')))
                elif isinstance(exc, RulerObservationError):
                    failed_ruler_point = (exc.ruler_id, exc.point_index)
                    details.append(tr('{ruler}:P{point} · total {total:.3f} px · along {along:.3f} px · off-line {off_line:.3f} px · accepted click-error limit {limit:.3f} px',
                                      ruler=exc.ruler_id, point=exc.point_index + 1, total=exc.total_px,
                                      along=exc.along_px, off_line=exc.off_line_px, limit=exc.limit_px))
                else:
                    details.append(geometry_issue_text(str(exc)))
                if details:
                    details[-1] = dict(text=details[-1], severity='error')
                ready = False
                proposed = outcome.diagnostic_preview if outcome else None
                self.preview = dict(calibration=proposed, camera=None, ready=False) if proposed is not None else None
        evidence, _ = w.scale_review_observations()
        displayed = active if mode == 'saved' else proposed
        if isinstance(displayed, dict) and displayed.get('geometry_engine_version') == RULER_PLANE:
            axes = displayed.get('plane_axes')
            if axes:
                x, y = axes['reference_px']
                details.append(tr('Output axes: Reference image +X · F{frame} · ({x:.3g}, {y:.3g})',
                                  frame=axes['reference_frame'], x=x, y=y))
            else:
                details.append(tr('Output axes: Along bar'))
        if self.preview is not None and isinstance(proposed, dict):
            if proposed.get('primary_ruler_id'):
                details.append(tr('Reference bar: {ruler}', ruler=proposed['primary_ruler_id']))
            if proposed.get('cross_scale_basis') and proposed.get('type') != 'uniform':
                details.append(tr('Cross-axis assumption: {basis}', basis=tr(proposed['cross_scale_basis'])))
            elif isinstance(proposed, dict) and proposed.get('type') == 'uniform' and proposed.get('cross_scale_assumption'):
                details.append(tr('Uniform assumes equal scale in both directions across the measurement area.'))
        if failed_ruler_point is not None:
            self.review_highlights[failed_ruler_point[0]] = 'error'
        for ruler_id, _, _ in missing_intervals:
            self.review_highlights[ruler_id] = 'error'
        ids = {bar['id'] for bar in evidence}
        bars = w.scale_pending_bars if w.scale_edit_active else evidence + (
            active.get('excluded_lines', []) if isinstance(active, dict) else [])
        with QSignalBlocker(self.locate):
            self.locate.clear()
            self.locate.addItem('Locate bar/point', None)
            for bar in bars:
                key = bar['id']
                severity = self.review_highlights.get(key)
                label = (tr('{ruler} — conflict', ruler=key) if severity == 'error' else
                         tr('{ruler} — review', ruler=key) if severity == 'warning' else key)
                self.locate.addItem(label if key in ids else tr('{ruler} (excluded)', ruler=key), key)
                if severity:
                    from PySide6.QtGui import QColor
                    self.locate.setItemData(self.locate.count() - 1, QColor('#ef5350' if severity == 'error' else '#e8a137'), Qt.ItemDataRole.ForegroundRole)
            if failed_ruler_point is not None:
                self.locate.addItem(tr('Locate {ruler} point {point} (check evidence)',
                                       ruler=failed_ruler_point[0], point=failed_ruler_point[1] + 1),
                                    failed_ruler_point)
            for interval in missing_intervals:
                self.locate.addItem(tr('Edit {ruler} interval {interval}', ruler=interval[0], interval=interval[1] + 1),
                                    interval)
            for label, target in self.review_actions:
                self.locate.addItem(label, target)
        for target in ([failed_ruler_point] if failed_ruler_point is not None else []) + missing_intervals:
            ruler, i = target[:2]
            name = f'{ruler}:P{i+1}' if len(target) == 2 else f'{ruler}:P{i+1}–P{i+2}'
            self.diagnostic_rows.append((name, target, details[-1]['text'] if isinstance(details[-1], dict) else details[-1]))
        self.locate.setVisible(bool(bars) or bool(missing_intervals) or failed_ruler_point is not None)
        self.model.setResolution('Auto', w.scale_auto_label(displayed, outcome))
        available = mode in SCALE_MODE_KEYS or bool(details or self.diagnostic_rows or self.review_actions)
        self.advanced.setEnabled(available)
        if not available:
            self.advanced.setChecked(False)
        if bars:
            details.append(tr('Bars in fit: {ids}', ids=', '.join(bar['id'] for bar in evidence) or '—'))
        if 'warning' in self.review_highlights.values():
            details.insert(0, tr('Yellow marks a residual above the basic tolerance but within the accepted uncertainty limit. Check the marked point, length or angle.'))
        self.diagnostics.setHtml(diagnostic_html(details))
        actions = ([failed_ruler_point] if failed_ruler_point else []) + missing_intervals
        actions += [target for _, target in self.review_actions]
        self.show_next_step(mode, displayed, evidence, actions, ready)
        saved = w.scale_model_name(active)
        candidate = w.scale_model_name(displayed)
        self.status.setText(tr('Main canvas preview: {candidate}', candidate=candidate) if mode != 'saved' else
                            tr('Applied') + ' · ' + saved)
        state = outcome.state if outcome else 'applied'
        self.status.setStyleSheet(scale_status_style(displayed, state, bool(ruler_warning(displayed) or conditional_reasons)))
        if self.preview is not None:
            summary = w.scale_result_message(outcome) if draft else self.preview_summary(ready)
            if isinstance(proposed, dict) and proposed.get('cross_scale_assumption') == 'equal_at_first_tick':
                summary = join_text('\n', [summary, tr('Assume equal along-ruler and perpendicular scales at the first tick.')])
            elif isinstance(proposed, dict) and proposed.get('type') == 'uniform' and proposed.get('cross_scale_assumption'):
                summary = join_text('\n', [summary, tr('Uniform assumes equal scale in both directions across the measurement area.')])
            self.summary.setText(evidence_links(summary))
        elif mode == 'saved':
            self.summary.setText(tr('Choose a model to preview it on the main canvas.'))
        else:
            self.summary.setText(tr('No current mapping. The canvas shows pixels and the available observations.'))
        self.confirm_button.setEnabled(ready)
        self.advanced_changed()
        w.refresh_geometry_review_preview()

    def refresh_findings(self):
        if not self.advanced.isChecked():
            self.findings.hide()
            return
        seen = {target for _, target, _ in self.diagnostic_rows}
        rows = self.diagnostic_rows + [(label, target, '') for label, target in self.review_actions if target not in seen]
        self.findings.setSortingEnabled(False)
        self.findings.setRowCount(len(rows))
        for row, (label, target, finding) in enumerate(rows):
            item = QTableWidgetItem(str(display_text(label)))
            item.setData(Qt.ItemDataRole.UserRole, target)
            self.findings.setItem(row, 0, item)
            report = QTableWidgetItem(str(display_text(finding)))
            report.setToolTip(report.text())
            self.findings.setItem(row, 1, report)
        self.findings.setSortingEnabled(True)
        self.findings.setVisible(bool(rows))

    def fit_details(self, result):
        self.fit_report = result
        status = result['status']
        only_missing = validation_only(dict(diagnostics=result))
        details = [dict(text=geometry_issue_text(status), severity='warning' if 'conditional' in status or 'ambiguous' in status else '')]
        candidates = result.get('candidates', {})
        focus = result.get('selected_model') or result.get('requested_model') or self.review_mode()
        choices = compatible_plane_choices(result)
        if status in ('model_ambiguous', 'complex_model_needs_independent_validation') and choices:
            details.append(dict(text=tr('These models fit the observations: {models}. Try {model}, which is preferred for validation and simplicity; choose a model explicitly. Do not delete valid bars to remove ambiguity.',
                models=join_text(', ', [tr(name.capitalize()) for name in choices]), model=tr(choices[0].capitalize())), severity='warning'))
        if focus not in candidates and candidates:
            focus = choices[0] if choices else next((name for name in ('homography', 'affine', 'uniform')
                          if name in candidates and candidates[name].get('rank') == candidates[name].get('required_rank')), next(iter(candidates)))
        ordered = sorted(candidates.items(), key=lambda item: item[0] != focus)
        for name, item in ordered:
            reasons = join_text(', ', [geometry_issue_text(reason) for reason in item['rejection_reasons']]) if item['rejection_reasons'] else tr('Fits tolerances')
            details.append(tr('{model} · Rank {rank}/{required} · {reason}', model=tr(name.capitalize()),
                              rank=item['rank'], required=item['required_rank'], reason=reasons))
            details.append(tr('Condition {cond} · held-out lengths {n} · {validation}', cond=f"{item.get('condition', math.nan):.3g}",
                              n=item.get('cv_n_holdouts', 0), validation=geometry_issue_text(item.get('validation_status', 'insufficient_validation'))))
            if item.get('cv_n_rulers'):
                details.append(tr('Held-out bars {rulers} · angles {angles}',
                                  rulers=item['cv_n_rulers'], angles=len(item.get('cv_angle_predictions', ()))))
            if name != focus:
                continue  # Do not paint evidence red for an unselected simpler model.
            for skipped in (() if only_missing else item.get('cv_skipped_rulers', [])):
                if skipped.get('reason') == 'weak_training_design':
                    text = tr('Without {bar}, the remaining measurements are poorly distributed. Add known lengths at other positions and directions.', bar=skipped['ruler_id'])
                else:
                    text = tr('Removing {bar} also removes its angles. Add constraints on separate bars to reach the required rank of {rank}.',
                              bar=skipped['ruler_id'], rank=item['required_rank'])
                details.append(dict(text=text, severity='warning'))
            if invalid := item.get('cv_invalid_rulers'):
                details.append(dict(text=tr('Cannot predict without {bars}', bars=', '.join(invalid)), severity='warning'))
            elif item.get('cv_invalid_holdouts'):
                details.append(dict(text=tr('Some held-out predictions could not be computed.'), severity='warning'))
            for ruler in item.get('cv_uncertain_rulers', []):
                details.append(dict(text=tr('Without {ruler}, the model prediction is uncertain. This is not evidence of an incorrect bar. Keep it; additional independent evidence improves validation.', ruler=ruler), severity='warning'))
            for row in item.get('cv_length_predictions', []) + item.get('cv_angle_predictions', []):
                if row.get('normalized_error', 0.) > 1. and row.get('prediction_precise', True):
                    details.append(dict(text=tr('Holding out {ruler} exceeded tolerance by a factor of {ratio}.',
                                      ruler=row['held_out_ruler'], ratio=f"{row['normalized_error']:.3g}"), severity='warning'))
            details.extend(self.constraint_details(item))
            if only_missing:
                details.append(tr('Full rank. The measurements determine the model, but do not provide an independent check.'))
            elif name in ('affine', 'homography') and not item['rejection_reasons']:
                if item.get('residual_redundancy') == 0 or item.get('validation_status') == 'insufficient_validation':
                    if item.get('constraint_count') is not None:
                        details.append(dict(text=tr('{count} scalar constraints for {parameters} metric parameters. Constraint count is not an independent sample count.',
                            count=item['constraint_count'], parameters=item['required_rank']), severity='warning'))
                    details.append(dict(text=tr('The model is solvable but not independently validated. Near-zero residuals do not establish accuracy. Keep measured lengths, especially at different depths, or add independent evidence.'), severity='warning'))
                if item.get('condition', 0.) > 50:
                    details.append(dict(text=tr('Weak conditioning: small click changes can substantially change the mapping in the measurement area.'), severity='warning'))
        for comparison in result.get('roi_model_comparisons', []):
            if focus not in (comparison['first'], comparison['second']):
                continue
            other = comparison['second'] if focus == comparison['first'] else comparison['first']
            distance, local = comparison.get('distance_rel'), comparison.get('local_scale_rel')
            tolerance = (result.get('assumptions') or {}).get('model_disagreement_rel', .01)
            if distance is not None and local is not None:
                details.append(dict(text=tr('Compared with {model}: maximum sampled ROI distance difference {distance:.2f}%; local scale difference {local:.2f}%. This is model sensitivity, not physical error.',
                    model=tr(other.capitalize()), distance=100*distance, local=100*local),
                    severity='warning' if max(distance, local) > tolerance else ''))
        details.extend(self.observation_details(result))
        if not candidates:
            details.extend(self.constraint_details(result))
        if self.review_highlights:
            details.append(tr('Fit accepts the stated click uncertainty; this is a measurement-error model, not proof of the physical ground truth.'))
            details.append(tr('Highlighted bars participate in the residual; this does not prove which endpoint or stated angle is wrong. Red: conflict. Yellow: review.'))
        if result.get('max_roi_relative_local_scale_disagreement') is not None:
            details.append(tr('Maximum local scale disagreement: {value}%', value=f"{100*result['max_roi_relative_local_scale_disagreement']:.3g}"))
        return details

    def observation_details(self, result):
        details = []
        for review in result.get('ruler_observation_reviews', []):
            for point in review.get('points', []):
                severity = point.get('severity', 'ok')
                ruler, index = point['ruler_id'], point['point_index']
                finding = tr('{ruler}:P{point}: residual {total:.3f} px; accepted click-error limit {limit:.3f} px. The original click is retained.',
                             ruler=ruler, point=index + 1, total=point['total_px'], limit=point['limit_px'])
                if 'along_px' in point and 'off_line_px' in point:
                    finding = join_text(' ', [finding, tr('Along {along:.3f} px · off-line {off:.3f} px (Scale reference).',
                        along=point['along_px'], off=point['off_line_px'])])
                self.diagnostic_rows.append((f'{ruler}:P{index+1}', (ruler, index), finding))
                if severity not in ('warning', 'error'):
                    continue
                details.append(dict(text=finding, severity=severity))
                self._highlight_ruler(ruler, severity)
                self.review_actions.append((tr('Locate {ruler} point {point} (check evidence)',
                    ruler=ruler, point=index + 1), (ruler, index)))
        return details

    def constraint_details(self, item):
        details = []
        for row in item.get('length_residuals', []):
            if row['predicted_cm'] is None:
                continue
            severity = row.get('severity', 'ok')
            finding = tr('{ruler} interval {interval}: {expected:.4g} → {predicted:.4g} cm; residual {error:+.4g} cm; accepted limit {limit:.4g} cm.',
                ruler=row['line'], interval=row['segment']+1, expected=row['expected_cm'], predicted=row['predicted_cm'],
                error=row['error_cm'], limit=row.get('limit_cm') or math.nan)
            if row.get('relative_error') is not None:
                finding = join_text(' ', [finding, tr('Relative residual {residual:+.2%}.', residual=row['relative_error'])])
            self.diagnostic_rows.append((f"{row['line']}:P{row['segment']+1}–P{row['segment']+2}",
                                         (row['line'], row['segment'], 'interval'), finding))
            details.append(dict(text=join_text(' · ', [self.diagnostic_rows[-1][0], finding]), severity=severity))
            if row.get('review_basis') == 'shared_primary_tick_budget':
                details.append(dict(text=tr('The ordinary interval limit is {base:.4g} cm. This conditional candidate uses the same two reviewed tick uncertainties, with limit {limit:.4g} cm.',
                    base=row['base_limit_cm'], limit=row['limit_cm']), severity='warning'))
            if severity in ('error', 'warning'):
                self._highlight_ruler(row['line'], severity)
                self.review_actions.append((tr('Edit {ruler} interval {interval}', ruler=row['line'], interval=row['segment']+1),
                                            (row['line'], row['segment'], 'interval')))
        for row in item.get('angle_residuals', []):
            if row['predicted_deg'] is None:
                continue
            severity = row.get('severity', 'ok')
            finding = tr('{first} ∠ {second}: {expected:.4g}° → {predicted:.4g}°; residual {error:+.4g}°; accepted limit {limit:.4g}°.',
                first=row['line_a'], second=row['line_b'], expected=row['expected_deg'], predicted=row['predicted_deg'],
                error=row['error_deg'], limit=row.get('limit_deg') or math.nan)
            self.diagnostic_rows.append((f"{row['line_a']} ∠ {row['line_b']}", (row['line_a'], row['line_b'], 'angle'), finding))
            details.append(dict(text=finding, severity=severity))
            if severity in ('error', 'warning'):
                for ruler in (row['line_a'], row['line_b']):
                    self._highlight_ruler(ruler, severity)
                self.review_actions.append((tr('Inspect angle {first} ∠ {second}', first=row['line_a'], second=row['line_b']),
                                            (row['line_a'], row['line_b'], 'angle')))
        return details

    def _highlight_ruler(self, ruler, severity):
        if self.review_highlights.get(ruler) != 'error':
            self.review_highlights[ruler] = severity

    def preview_summary(self, ready):
        if not ready:
            return tr('Diagnostic candidate is shown on the main canvas when mathematically drawable. It cannot be applied until the listed issues are resolved.')
        rows = self.session.working_df
        if rows.empty:
            return tr('Preview is shown on the main canvas only. Apply selection commits a new geometry revision and may change research coordinates.')
        frames = np.sort(rows['frame'].dropna().unique())
        centers = frames[np.linspace(0, len(frames) - 1, min(4, len(frames)), dtype=int)]
        chosen = (centers[:, None] + np.array([-1, 0, 1])).ravel()
        subset = rows.loc[rows['frame'].isin(chosen)].groupby('frame', sort=True).head(12)
        w = self.reviewer
        camera = w.compact_camera_state()
        metadata = dict(self.session.metadata, info_points=w.compact_session_metadata())
        try:
            # Solving belongs to this Reviewer preview, not the analysis mapper.
            # Cache the frozen result while only Scale parameters are edited.
            nframes = max(1, int(self.session.max_frame), int(frames.max()))
            cache = getattr(self, '_camera_result_cache', {})
            def saved_result(payload):
                key = (camera_geometry_fingerprint(payload), nframes)
                if key not in cache:
                    cache.clear()
                    cache[key] = freeze_camera_solution(payload, nframes)
                self._camera_result_cache = cache
                return cache[key]
            original_camera = saved_result(camera)
            proposed_camera = saved_result(self.preview['camera']) if self.preview['camera'] is not None else original_camera
            old, old_contract = registered_annotation_rows(subset, dict(metadata,
                scale_calibration=w.compact_scale_calibration(), camera_anchor_keyframes=original_camera), scale_mode='saved')
            updated, contract = registered_annotation_rows(subset, dict(metadata,
                scale_calibration=calibration_to_json_value(self.preview['calibration']),
                camera_anchor_keyframes=proposed_camera), scale_mode='saved')
            before = np.column_stack([old['registered_x_cm'], old['registered_y_cm']])
            after = np.column_stack([updated['registered_x_cm'], updated['registered_y_cm']])
            valid = (old['metric_status'] == 'valid') & (updated['metric_status'] == 'valid')
            distances, speeds = [], []
            frame_ids = subset['frame'].to_numpy()
            for frame in np.unique(frame_ids):
                block = np.flatnonzero((frame_ids == frame) & valid)
                i, j = np.triu_indices(len(block), 1)
                if len(i):
                    dist = [np.linalg.norm(xy[block[i]] - xy[block[j]], axis=1) for xy in (before, after)]
                    distances.extend(np.abs(dist[1] - dist[0]))
            if all(value['timeline']['rate_verified'] for value in (old_contract, contract)):
                identities = ['class', 'track_id'] if 'class' in subset else ['track_id']
                for positions in subset.groupby(identities, sort=False).indices.values():
                    block = positions[valid[positions]]
                    block = block[np.argsort(frame_ids[block], kind='stable')]
                    t0, t1 = (np.diff(value['geometry_time_us'][block]) / 1e6 for value in (old, updated))
                    steps = (np.diff(frame_ids[block]) == 1) & (t0 > 0) & (t1 > 0)
                    speeds.extend(np.abs(np.linalg.norm(np.diff(after[block], axis=0)[steps], axis=1) / t1[steps]
                                         - np.linalg.norm(np.diff(before[block], axis=0)[steps], axis=1) / t0[steps]))

            def maximum(values):
                return f'{max(values):.4g}' if len(values) else '—'

            shifts = np.linalg.norm(after[valid] - before[valid], axis=1)
            labels = {
                'valid': 'Valid',
                'valid_pixel': 'Pixel coordinates',
                'valid_1d': 'Valid along ruler',
                'extrapolated': 'Outside measurement area',
                'outside_ruler_support': 'Outside ruler range',
                'invalid_source_point': 'Invalid source point',
                'unregistered_origin': 'Origin unavailable',
                'camera_unregistered': 'Camera registration unavailable',
                'invalid_scale_projection': 'Scale projection unavailable',
            }
            counts = [join_text(', ', [tr('{status} {count}', status=tr(labels.get(status, status)), count=n)
                      for status, n in item['qc'].items()]) for item in (old_contract, contract)]
            return tr('Sample of {count} rows · Active {before} → Preview {after}. Maximum changes for valid pairs · Position {position} cm ({points}), distance {distance} cm ({pairs}), speed {speed} cm/s ({steps}).',
                      count=len(subset), before=counts[0], after=counts[1], position=maximum(shifts), points=len(shifts),
                      distance=maximum(distances), pairs=len(distances), speed=maximum(speeds), steps=len(speeds))
        except (TypeError, ValueError, KeyError, ArithmeticError):
            return tr('Preview only. Apply selection can change research coordinates.')

    def apply_choice(self):
        if not self.owns_project():
            return False
        if self.uses_scale_draft():
            return self.reviewer.apply_scale_edit()
        if self.signature != self.evidence_key():
            self.recalculate()
            return False
        if self.preview is None or not self.preview['ready']:
            return False
        w = self.reviewer
        preview, signature = self.preview, self.signature
        if self.review_mode() in SCALE_MODE_KEYS:
            reasons = preview.get('conditional_reasons', ())
            if reasons:
                from PySide6.QtWidgets import QMessageBox
                answer = QMessageBox.question(self, tr('Apply conditional Scale?'),
                    join_text('\n', [geometry_issue_text(reason) for reason in reasons]),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return False
        if not self.owns_project() or self.preview is not preview or signature != self.evidence_key():
            return False
        if self.review_mode() in SCALE_MODE_KEYS and not w.confirm_scale_axes(preview.get('calibration')):
            return False
        if (not self.owns_project() or self.preview is not preview
                or self.signature != signature or signature != self.evidence_key()):
            return False
        if w.commit_geometry_selection(preview, self.report):
            self.accept()
            return True
        return False

    def clear_preview(self, result):
        self.pending.stop()
        self.watch.stop()
        w = self.reviewer
        w.canvas.removeEventFilter(self)
        self.pick_band.deleteLater()
        if getattr(w, '_geometry_review_dialog', None) is self:
            w._geometry_review_dialog = None
            if w.session is self.session and self.document == getattr(w, '_document_load_generation', 0) and not w._closing:
                w.refresh_geometry_review_preview()
