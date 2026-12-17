"""Project-owned Scale draft options, validation, and undo."""
import copy
import math

from PySide6.QtCore import QSignalBlocker
from PySide6.QtWidgets import QMessageBox

from app.i18n import join_text, tr
from core.scale_calibration import calibration_lines, calibration_to_json_value
from ui.geometry_diagnostics import geometry_issue_text, residual_message
from ui.scale_review_state import scale_axes_changed


class ScaleDraftMixin:
    def default_scale_options(self):
        values = {key: value for key, _, value in self.scale_review_fields()}
        values['cross_axis_equal_first_tick'] = self.scale_ruler_assumption_default()
        values['area_policy'] = self.saved_scale_panel_options()['area_policy']
        baseline = getattr(self, 'scale_edit_baseline', None)
        values['placement_frame'] = (baseline.get('placement_frame') if isinstance(baseline, dict) else
                                     int(self.current_frame) if baseline is None else None)
        return values

    def saved_scale_panel_options(self):
        from ui.scale_review_state import scale_click_sigma
        cal = self.current_committed_scale_calibration()
        editor = (cal.get('scale_editor') or {}) if isinstance(cal, dict) else {}
        area = editor.get('area', 'canvas')
        return dict(area_policy=area, click_sigma_px=scale_click_sigma(cal),
                    cross_axis_equal_first_tick=self.scale_ruler_assumption_default())

    @staticmethod
    def format_scale_area(rect):
        return ', '.join(f'{value:.15g}' for value in rect)

    def set_scale_option(self, key, value):
        if self.scale_edit_active and self.scale_draft_options.get(key) != value:
            self.scale_draft_options[key] = value
            self.scale_evidence_changed()
            self.sync_scale_panel()

    def change_scale_sigma(self):
        try:
            value = float(self.scale_sigma_edit.text())
        except ValueError:
            value = math.nan
        if math.isfinite(value) and value > 0:
            self.set_scale_option('click_sigma_px', value)
        else:
            self.scale_sigma_edit.setText(f"{float(self.scale_draft_options['click_sigma_px']):g}")

    def change_scale_draw(self, enabled):
        self.scale_area_picker.set_active(enabled)
        if enabled:
            self.statusBar().showMessage(tr('Drag a rectangle on the video. Press Esc to stop drawing.'))

    def set_scale_area(self, mode, *, drawn=None):
        if not self.scale_edit_active:
            return False
        try:
            if mode == 'view' or drawn is not None:
                rect = self.scale_view_extent(drawn)
            elif mode == 'manual' and self.scale_draft.result is not None and self.scale_draft.result.area:
                rect = self.scale_draft.result.area
            else:
                rect = self.scale_review_rectangle(self.scale_draft_options['roi'])[0]
        except (ValueError, ArithmeticError) as exc:
            self.statusBar().showMessage(tr(str(exc)), 5000)
            self.sync_scale_panel()
            return False
        self.scale_draft_options.update(area_policy=mode, roi=self.format_scale_area(rect))
        self.scale_evidence_changed()
        self.sync_scale_panel()
        return True

    def scale_coverage_key(self):
        return (self.scale_camera_fingerprint(), self.scale_reference_frame(), self.session.annotation_view_size(),
                self.session.max_frame, id(self.camera_motion_by_frame) if not self.camera_motion_keyframes else None)

    def scale_coverage_cache(self, policy):
        cached = getattr(self, '_scale_coverage', None)
        return cached[1] if cached is not None and cached[0] == (policy, self.scale_coverage_key()) else None

    def scale_draft_key(self):
        return (id(self.session), getattr(self, '_document_load_generation', 0),
                self.scale_coverage_key(), self.scale_evidence_signature(),
                tuple(sorted(self.scale_draft_options.items())),
                self.point_scale_edit.text() if self.scale_text_user_dirty else None)

    def scale_draft_snapshot(self):
        point = self.scale_selected_point
        return copy.deepcopy(dict(
            bars=self.scale_pending_bars, constraints=self.scale_pending_constraints,
            excluded=self._excluded_scale_ids, space=self.scale_pending_space,
            options=self.scale_draft_options, mode=self.scale_model_combo.currentData(),
            ratio=self.point_scale_edit.text() if self.scale_text_user_dirty else None,
            selected=[self.scale_pending_bars[i]['id'] for i in self.scale_selected_lines],
            tick=(self.scale_pending_bars[point[0]]['id'], point[1]) if point is not None else None,
        ))

    def record_scale_draft_edit(self):
        state = self.scale_draft_snapshot()
        selection = {'selected', 'tick'}
        if any(state[key] != self._scale_draft_current[key] for key in state.keys() - selection):
            self._scale_draft_undo.append(self._scale_draft_current)
            del self._scale_draft_undo[:-64]
            self._scale_draft_redo.clear()
        self._scale_draft_current = state

    def undo_scale_draft(self, *, redo=False):
        if not self.scale_edit_active:
            return False
        source, target = ((self._scale_draft_redo, self._scale_draft_undo) if redo else
                          (self._scale_draft_undo, self._scale_draft_redo))
        if not source:
            return False
        target.append(self.scale_draft_snapshot())
        state = source.pop()
        self.close_scale_segment_editor()
        self.close_scale_angle_editor()
        self.scale_pending_bars = copy.deepcopy(state['bars'])
        self.scale_pending_constraints = copy.deepcopy(state['constraints'])
        self.scale_pending_space = state['space']
        self._excluded_scale_ids = set(state['excluded'])
        self.scale_draft_options = dict(state['options'])
        ids = {bar['id']: i for i, bar in enumerate(self.scale_pending_bars)}
        self.scale_selected_lines = [ids[name] for name in state['selected'] if name in ids]
        self.scale_selected_point = (ids[state['tick'][0]], state['tick'][1]) if state['tick'] else None
        with QSignalBlocker(self.scale_model_combo):
            self.scale_model_combo.setCurrentIndex(self.scale_model_combo.findData(state['mode']))
        with QSignalBlocker(self.point_scale_edit):
            self.point_scale_edit.setText(state['ratio'] or self._scale_start_ratio)
        self.scale_text_user_dirty = state['ratio'] is not None
        self._scale_draft_current = state
        self.scale_evidence_changed(record=False)
        return True

    def scale_evidence_changed(self, *, record=True):
        if not self.scale_edit_active:
            return
        self._scale_tick_fits = {}
        self._suggested_bar = None
        self._suggestion_drag = None
        if record and not self._scale_drag_active:
            self.record_scale_draft_edit()
        self.scale_draft.invalidate()
        self.slider.scale_frames = self.scale_placement_frames()
        self.slider.update()
        if not self._scale_drag_active:
            self.set_scale_field_text(None)
            self.update_scale_status_labels()
            self.refresh_metric_grid_overlay()
        dialog = getattr(self, '_geometry_review_dialog', None)
        if dialog is not None and dialog.owns_project() and dialog.uses_scale_draft():
            dialog.confirm_button.setEnabled(False)
            dialog.status.setText(tr('Updating'))

    def scale_draft_completed(self, result):
        policy = self.scale_draft_options['area_policy']
        if result.area and not result.notice and policy in ('coverage', 'canvas'):
            self._scale_coverage = ((policy, self.scale_coverage_key()), result.canvas_area or result.area)
        from ui.scale_review_state import scale_draft_highlights
        self._scale_diagnostic_colors = scale_draft_highlights(result)
        if not self.scale_text_user_dirty:
            self.set_scale_field_text(result.display_calibration)
        if self._scale_drag_active:
            self.update_scale_status_labels()
            self.refresh_metric_grid_overlay(preview=True)
            return
        if result.state in ('conditional', 'accepted', 'incomplete') and result.error is None:
            self.offer_suggested_bar(result.calibration, result.diagnostics)
        self.refresh_display()
        self.refresh_scale_bar_overlay()
        dialog = getattr(self, '_geometry_review_dialog', None)
        if dialog is not None and dialog.owns_project() and dialog.uses_scale_draft():
            dialog.recalculate()

    def show_scale_details(self, *, edit=False):
        if edit and not self.scale_edit_active:
            self.begin_scale_edit()
        mode = self.scale_model_combo.currentData() if self.scale_edit_active else 'saved'
        dialog = self.open_geometry_review(mode)
        dialog.advanced.setChecked(True)
        dialog.recalculate()

    def scale_result_message(self, result):
        if result is None:
            return tr('Updating')
        if result.notice:
            return tr(result.notice)
        error = result.error
        if error is not None:
            if hasattr(error, 'missing_segments'):
                return join_text(', ', [tr('{ruler}:P{first}–P{last} needs a length',
                    ruler=error.ruler_id, first=i+1, last=i+2) for i in error.missing_segments])
            if hasattr(error, 'segment') and hasattr(error, 'ruler_id'):
                return tr('Check {target}', target=f'{error.ruler_id}:P{error.segment+1}–P{error.segment+2}')
            if hasattr(error, 'line_a') and hasattr(error, 'line_b'):
                return tr('Check {target}', target=f'{error.line_a} ∠ {error.line_b}')
            if hasattr(error, 'point_index'):
                return tr('{ruler}:P{point} exceeds its click-error limit', ruler=error.ruler_id, point=error.point_index+1)
        if result.state == 'conflict':
            diag = result.diagnostics
            key = diag.get('selected_model') or diag.get('requested_model')
            fit = diag.get('candidates', {}).get(key, diag)
            if message := residual_message(fit, 'error'):
                return message
        if result.state == 'choice':
            from ui.scale_review_state import compatible_plane_choices
            choices = compatible_plane_choices(result.diagnostics)
            if choices:
                return tr('Model choice needed. Try {model}; choose explicitly in Review Scale.',
                          model=tr(choices[0].capitalize()))
        if result.state == 'conditional':
            from core.scale_calibration import saved_scale_review_reasons
            reasons = saved_scale_review_reasons(result.calibration)
            if reasons:
                return geometry_issue_text(reasons[0])
            if result.diagnostics.get('review_reasons'):
                return geometry_issue_text(result.diagnostics['review_reasons'][0])
        return geometry_issue_text(result.diagnostics.get('status', ''))

    def confirm_scale_axes(self, calibration):
        if not scale_axes_changed(self.current_committed_scale_calibration(), calibration):
            return True
        return QMessageBox.question(self, tr('Change Scale axes?'),
            tr('The output axes will change. X/Y, bearings and signed components may differ from earlier results. Save the revised calibration as a separate file to keep both definitions.'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def apply_scale_edit(self) -> bool:
        if not self.scale_edit_active or self._scale_drag_active:
            return False
        dialog = getattr(self, '_geometry_review_dialog', None)
        report = getattr(self.session, 'geometry_revision', None)
        key = self.scale_draft_key()
        generation = self.scale_draft.generation
        if key == self._scale_edit_start_key and not self.scale_revision_stale(self.scale_edit_baseline):
            self.finish_scale_edit_ui()
            return True
        if not self.scale_pending_bars and calibration_lines(self.scale_edit_baseline) and not self.scale_text_user_dirty:
            if QMessageBox.question(self, tr('Remove Scale?'),
                    tr('All rulers were deleted. Remove the metric calibration and keep pixel coordinates?'),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return False
            calibration = None
            result = self.scale_draft.result
        else:
            result = self.scale_draft.validated()
            if result is None:
                self.scale_draft.request_now()
                return False
            if result.state not in ('accepted', 'conditional'):
                self.statusBar().showMessage(self.scale_result_message(result), 5000)
                return False
            if result.state == 'conditional':
                if QMessageBox.question(self, tr('Apply conditional Scale?'),
                        str(self.scale_result_message(result)),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return False
            if self.scale_text_user_dirty and (self.scale_pending_bars or self.scale_pending_constraints):
                if QMessageBox.question(self, tr('Replace scale calibration?'),
                        tr('Setting a single numeric Scale will remove all Scale lines and real-angle constraints. Continue?'),
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                    return False
            calibration = calibration_to_json_value(result.calibration)
        if not self.scale_edit_active or generation != self.scale_draft.generation or self.scale_draft_key() != key:
            return False
        if not self.confirm_scale_axes(calibration):
            return False
        if (not self.scale_edit_active or generation != self.scale_draft.generation
                or self.scale_draft_key() != key or calibration is not None and self.scale_draft.result is not result):
            return False
        revision = report if report and report.get('status') != 'current' and self.session.annotation_path else None
        applied = self.commit_geometry_selection(dict(calibration=calibration), revision)
        if applied and dialog is not None and dialog.owns_project():
            dialog.accept()
        return applied
