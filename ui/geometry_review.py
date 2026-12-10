"""Non-modal Scale and migration review. Candidate geometry is kept outside the session."""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QRect, QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QRubberBand, QVBoxLayout

from app.i18n import join_text, tr
from ui.geometry_diagnostics import diagnostic_html, geometry_issue_text
from ui.scale_review_state import SCALE_MODE_KEYS, saved_scale_mode, saved_ruler_highlights
from core.annotation_geometry import registered_annotation_rows
from core.camera_geometry import camera_geometry_fingerprint, saved_camera_motion
from core.camera_solution import freeze_camera_solution
from core.scale_calibration import (RulerAngleConflict, RulerIntervalError, RulerLengthConflict, RulerObservationError, RulerPointError,
                                    calibration_to_json_value, normalize_calibration)
from ui.widgets import QCheckBox, QComboBox, QDialog, QLabel, QLineEdit, QPushButton, QTextEdit


class GeometryReviewDialog(QDialog):
    def __init__(self, window, mode, report=None):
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
        self.owns_scale_edit = False
        self.pick_band = QRubberBand(QRubberBand.Shape.Rectangle, window.canvas)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle(tr('Geometry revision' if report is not None else 'Review Scale'))
        self.resize(660, 0)
        self._controls_height = None
        body = QVBoxLayout(self)

        self.status = QLabel()
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        self.preview_hint = QLabel(tr('A valid candidate is previewed on the main canvas. This window is for choosing a model and reviewing diagnostics; previewing does not change the saved calibration.'))
        self.preview_hint.setWordWrap(True)
        body.addWidget(self.preview_hint)
        legend = QLabel(tr('Ruler IDs: normal colours identify bars; yellow = review; red = conflict or missing evidence; grey × = excluded.'))
        legend.setWordWrap(True)
        body.addWidget(legend)
        modes = QHBoxLayout()
        body.addLayout(modes)
        self.model = QComboBox(self)
        choices = [('saved', 'Active geometry'), ('auto', 'Auto'), ('uniform', 'Uniform'),
                   ('ruler_1d', 'Ruler 1D'), ('restricted', 'Ruler-based 2D'), ('affine', 'Affine'),
                   ('homography', 'Homography'), ('local_field', 'Local field')]
        if report is not None and report.get('activated'):
            choices += [('previous', 'Original geometry')]
        camera = None if not report else report.get('camera_candidate') or (report.get('candidate') or {}).get('camera_anchor_keyframes')
        if camera and camera != window.compact_camera_state():
            choices += [('camera', 'Reviewed Camera')]
        for key, label in choices:
            self.model.addItem(tr(label), key)
        modes.addWidget(self.model, 1)
        self.edit_evidence = QPushButton(tr('Edit rulers'), self)
        self.edit_evidence.clicked.connect(self.open_rulers)
        modes.addWidget(self.edit_evidence)
        self.reset_preview = QPushButton(tr('Revert preview'), self)
        self.reset_preview.clicked.connect(lambda: self.select_model('saved'))
        modes.addWidget(self.reset_preview)

        self.advanced = QCheckBox(tr('Show advanced settings and diagnostics'))
        body.addWidget(self.advanced)
        self.advanced.toggled.connect(self.advanced_changed)
        self.form = QFormLayout()
        body.addLayout(self.form)
        self.inputs = {}
        fields = window.scale_review_fields()
        for key, label, value in fields:
            if key == 'direction':
                field = QComboBox(self)
                field.addItems([tr('First to last tick'), tr('Last to first tick')])
                field.setCurrentIndex(value)
                field.currentIndexChanged.connect(self.schedule)
            else:
                field = QLineEdit(str(value), self)
                field.textChanged.connect(self.schedule)
            self.form.addRow(QLabel(tr(label)), field)
            self.inputs[key] = field
        self.extents = QComboBox(self)
        for key, label in [('manual', 'Set measurement area'), ('view', 'Current view'), ('coverage', 'Video coverage'),
                           ('canvas', 'Expanded canvas'), ('draw', 'Draw area')]:
            self.extents.addItem(tr(label), key)
        self.extents.activated.connect(self.select_extent)
        self.form.addRow(self.extents)
        self.cross_axis_assumption = QCheckBox(tr('Equal cross scale at first tick'))
        self.cross_axis_assumption.setChecked(window.scale_ruler_assumption_default())
        self.cross_axis_assumption.setToolTip(tr('Assume that the perpendicular scale at the first tick equals the along-ruler scale there.'))
        self.cross_axis_assumption.stateChanged.connect(self.mode_changed)
        self.form.addRow(self.cross_axis_assumption)
        self.locate = QComboBox(self)
        self.locate.activated.connect(self.locate_ruler)
        self.form.addRow(self.locate)

        self.diagnostics = QTextEdit()
        self.diagnostics.setReadOnly(True)
        self.diagnostics.setMinimumHeight(125)
        body.addWidget(self.diagnostics, 1)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        body.addWidget(self.summary)
        footer = QHBoxLayout()
        body.addLayout(footer)
        self.preview_button = QPushButton(tr('Recalculate'), self)
        self.preview_button.clicked.connect(self.recalculate)
        self.confirm_button = QPushButton(tr('Apply selection'), self)
        self.confirm_button.clicked.connect(self.apply_choice)
        self.cancel_button = QPushButton(tr('Keep original' if report is not None and not report.get('activated') else 'Cancel'), self)
        self.cancel_button.clicked.connect(self.keep_current)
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
        self.model.currentIndexChanged.connect(self.mode_changed)
        self.finished.connect(self.clear_preview)
        window.canvas.installEventFilter(self)
        self.select_model(mode)
        self.fit_controls()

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

    def select_model(self, key):
        index = self.model.findData(key)
        if index < 0:
            return
        if index == self.model.currentIndex():
            self.mode_changed()
        else:
            self.model.setCurrentIndex(index)

    def mode_changed(self):
        mode = self.model.currentData()
        if mode in SCALE_MODE_KEYS:
            self.last_candidate_mode = mode
            w = self.reviewer
            if w.scale_edit_active and self.owns_project():
                with QSignalBlocker(w.scale_model_combo):
                    w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData(mode))
                w._scale_reviewed_calibration = None
        self.set_field_visibility(self.solve_mode())
        self.schedule()

    def solve_mode(self):
        mode = self.model.currentData()
        return self.reviewer.automatic_scale_review_mode(self.settings()) if mode == 'auto' else mode

    def set_field_visibility(self, key):
        # Keep single-ruler controls available even when incomplete evidence has
        # no recommendation yet. Never hide a field needed to repair a failure.
        evidence, _ = self.reviewer.scale_review_observations()
        directional_auto = self.model.currentData() == 'auto' and (len(evidence) == 1 or key in ('restricted', 'uniform'))
        planar = key in ('auto', 'uniform', 'affine', 'homography') and not directional_auto
        ruler = key in ('ruler_1d', 'restricted') or directional_auto
        advanced = self.advanced.isChecked()
        use_assumption = self.cross_axis_assumption.isChecked()
        for name, field in self.inputs.items():
            manual_cross = name in ('angle', 'scale', 'reference', 'basis') and (key == 'restricted' or directional_auto) and not use_assumption
            visible = (advanced and (name == 'roi' and key in ('auto', 'uniform', 'affine', 'homography', 'restricted', 'local_field')
                       or name in ('direction', 'sigma') and (ruler or len(evidence) == 1 and key == 'uniform')
                       or name in ('click_sigma_px', 'length_rel_tol', 'angle_deg_tol', 'model_disagreement_rel') and planar)
                       or manual_cross)
            self.form.setRowVisible(field, visible)
        self.form.setRowVisible(self.extents, self.form.isRowVisible(self.inputs['roi']))
        self.form.setRowVisible(self.cross_axis_assumption, key == 'restricted' or directional_auto)

    def advanced_changed(self, *_):
        self.set_field_visibility(self.solve_mode())
        self.diagnostics.setVisible(self.advanced.isChecked() or self.preview is None or not self.preview.get('ready')
                                    or bool(self.review_highlights) or getattr(self, '_global_review_warning', False))
        self.fit_controls()

    def settings(self):
        values = {name: (field.currentIndex() if isinstance(field, QComboBox) else field.text())
                  for name, field in self.inputs.items()}
        values['cross_axis_equal_first_tick'] = self.cross_axis_assumption.isChecked()
        return values

    def evidence_key(self):
        return self.reviewer.geometry_review_key(), self.model.currentData(), tuple(self.settings().items())

    def schedule(self, *_):
        if hasattr(self, 'pending'):
            key = self.evidence_key()
            if self.pending.isActive() and getattr(self, '_scheduled_key', None) == key:
                return  # video repaint must not postpone a pending review forever
            self._scheduled_key = key
            self.confirm_button.setEnabled(False)
            self.status.setText(tr('Updating review; the active geometry remains in use until a new candidate is ready.'))
            self.pending.start(180)  # debounce typing, dragging and evidence edits

    def watch_evidence(self):
        if not self.owns_project():
            self.reject()
        elif not self.pending.isActive() and self.signature != self.evidence_key():
            self.schedule()

    def open_rulers(self):
        if not self.owns_project():
            return
        w = self.reviewer
        if self.model.currentData() not in SCALE_MODE_KEYS:
            self.select_model(getattr(self, 'last_candidate_mode', saved_scale_mode(w.current_committed_scale_calibration())))
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.scale_tab_widget)
        if not w.scale_edit_active:
            w.begin_scale_edit()
            self.owns_scale_edit = True
        self.schedule()

    def locate_ruler(self, index):
        if index <= 0:
            return
        identity = self.locate.itemData(index)
        self.locate.setCurrentIndex(0)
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
                w.show_frame(int(bar.get('placement_frame') or bar.get('reference_frame') or w.current_frame))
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
                frame = (observed.get('source_observation_frame') or observed.get('frame')
                         or line.get('placement_frame') or line.get('reference_frame') or w.current_frame)
                w.show_frame(int(frame))
                w.refresh_scale_bar_overlay(interactive=True)
                if interval and int(point_index) + 1 < len(line['points']):
                    mid = np.mean(line['points'][int(point_index):int(point_index) + 2], axis=0)
                    display = w.scale_space_point_to_display(*mid, space=w.scale_pending_space,
                        frame_id=int(frame), reference_frame=line.get('reference_frame'))
                    if display is not None:
                        w.open_scale_segment_editor(i, int(point_index), *display)
                break

    def select_extent(self, index):
        mode = self.extents.itemData(index)
        self.extents.setCurrentIndex(0)
        if mode == 'draw':
            self.start_point = QPoint()
            self.pick_band.hide()
            self.summary.setText(tr('Drag a rectangle on the video. Press Esc to stop drawing.'))
        elif mode != 'manual':
            self.set_extent(mode)

    def set_extent(self, mode, rect=None):
        try:
            bounds = self.reviewer.scale_review_extent(mode, rect)
            self.inputs['roi'].setText(', '.join(f'{v:.8g}' for v in bounds))
        except ValueError as exc:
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

    def recalculate(self):
        self.pending.stop()
        if not self.owns_project():
            return
        w = self.reviewer
        if getattr(w, '_scale_drag_active', False):
            self.schedule()
            return
        self.signature = self.evidence_key()
        self.preview = None
        mode = self.model.currentData()
        solve_mode = self.solve_mode()
        self.set_field_visibility(solve_mode)
        active = w.current_committed_scale_calibration()
        details, proposed, camera = [], None, None
        self.review_highlights, self.review_actions = {}, []
        failed_ruler_point = None
        missing_intervals = []
        ready = False
        if mode == 'saved':
            self.review_highlights = saved_ruler_highlights(active)
            if self.report:
                issues = self.report.get('issues', [])
                camera_issues = self.report.get('camera_review_issues', [])
                details = [dict(text=geometry_issue_text(code), severity='warning') for code in issues]
                if camera_issues:
                    details.append(tr('Optional Camera revision — the current Camera is retained:'))
                    details.extend(dict(text=geometry_issue_text(code), severity='warning') for code in camera_issues)
                if issues or camera_issues:
                    details.append(tr('Scale and Camera can be reviewed separately. Choosing a Scale model keeps the currently saved Camera.'))
        else:
            try:
                if mode == 'previous':
                    proposal = self.report['previous']
                    proposed = normalize_calibration(proposal.get('scale_calibration'))
                    camera = proposal.get('camera_anchor_keyframes') or {}
                    ready = True
                elif mode == 'camera':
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
                    proposed, result = w.solve_scale_review(mode, self.settings())
                    if error := result.get('ruler_observation_error'):
                        raise RulerObservationError(error['ruler_id'], error['point_index'],
                                                    error['along_px'], error['off_line_px'], error['limit_px'])
                    ready = proposed is not None
                    if ready and mode == 'auto':
                        details.append(tr('Auto recommends: {model}', model=w.scale_model_name(proposed)))
                    details.extend(self.fit_details(result))
                if proposed is not None or camera is not None or mode == 'previous':
                    self.preview = dict(calibration=proposed, camera=camera, ready=ready)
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
                    details.append(tr('{ruler} point {point} · total {total:.3f} px · along {along:.3f} px · off-line {off_line:.3f} px · accepted click-error limit {limit:.3f} px',
                                      ruler=exc.ruler_id, point=exc.point_index + 1, total=exc.total_px,
                                      along=exc.along_px, off_line=exc.off_line_px, limit=exc.limit_px))
                else:
                    details.append(geometry_issue_text(str(exc)))
                if details:
                    details[-1] = dict(text=details[-1], severity='error')
                ready = False
                self.preview = None
        evidence, _ = w.scale_review_observations()
        if self.preview is not None and isinstance(proposed, dict):
            if proposed.get('primary_ruler_id'):
                details.append(tr('Reference ruler: {ruler}', ruler=proposed['primary_ruler_id']))
            if proposed.get('cross_scale_basis') and proposed.get('type') != 'uniform':
                details.append(tr('Cross-axis assumption: {basis}', basis=proposed['cross_scale_basis']))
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
            self.locate.addItem(tr('Locate ruler/point'), None)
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
        self.locate.setVisible(bool(bars) or bool(missing_intervals) or failed_ruler_point is not None)
        details.append(tr('Rulers in fit: {ids}', ids=', '.join(bar['id'] for bar in evidence) or '—'))
        self.diagnostics.setHtml(diagnostic_html(details))
        # Failed candidates always expose diagnostics and relevant input fields;
        # a successful default workflow remains compact.
        if not ready and mode not in ('saved', 'previous', 'camera'):
            with QSignalBlocker(self.advanced):
                self.advanced.setChecked(True)
            self.set_field_visibility(solve_mode)
        self._global_review_warning = any(isinstance(entry, dict) and entry.get('severity') in ('warning', 'error') for entry in details)
        self.diagnostics.setVisible(self.advanced.isChecked() or not ready or bool(self.review_highlights) or self._global_review_warning)
        saved = w.scale_model_name(active)
        candidate = w.scale_model_name(proposed) if self.preview else tr('Active geometry shown')
        self.status.setText(tr('Active: {active} · Main canvas preview: {candidate}', active=saved, candidate=candidate))
        if self.preview is not None:
            summary = self.preview_summary(ready)
            if isinstance(proposed, dict) and proposed.get('cross_scale_assumption') == 'equal_at_first_tick':
                summary = join_text('\n', [summary, tr('Assume equal along-ruler and perpendicular scales at the first tick.')])
            elif isinstance(proposed, dict) and proposed.get('type') == 'uniform' and proposed.get('cross_scale_assumption'):
                summary = join_text('\n', [summary, tr('Uniform assumes equal scale in both directions across the measurement area.')])
            self.summary.setText(summary)
        elif mode == 'saved':
            self.summary.setText(tr('Choose a model to preview it on the main canvas.'))
        else:
            self.summary.setText(tr('No candidate preview. The main canvas shows the active geometry. Correct the evidence or select another model.'))
        self.confirm_button.setEnabled(ready)
        self.fit_controls()
        w.refresh_geometry_review_preview()

    def fit_details(self, result):
        status = result['status']
        details = [dict(text=geometry_issue_text(status), severity='warning' if 'conditional' in status or 'ambiguous' in status else '')]
        candidates = result.get('candidates', {})
        focus = result.get('selected_model') or result.get('requested_model') or self.model.currentData()
        if focus not in candidates and candidates:
            focus = next((name for name in ('homography', 'affine', 'uniform')
                          if name in candidates and candidates[name].get('rank') == candidates[name].get('required_rank')), next(iter(candidates)))
        ordered = sorted(candidates.items(), key=lambda item: item[0] != focus)
        for name, item in ordered:
            reasons = join_text(', ', [geometry_issue_text(reason) for reason in item['rejection_reasons']]) if item['rejection_reasons'] else tr('Fits tolerances')
            details.append(tr('{model} · Rank {rank}/{required} · {reason}', model=tr(name.capitalize()),
                              rank=item['rank'], required=item['required_rank'], reason=reasons))
            details.append(tr('Condition {cond} · held-out lengths {n} · {validation}', cond=f"{item.get('condition', math.nan):.3g}",
                              n=item.get('cv_n_holdouts', 0), validation=geometry_issue_text(item.get('validation_status', 'insufficient_validation'))))
            if item.get('cv_n_rulers'):
                details.append(tr('Held-out rulers {rulers} · angles {angles}',
                                  rulers=item['cv_n_rulers'], angles=len(item.get('cv_angle_predictions', ()))))
            if name != focus:
                continue  # Do not paint evidence red for an unselected simpler model.
            for ruler in item.get('cv_uncertain_rulers', []):
                details.append(dict(text=tr('Holding out {ruler} makes the prediction unstable. Keep this ruler and add independent evidence before automatic migration.', ruler=ruler), severity='warning'))
                self._highlight_ruler(ruler, 'warning')
            for row in item.get('cv_length_predictions', []) + item.get('cv_angle_predictions', []):
                if row.get('normalized_error', 0.) > 1.:
                    details.append(dict(text=tr('Holding out {ruler} exceeded tolerance by a factor of {ratio}.',
                                      ruler=row['held_out_ruler'], ratio=f"{row['normalized_error']:.3g}"), severity='warning'))
            details.extend(self.constraint_details(item))
            if name in ('affine', 'homography') and not item['rejection_reasons']:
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
            details.append(tr('Highlighted rulers participate in the residual; this does not prove which endpoint or stated angle is wrong. Red: conflict. Amber: review.'))
        if result.get('max_roi_relative_local_scale_disagreement') is not None:
            details.append(tr('Maximum local scale disagreement: {value}%', value=f"{100*result['max_roi_relative_local_scale_disagreement']:.3g}"))
        return details

    def observation_details(self, result):
        details = []
        for review in result.get('ruler_observation_reviews', []):
            for point in review.get('points', []):
                severity = point.get('severity', 'ok')
                if severity not in ('warning', 'error'):
                    continue
                ruler, index = point['ruler_id'], point['point_index']
                details.append(dict(text=tr('{ruler} point {point}: residual {total:.3f} px; accepted click-error limit {limit:.3f} px. The original click is retained.',
                    ruler=ruler, point=index + 1, total=point['total_px'], limit=point['limit_px']), severity=severity))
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
            details.append(dict(text=tr('{ruler} interval {interval}: {expected:.4g} → {predicted:.4g} cm; residual {error:+.4g} cm; accepted limit {limit:.4g} cm.',
                ruler=row['line'], interval=row['segment']+1, expected=row['expected_cm'], predicted=row['predicted_cm'],
                error=row['error_cm'], limit=row.get('limit_cm', math.nan)), severity=severity))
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
            details.append(dict(text=tr('{first} ∠ {second}: {expected:.4g}° → {predicted:.4g}°; residual {error:+.4g}°; accepted limit {limit:.4g}°.',
                first=row['line_a'], second=row['line_b'], expected=row['expected_deg'], predicted=row['predicted_deg'],
                error=row['error_deg'], limit=row.get('limit_deg', math.nan)), severity=severity))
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
        if self.signature != self.evidence_key():
            self.recalculate()
            return False
        if self.preview is None or not self.preview['ready']:
            return False
        w = self.reviewer
        if w.commit_geometry_selection(self.preview, self.report, restore=self.model.currentData() == 'previous'):
            self.accept()
            return True
        return False

    def keep_current(self):
        if self.report is not None and self.owns_project() and not self.report.get('activated'):
            self.reviewer.remember_geometry_review_later()
        self.reject()

    def clear_preview(self, result):
        self.pending.stop()
        self.watch.stop()
        w = self.reviewer
        w.canvas.removeEventFilter(self)
        self.pick_band.deleteLater()
        if getattr(w, '_geometry_review_dialog', None) is self:
            w._geometry_review_dialog = None
            if w.session is self.session and self.document == getattr(w, '_document_load_generation', 0) and not w._closing:
                if self.owns_scale_edit and result == QDialog.DialogCode.Rejected:
                    w.cancel_scale_edit()
                w.refresh_geometry_review_preview()
