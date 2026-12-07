"""Non-modal Scale and migration review. Candidate geometry is kept outside the session."""
from __future__ import annotations

import math

import numpy as np
from PySide6.QtCore import QEvent, QPoint, QRect, QSignalBlocker, QTimer, Qt
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QPlainTextEdit, QRubberBand, QVBoxLayout

from app.i18n import tr
from core.annotation_geometry import registered_annotation_rows
from core.camera_geometry import camera_geometry_fingerprint, saved_camera_motion
from core.scale_calibration import calibration_to_json_value, normalize_calibration
from ui.widgets import QComboBox, QDialog, QLabel, QLineEdit, QPushButton


class GeometryReviewDialog(QDialog):
    def __init__(self, window, mode, report=None):
        super().__init__(window)
        self.reviewer = window
        self.session = window.session
        self.document = getattr(window, '_document_load_generation', 0)
        self.report = report
        self.preview = None
        self.signature = None
        self.start_point = None
        self.owns_scale_edit = False
        self.pick_band = QRubberBand(QRubberBand.Shape.Rectangle, window.canvas)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setWindowTitle(tr('Geometry revision' if report is not None else 'Review Scale'))
        self.resize(660, 580)
        body = QVBoxLayout(self)

        self.status = QLabel()
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        modes = QHBoxLayout()
        body.addLayout(modes)
        self.model = QComboBox(self)
        choices = [('saved', 'Active geometry'), ('auto', '2D fit · Auto'), ('uniform', 'Uniform'),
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
        self.ruler_preset = QPushButton(tr('Use first-tick estimate'), self)
        self.ruler_preset.clicked.connect(self.use_ruler_preset)
        self.form.addRow(self.ruler_preset)
        self.locate = QComboBox(self)
        self.locate.activated.connect(self.locate_ruler)
        self.form.addRow(self.locate)

        self.diagnostics = QPlainTextEdit()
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

    def owns_project(self):
        w = self.reviewer
        return (w.session is self.session and self.document == getattr(w, '_document_load_generation', 0)
                and not w._closing and getattr(w, '_geometry_review_dialog', None) is self)

    def select_model(self, key):
        self.model.setCurrentIndex(max(0, self.model.findData(key)))
        self.mode_changed()

    def mode_changed(self):
        key = self.model.currentData()
        planar = key in ('auto', 'uniform', 'affine', 'homography')
        for name, field in self.inputs.items():
            visible = (name == 'roi' and key in ('auto', 'uniform', 'affine', 'homography', 'restricted', 'local_field')
                       or name in ('direction', 'sigma') and key in ('ruler_1d', 'restricted')
                       or name in ('angle', 'scale', 'reference', 'basis') and key == 'restricted'
                       or name in ('click_sigma_px', 'length_rel_tol', 'angle_deg_tol', 'model_disagreement_rel') and planar)
            self.form.setRowVisible(field, visible)
        self.form.setRowVisible(self.extents, self.inputs['roi'].isVisibleTo(self))
        self.form.setRowVisible(self.ruler_preset, key == 'restricted')
        self.schedule()

    def settings(self):
        return {name: (field.currentIndex() if isinstance(field, QComboBox) else field.text())
                for name, field in self.inputs.items()}

    def evidence_key(self):
        return self.reviewer.geometry_review_key(), self.model.currentData(), tuple(self.settings().items())

    def schedule(self, *_):
        if hasattr(self, 'pending'):
            self.confirm_button.setEnabled(False)
            self.pending.start(180)

    def watch_evidence(self):
        if not self.owns_project():
            self.reject()
        elif not self.pending.isActive() and self.signature != self.evidence_key():
            self.schedule()

    def open_rulers(self):
        if not self.owns_project():
            return
        w = self.reviewer
        if self.model.currentData() in ('previous', 'camera'):
            self.select_model('saved')
            self.recalculate()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.scale_tab_widget)
        if not w.scale_edit_active:
            w.begin_scale_edit()
            self.owns_scale_edit = True

    def use_ruler_preset(self):
        try:
            fields = self.reviewer.scale_ruler_preset(float(self.inputs['sigma'].text()))
        except (ValueError, ArithmeticError) as exc:
            self.diagnostics.setPlainText(tr(str(exc)))
            return
        for name, value in fields.items():
            self.inputs[name].setText(str(value))

    def locate_ruler(self, index):
        identity = self.locate.itemData(index)
        self.locate.setCurrentIndex(0)
        if identity is None or not self.owns_project():
            return
        self.open_rulers()
        w = self.reviewer
        for i, line in enumerate(w.scale_pending_bars):
            if line['id'] == identity:
                w.scale_selected_lines = [i]
                w.scale_selected_point = None
                w.show_frame(int(line.get('placement_frame') or line.get('reference_frame') or w.current_frame))
                w.refresh_scale_bar_overlay()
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
        self.signature = self.evidence_key()
        self.preview = None
        mode = self.model.currentData()
        active = w.current_committed_scale_calibration()
        details, proposed, camera = [], None, None
        ready = False
        if mode == 'saved':
            if self.report:
                issues = self.report.get('issues', []) + self.report.get('camera_review_issues', [])
                details = [str(tr(code)) for code in issues]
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
                        counts = ', '.join(f'{tr(status)} {count}' for status, count in coverage['candidate'].items())
                        details.append(tr('Preview Camera status: {counts}', counts=counts))
                    if not ready:
                        details.append(tr('Camera can be previewed. Re-register the rulers from their source observations before applying.'))
                else:
                    proposed, result = w.solve_scale_review(mode, self.settings())
                    ready = proposed is not None
                    details.extend(self.fit_details(result))
                    if not ready and mode in ('affine', 'homography', 'uniform'):
                        candidate = result.get('candidates', {}).get(mode, {})
                        if candidate.get('domain_valid'):
                            matrix = candidate['matrix_px_to_cm']
                            proposed = normalize_calibration(dict(type=mode, matrix_px_to_cm=matrix, lines=[],
                                mean=1. / np.linalg.norm(np.asarray(matrix)[:2, 0]),
                                measurement_roi_px=result.get('measurement_roi_px')))
                if proposed is not None or camera is not None or mode == 'previous':
                    self.preview = dict(calibration=proposed, camera=camera, ready=ready)
                    if camera is not None:
                        motion = saved_camera_motion(camera)
                        motion.key = ('geometry-review', camera_geometry_fingerprint(camera))
                        self.preview['motion'] = motion
            except (TypeError, ValueError, ArithmeticError, np.linalg.LinAlgError) as exc:
                details.append(tr(str(exc)))
                ready = False
                self.preview = None
        evidence, _ = w.scale_review_observations()
        if self.preview is not None and isinstance(proposed, dict):
            if mode == 'restricted':
                details.append(tr('Cross-axis assumption: {basis}', basis=proposed['cross_scale_basis']))
            elif mode == 'uniform' and len(evidence) == 1:
                details.append(tr('Uniform assumes equal scale in both directions across the measurement area.'))
        ids = {bar['id'] for bar in evidence}
        bars = w.scale_pending_bars if w.scale_edit_active else evidence + (
            active.get('excluded_lines', []) if isinstance(active, dict) else [])
        with QSignalBlocker(self.locate):
            self.locate.clear()
            self.locate.addItem(tr('Locate ruler'), None)
            for bar in bars:
                key = bar['id']
                self.locate.addItem(key if key in ids else tr('{ruler} (excluded)', ruler=key), key)
        self.locate.setVisible(bool(bars))
        details.append(tr('Rulers in fit: {ids}', ids=', '.join(bar['id'] for bar in evidence) or '—'))
        self.diagnostics.setPlainText('\n'.join(str(line) for line in details))
        saved = w.scale_model_name(active)
        candidate = w.scale_model_name(proposed) if self.preview else tr('Active geometry')
        self.status.setText(tr('Active: {active} · Preview: {candidate}', active=saved, candidate=candidate))
        if self.preview is not None:
            self.summary.setText(self.preview_summary(ready))
        else:
            self.summary.setText(tr('Preview a model, then apply to change the active geometry.'))
        self.confirm_button.setEnabled(ready)
        w.refresh_geometry_review_preview()

    def fit_details(self, result):
        details = [tr(result['status'])]
        for name, item in result.get('candidates', {}).items():
            reasons = ', '.join(str(tr(reason)) for reason in item['rejection_reasons']) or str(tr('Fits tolerances'))
            details.append(tr('{model} · Rank {rank}/{required} · {reason}', model=tr(name.capitalize()),
                              rank=item['rank'], required=item['required_rank'], reason=reasons))
            details.append(tr('Condition {cond} · held-out lengths {n} · {validation}', cond=f"{item.get('condition', math.nan):.3g}",
                              n=item.get('cv_n_holdouts', 0), validation=tr(item.get('validation_status', 'insufficient_validation'))))
            for row in item.get('length_residuals', []):
                if row['predicted_cm'] is not None:
                    details.append(f"  {row['line']} / {row['segment'] + 1}: {row['expected_cm']:.4g} → {row['predicted_cm']:.4g} cm ({row['error_cm']:+.3g})")
            for row in item.get('angle_residuals', []):
                if row['predicted_deg'] is not None:
                    details.append(f"  {row['line_a']} ∠ {row['line_b']}: {row['expected_deg']:.4g}° → {row['predicted_deg']:.4g}° ({row['error_deg']:+.3g}°)")
        if result.get('max_roi_relative_local_scale_disagreement') is not None:
            details.append(tr('Maximum local scale disagreement: {value}%', value=f"{100*result['max_roi_relative_local_scale_disagreement']:.3g}"))
        return details

    def preview_summary(self, ready):
        if not ready:
            return tr('Diagnostic preview. Resolve the evidence or choose a usable model before applying.')
        rows = self.session.working_df
        if rows.empty:
            return tr('Preview only. Apply selection can change research coordinates.')
        frames = np.sort(rows['frame'].dropna().unique())
        centers = frames[np.linspace(0, len(frames) - 1, min(4, len(frames)), dtype=int)]
        chosen = (centers[:, None] + np.array([-1, 0, 1])).ravel()
        subset = rows.loc[rows['frame'].isin(chosen)].groupby('frame', sort=True).head(12)
        w = self.reviewer
        camera = w.compact_camera_state()
        metadata = dict(self.session.metadata, info_points=w.compact_session_metadata(), camera_anchor_keyframes=camera)
        try:
            old, _ = registered_annotation_rows(subset, dict(metadata, scale_calibration=w.compact_scale_calibration()))
            updated, contract = registered_annotation_rows(subset, dict(metadata,
                scale_calibration=calibration_to_json_value(self.preview['calibration']),
                camera_anchor_keyframes=self.preview['camera'] if self.preview['camera'] is not None else camera))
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
            track_ids = subset['track_id'].to_numpy()
            for identity in np.unique(track_ids[valid]):
                block = np.flatnonzero((track_ids == identity) & valid)
                block = block[np.argsort(frame_ids[block], kind='stable')]
                t0, t1 = (np.diff(value['geometry_time_us'][block]) / 1e6 for value in (old, updated))
                steps = (np.diff(frame_ids[block]) == 1) & (t0 > 0) & (t1 > 0)
                speeds.extend(np.abs(np.linalg.norm(np.diff(after[block], axis=0)[steps], axis=1) / t1[steps]
                                     - np.linalg.norm(np.diff(before[block], axis=0)[steps], axis=1) / t0[steps]))

            def maximum(values):
                return f'{max(values):.4g}' if len(values) else '—'

            shifts = np.linalg.norm(after[valid] - before[valid], axis=1)
            qc = ', '.join(f'{tr(status)} {n}' for status, n in contract['qc'].items())
            return tr('Sample: {count} rows · {qc}. Maximum changes for valid pairs: position {position} cm ({points}), distance {distance} cm ({pairs}), speed {speed} cm/s ({steps}).',
                      count=len(subset), qc=qc, position=maximum(shifts), points=len(shifts),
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
