from __future__ import annotations
from app.i18n import join_text, tr
from PySide6.QtCore import QSignalBlocker, QTimer, Qt
from ui.help_text import help_message, set_help
from PySide6.QtGui import QColor
from PySide6.QtGui import QDoubleValidator
from PySide6.QtWidgets import QFrame
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from ui.widgets import QPushButton
from core.camera_geometry import camera_geometry_fingerprint, inverse_camera_matrices, transform_points_homography
from core.display_settings import opacity_percent_to_qt_alpha
from core.scale_binding import fixed_source_scale_binding
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from core.scale_calibration import bar_point_at_cm
from core.scale_calibration import calibration_bars
from core.scale_calibration import calibration_constraints
from core.scale_calibration import calibration_diagnostics
from core.scale_calibration import calibration_display_text
from core.scale_calibration import calibration_lines
from core.scale_calibration import calibration_local_scale
from core.scale_calibration import calibration_mean_scale
from core.scale_calibration import calibration_measurement_domain
from core.scale_calibration import calibration_to_json_value
from core.scale_calibration import calibration_type
from core.scale_calibration import compact_json as compact_scale_json
from core.scale_calibration import derive_calibration
from core.scale_calibration import fit_bar
from core.scale_calibration import fit_planar_calibration
from core.scale_calibration import (CONFIRMED_CROSS_AXIS, FIT_ANGLE_DEG_TOL, FIT_LENGTH_REL_TOL, RulerIntervalError,
                                    fit_directional_scale, parallel_ruler_reference, prepare_ruler_evidence,
                                    restricted_ruler_calibration, ruler_cross_axis_preset, ruler_line_calibration,
                                    single_ruler_auto_mode, unreviewed_scale_evidence)
from core.scale_calibration import fixed_local_field
from core.scale_calibration import nice_tick_step_cm
from core.scale_calibration import normalize_calibration
from core.scale_calibration import normalize_line
from core.scale_calibration import rebase_calibration
from typing import Any
import copy
import math
import numpy as np
from ui.widgets import QLineEdit
from ui.scale_review_state import SCALE_MODE_KEYS, saved_scale_mode, saved_ruler_highlights, ruler_color


class OperationsScaleMixin:
    def current_committed_scale_calibration(self) -> Any:
        return normalize_calibration(
            getattr(self.session, 'scale_calibration', None),
            getattr(self.session, "scale_px_per_cm", math.nan),
        )

    def refit_scale_evidence(self, cal, lines):
        engine = cal['geometry_engine_version']
        constraints = cal.get('constraints', [])
        if cal.get('primary_ruler_id'):
            lines, measured = prepare_ruler_evidence(lines, constraints)
            primary = next(line for line in cal['lines'] if line['id'] == cal['primary_ruler_id'])
            direction = np.subtract(primary['points'][-1], primary['points'][0])
            reverse = np.dot(cal.get('positive_direction_px', direction), direction) < 0
            cross = ({k: cal[k] for k in ('cross_direction_px', 'cross_scale_px_per_cm', 'cross_scale_reference_px')}
                     if cal.get('cross_scale_assumption') == 'measured' else None)
            fitted, _ = fit_directional_scale(lines, measured, constraints, pixel_corners=cal['measurement_roi_px'],
                requested='restricted' if engine == 'restricted-ruler-v2' else 'uniform',
                reverse=reverse, cross=cross, assumption_source=cal.get('cross_scale_source', CONFIRMED_CROSS_AXIS),
                **cal.get('fit_tolerances', {}))
            for key in ('cross_scale_basis', 'original_scale_sha256', 'original_scale_model'):
                if key in cal:
                    fitted[key] = cal[key]
            return fitted
        if engine == 'scale-evidence-v2':
            return unreviewed_scale_evidence(lines, constraints)
        if engine == 'plane-v2' or (engine == 'uniform-v2' and len(lines) > 1):
            return fit_planar_calibration(lines, cal.get('constraints'), pixel_corners=cal['measurement_roi_px'],
                                          requested=cal['type'], **cal.get('fit_tolerances', {}))['calibration']
        if engine == 'fixed-local-field-v2':
            field = fixed_local_field(dict(cal, lines=lines), anchor_px=cal['field_anchor_px'],
                                      domain_px=cal['field_domain_px'], softening_px=cal['field_softening_px'])
            return field if field['field_domain_review'] == 'sampled_no_fold' else None
        if len(lines) != 1:
            return None
        line, = lines
        direction = np.subtract(line['points'][-1], line['points'][0])
        previous = cal['lines'][0]['points']
        if np.dot(cal.get('positive_direction_px', direction), np.subtract(previous[-1], previous[0])) < 0:
            direction = -direction
        sigma = cal.get('click_sigma_px', cal.get('diagnostics', {}).get('click_sigma_px', 1.))
        ruler = ruler_line_calibration(line, positive_direction_px=direction, click_sigma_px=sigma)
        if engine == 'ruler-line-v2':
            if 'dimension_intent' in cal:
                ruler['dimension_intent'] = cal['dimension_intent']
            return ruler
        if engine == 'uniform-v2' and ruler['ruler_fit']['type'] == 'uniform_1d':
            return normalize_calibration(dict(cal, lines=lines, mean=ruler['mean']))
        if engine == 'restricted-ruler-v2':
            direction = cal['cross_direction_px']
            ratio, position = cal['cross_scale_px_per_cm'], cal['cross_scale_reference_px']
            assumption = cal.get('cross_scale_assumption')
            if assumption == 'equal_at_first_tick':
                preset = ruler_cross_axis_preset(line, click_sigma_px=sigma)
                angle = math.radians(preset['angle_deg'])
                direction, ratio, position = (math.cos(angle), math.sin(angle)), preset['scale_px_per_cm'], preset['reference_px']
            plane = restricted_ruler_calibration(ruler['ruler_fit'], cross_direction_px=direction,
                cross_scale_px_per_cm=ratio, cross_scale_reference_px=position,
                pixel_corners=cal['measurement_roi_px'])
            plane['cross_scale_basis'] = cal.get('cross_scale_basis', '')
            if assumption:
                plane['cross_scale_assumption'] = assumption
            return plane
        return None

    def scale_calibration_page_visible(self) -> bool:
        if not (
            hasattr(self, "command_mode_tabs")
            and hasattr(self, "edit_tab_widget")
            and self.command_mode_tabs.currentWidget() is self.edit_tab_widget
            and hasattr(self, "edit_tabs")
        ):
            return False
        return bool(
            hasattr(self, "scale_tab_widget")
            and self.edit_tabs.currentWidget() is self.scale_tab_widget
        )

    def current_scale_storage_space(self) -> str:
        return "source"

    def scale_reference_frame(self):
        lines = (self.scale_pending_bars if self.scale_edit_active
                 else getattr(self.session, 'scale_calibration', {}).get('lines', [])
                 if isinstance(getattr(self.session, 'scale_calibration', None), dict) else [])
        if lines:
            return int(lines[0].get('reference_frame', self.current_frame))
        if self.camera_motion_enable_check.isChecked() and self.camera_motion_keyframes:
            return self.camera_geometry_reference_frame() or 1
        return 1

    def scale_lines_at_reference(self, lines, *, strict=False):
        saved = lines
        lines = copy.deepcopy(lines)
        if not lines:
            return lines
        moving = (self.camera_motion_enable_check.isChecked()
                  and (self.camera_motion_keyframes or self.camera_motion_by_frame))
        reference = int(lines[0].get('reference_frame', self.current_frame))
        for line in lines:
            if moving and strict and 'reference_frame' not in line and not all(line.get('raw_observations') or [None]):
                raise ValueError('The ruler needs its saved Camera reference frame or source observations.')
            frame = int(line.get('reference_frame', reference))
            line.setdefault('placement_frame', frame)
            matrix = self.camera_reference_matrix(frame, reference, expanded=False) if moving else np.eye(3)
            evidence = line.get('raw_observations') or [None] * len(line['points'])
            projected = []
            for (x, y), observation in zip(line.get('raw_click_points', line['points']), evidence):
                if observation is not None:
                    timeline = self.geometry_timeline()
                    if any(observation.get(k) and timeline.get(k) and observation[k] != timeline[k]
                           for k in ('width', 'height', 'video_sample_sha256')):
                        raise ValueError('The video identity or dimensions have changed.')
                    if observation.get('timestamp_source') == 'pts' and timeline['pts_us']:
                        times = timeline['pts_us']
                        if observation['frame'] > len(times) or times[observation['frame']-1] != observation['source_observation_pts']:
                            raise ValueError('The source observation time has changed.')
                    raw_matrix = (self.camera_reference_matrix(observation['frame'], reference, expanded=False)
                                  if moving else matrix)
                    point = self.camera_canvas_transform_point(raw_matrix, *observation['source_px'])
                else:
                    point = self.camera_canvas_transform_point(matrix, x, y)
                if point is None:
                    if strict:
                        raise ValueError('A ruler observation has no valid Camera registration.')
                    return copy.deepcopy(saved)
                projected.append(list(point))
            line['points'] = projected
            line.pop('raw_click_points', None)
            line['reference_frame'] = reference
        return [normalize_line(line) or line for line in lines]

    def scale_space_point_from_source(self, x, y, *, space=None, frame_id=None):
        target_space = str(space or self.scale_pending_space or "source")
        frame = int(self.current_frame if frame_id is None else frame_id)
        if target_space == "camera_canvas":
            return self.source_point_to_camera_canvas(float(x), float(y), frame)
        matrix = self.camera_reference_matrix(frame, self.scale_reference_frame(), expanded=False)
        return self.camera_canvas_transform_point(matrix, x, y)

    def scale_space_point_to_display(self, x, y, *, space, frame_id=None, reference_frame=None):
        frame = int(self.current_frame if frame_id is None else frame_id)
        if space == "camera_canvas":
            if self.camera_expanded_canvas_enabled() and self.camera_canvas_geometry(frame_id=frame) is not None:
                return float(x), float(y)
            return self.camera_canvas_point_to_source(float(x), float(y), frame)
        reference = self.scale_reference_frame() if reference_frame is None else reference_frame
        matrix = self.camera_reference_matrix(reference, frame)
        return self.camera_canvas_transform_point(matrix, x, y)

    def scale_calibration_for_display(self, calibration, frame_id, *, reviewed=False):
        if calibration is None:
            return calibration
        if not reviewed and self.scale_revision_stale(calibration):
            return None
        data = calibration if isinstance(calibration, dict) else {}
        space = data.get('space', 'source')
        lines = data.get('lines', ())
        reference = int((lines[0].get('reference_frame') if lines else None)
                        or self.camera_geometry_reference_frame() or 1)
        if space == 'camera_canvas':
            if self.camera_expanded_canvas_enabled():
                return calibration if self.camera_canvas_geometry(frame_id=frame_id) is not None else None
            canvas = self.camera_canvas_matrix_for_frame(frame_id)
            if canvas is None:
                return None
            matrix = np.linalg.inv(canvas)
        else:
            matrix = self.camera_reference_matrix(reference, frame_id)
        key = (self.camera_canvas_signature(), reference, matrix.tobytes())
        cached = getattr(self, '_scale_display_calibration_cache', None)
        if cached is not None and cached[0] == key and cached[1] is calibration:
            return cached[2]
        result = calibration if np.array_equal(matrix, np.eye(3)) else rebase_calibration(
            calibration, inverse_camera_matrices([matrix], strict=True)[0],
        )
        self._scale_display_calibration_cache = (key, calibration, result)
        return result

    def scale_pending_calibration(self) -> Any:
        fallback = calibration_mean_scale(
            self.scale_edit_baseline,
            getattr(self.session, "scale_px_per_cm", math.nan),
        )
        if self.scale_pending_bars or self.scale_pending_constraints:
            evidence_key = self.scale_evidence_signature()
            reviewed = getattr(self, '_scale_reviewed_calibration', None)
            if reviewed is not None and reviewed[0] == evidence_key:
                return reviewed[1]
            if evidence_key == getattr(self, '_scale_edit_start_evidence', None) and not self.scale_revision_stale(self.scale_edit_baseline):
                return normalize_calibration(self.scale_edit_baseline, fallback)
            cache_key = (evidence_key, round(float(fallback), 12) if math.isfinite(fallback) else None)
            if cache_key == self._scale_pending_cache_key:
                return self._scale_pending_cache_value
            lines = self.scale_pending_bars
            if self.scale_pending_space == 'source' and len(lines) == 1 and len(lines[0]['points']) >= 3:
                line = lines[0]
                try:
                    calibration = ruler_line_calibration(line, positive_direction_px=np.subtract(line['points'][-1], line['points'][0]))
                except ValueError:
                    calibration = unreviewed_scale_evidence(lines, self.scale_pending_constraints)
            elif self.scale_pending_space == 'source' and len(lines) > 1:
                calibration = unreviewed_scale_evidence(lines, self.scale_pending_constraints)
            else:
                calibration = derive_calibration(lines, fallback, coordinate_space=self.scale_pending_space,
                                                 constraints=self.scale_pending_constraints)
            self._scale_pending_cache_key = cache_key
            self._scale_pending_cache_value = calibration
            return calibration
        if self.scale_text_user_dirty and hasattr(self, "point_scale_edit"):
            value = safe_float(self.point_scale_edit.text(), math.nan)
            if math.isfinite(value) and value > 0:
                return float(value)
        if calibration_lines(self.scale_edit_baseline):
            return None  # all original rulers were removed in the draft
        return normalize_calibration(self.scale_edit_baseline, fallback)

    def scale_evidence_signature(self):
        return compact_scale_json(dict(lines=self.scale_pending_bars, constraints=self.scale_pending_constraints,
                                       space=self.scale_pending_space, camera=self.scale_camera_fingerprint(),
                                       model=self.scale_model_combo.currentData(),
                                       excluded=sorted(self._excluded_scale_ids)))

    def scale_camera_fingerprint(self):
        key = (self.camera_motion_enable_check.isChecked(), self.camera_interpolator_signature())
        cached = getattr(self, '_scale_camera_fingerprint', None)
        if cached is None or cached[0] != key:
            cached = self._scale_camera_fingerprint = (key, camera_geometry_fingerprint(self.compact_camera_state()))
        return cached[1]

    def scale_revision_stale(self, calibration):
        if not isinstance(calibration, dict) or not calibration.get('geometry_engine_version'):
            return False
        saved = calibration.get('camera_geometry_fingerprint')
        if saved is not None:
            return saved != self.scale_camera_fingerprint() and fixed_source_scale_binding(calibration) is None
        lines = calibration.get('lines', ())
        if not any(line.get('raw_observations') for line in lines):
            return False
        try:
            projected = self.scale_lines_at_reference(lines, strict=True)
        except ValueError:
            return True
        return any(not np.allclose(line['points'], new['points'], atol=1e-5, rtol=0.)
                   for line, new in zip(lines, projected))

    def scale_review_options(self, title, description, fields):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr(title))
        form = QFormLayout(dialog)
        note = QLabel(tr(description))
        note.setWordWrap(True)
        form.addRow(note)
        inputs = {}
        for key, label, initial in fields:
            if isinstance(initial, tuple):
                widget = QComboBox(dialog)
                widget.addItems([tr(value) for value in initial])
            else:
                widget = QLineEdit(str(initial), dialog)
            inputs[key] = widget
            form.addRow(tr(label), widget)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel, parent=dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        return {key: widget.currentIndex() if isinstance(widget, QComboBox) else widget.text()
                for key, widget in inputs.items()}

    def scale_review_rectangle(self, text=None):
        width, height = self.session.annotation_view_size()
        rect = (0., 0., float(width), float(height)) if text is None else tuple(map(float, text.split(',')))
        if len(rect) != 4 or not np.isfinite(rect).all() or rect[0] >= rect[2] or rect[1] >= rect[3]:
            raise ValueError('Enter a finite rectangle as left, top, right, bottom in Scale reference pixels.')
        x0, y0, x1, y1 = rect
        return rect, [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]

    def scale_review_observations(self):
        """Return the declared inputs and keep excluded observations available for later edits."""
        if self.scale_edit_active:
            bars, constraints, excluded = self.scale_pending_bars, self.scale_pending_constraints, self._excluded_scale_ids
        else:
            saved = self.current_committed_scale_calibration()
            bars, constraints = calibration_lines(saved), calibration_constraints(saved)
            extra = saved.get('excluded_lines', []) if isinstance(saved, dict) else []
            if extra:
                bars.extend(copy.deepcopy(extra))
                constraints = copy.deepcopy(saved.get('original_constraints', constraints))
            excluded = {line['id'] for line in extra}
        return [bar for bar in bars if bar['id'] not in excluded], constraints

    def geometry_review_key(self):
        if self.scale_edit_active:
            evidence = self.scale_evidence_signature()
        else:
            evidence = compact_scale_json(self.compact_scale_calibration())
        return (evidence, self.scale_camera_fingerprint(), self.session.annotation_view_size(),
                compact_scale_json(self.compact_session_metadata()))

    @staticmethod
    def scale_model_name(calibration):
        mode = calibration_type(calibration)
        if isinstance(calibration, dict) and calibration.get('geometry_engine_version') == 'restricted-ruler-v2':
            return tr('Ruler-based 2D')
        labels = {'uniform': 'Uniform', 'ruler_1d': 'Ruler 1D', 'projective_1d': 'Legacy gradient ruler',
                  'local_field': 'Local field', 'scale_evidence': 'Observations only',
                  'affine': 'Affine', 'homography': 'Homography', 'none': 'No scale'}
        return tr(labels.get(mode, mode))

    def scale_ruler_preset(self, sigma=1.):
        """Suggest the default transverse assumption from the first ruler tick."""
        lines, constraints = self.scale_review_observations()
        lines = self.scale_lines_at_reference(lines, strict=True)
        try:
            _, measured = prepare_ruler_evidence(lines, constraints)
            line = parallel_ruler_reference(measured)
        except RulerIntervalError:
            line = lines[0] if len(lines) == 1 else None
        if line is None:
            raise ValueError('Ruler-based Scale requires measured parallel rulers.')
        preset = ruler_cross_axis_preset(line, click_sigma_px=sigma)
        basis = (tr('Provisional first-interval estimate; correct the ruler residual before applying.')
                 if preset['provisional'] else
                 tr('Assume equal along-ruler and perpendicular scales at the first tick.'))
        return dict(angle=preset['angle_deg'], scale=preset['scale_px_per_cm'],
                    reference=', '.join(map(str, preset['reference_px'])), basis=basis,
                    provisional=preset['provisional'])

    def scale_ruler_assumption_default(self):
        """Preserve a saved manual transverse scale; default new ruler reviews to the first-tick assumption."""
        cal = self.current_committed_scale_calibration()
        if not isinstance(cal, dict):
            return True
        mode = cal.get('cross_scale_assumption')
        if mode == 'measured':
            return False
        if mode == 'equal_at_first_tick':
            return True
        cross_direction = cal.get('cross_direction_px')
        if cross_direction is None or len(cross_direction) == 0:
            return True
        basis = str(cal.get('cross_scale_basis', '')).strip()
        return basis in {'Assume equal along-ruler and perpendicular scales at the first tick.',
                         '假定首刻度处的横向比例等于该处的沿尺比例。'}

    def automatic_scale_review_mode(self, options=None):
        """A UI hint only; Auto itself stays selected and the solver checks all inputs."""
        lines, constraints = self.scale_review_observations()
        try:
            if options is None:
                options = {k: v for k, _, v in self.scale_review_fields()}
                options['cross_axis_equal_first_tick'] = self.scale_ruler_assumption_default()
            _, measured = prepare_ruler_evidence(self.scale_lines_at_reference(lines, strict=True), constraints)
            line = parallel_ruler_reference(measured, float(options['angle_deg_tol']))
            if line is None:
                return 'auto'
            reverse = bool(int(options['direction']))
            direction = np.subtract(line['points'][-1], line['points'][0]) * (-1 if reverse else 1)
            ruler = ruler_line_calibration(line, positive_direction_px=direction, click_sigma_px=float(options['sigma']))
            return single_ruler_auto_mode(ruler, equal_cross_scale=options['cross_axis_equal_first_tick'],
                                          reverse_direction=reverse)
        except (TypeError, ValueError, ArithmeticError, np.linalg.LinAlgError):
            return 'auto'

    def scale_review_fields(self):
        cal = self.current_committed_scale_calibration()
        cal = cal if isinstance(cal, dict) else {}
        roi = cal.get('measurement_roi_px')
        rect = [*np.min(roi, axis=0), *np.max(roi, axis=0)] if roi else (
            cal.get('field_domain_px') or self.scale_review_rectangle()[0])
        tolerances = dict(click_sigma_px=1., length_rel_tol=FIT_LENGTH_REL_TOL, angle_deg_tol=FIT_ANGLE_DEG_TOL,
                          model_disagreement_rel=.01)
        tolerances.update(cal.get('fit_tolerances', {}))
        sigma = cal.get('click_sigma_px', tolerances['click_sigma_px'])
        lines, _ = self.scale_review_observations()
        direction = 0
        if len(lines) == 1 and 'positive_direction_px' in cal:
            direction = int(np.dot(np.subtract(lines[0]['points'][-1], lines[0]['points'][0]), cal['positive_direction_px']) < 0)
        if 'cross_direction_px' in cal:
            dx, dy = cal['cross_direction_px']
            transverse = dict(angle=math.degrees(math.atan2(dy, dx)), scale=cal['cross_scale_px_per_cm'],
                              reference=', '.join(map(str, cal['cross_scale_reference_px'])),
                              basis=cal.get('cross_scale_basis', ''))
        else:
            try:
                transverse = self.scale_ruler_preset(sigma)
            except ValueError:
                transverse = {}
        return [('roi', 'Measurement rectangle (Scale reference px)', ', '.join(f'{v:.10g}' for v in rect)),
                ('direction', 'Along-ruler positive direction', direction), ('sigma', 'Click uncertainty (px)', sigma),
                ('angle', 'Cross-axis angle (deg from image right)', transverse.get('angle', '')),
                ('scale', 'Cross-axis px/cm', transverse.get('scale', '')),
                ('reference', 'Cross-scale reference x, y', transverse.get('reference', '')),
                ('basis', 'Cross-scale evidence or assumption', transverse.get('basis', '')),
                ('click_sigma_px', 'Click uncertainty (px)', tolerances['click_sigma_px']),
                ('length_rel_tol', 'Relative length tolerance', tolerances['length_rel_tol']),
                ('angle_deg_tol', 'Angle tolerance (degrees)', tolerances['angle_deg_tol']),
                ('model_disagreement_rel', 'Relative ROI model disagreement tolerance', tolerances['model_disagreement_rel'])]

    def scale_review_extent(self, mode, widget_rect=None):
        width, height = self.session.annotation_view_size()
        if mode == 'view':
            view = widget_rect or self.canvas.rect()
            if self.canvas.picture_size is None:
                raise ValueError('Open a picture before selecting the visible measurement area.')
            start = self.canvas.widget_to_video_float(view.topLeft(), allow_outside=True)
            end = self.canvas.widget_to_video_float(view.bottomRight(), allow_outside=True)
            size = self.canvas.picture_size
            lower, upper = np.maximum(start, [0., 0.]), np.minimum(end, size)
            scene = self.metric_overlay_scene(self.current_committed_scale_calibration())
            matrix = inverse_camera_matrices([scene['transform']], strict=True)[0]
        else:
            if not self.camera_motion_enable_check.isChecked() or not self.camera_motion_keyframes:
                return (0., 0., float(width), float(height))
            geometry = self.camera_canvas_geometry(include_inactive=True)
            if not geometry:
                raise ValueError('No registered Camera coverage is available.')
            if mode == 'canvas':
                lower, upper = [0., 0.], [geometry['width'], geometry['height']]
            else:
                source = [[0., 0.], [width, 0.], [width, height], [0., height]]
                missing = set(geometry['source_fallback_frames'])
                coverage = [transform_points_homography(source, pose)
                            for frame, pose in geometry['matrices'].items() if frame not in missing]
                if not coverage:
                    raise ValueError('No registered Camera coverage is available.')
                lower, upper = np.min(coverage, axis=(0, 1)), np.max(coverage, axis=(0, 1))
            pose = geometry['matrices'].get(self.scale_reference_frame())
            matrix = inverse_camera_matrices([pose], strict=True)[0] if pose is not None else np.full((3, 3), np.nan)
        left, top = lower
        right, bottom = upper
        from core.camera_geometry import projection_domain_mask
        corners = [[left, top], [right, top], [right, bottom], [left, bottom]]
        if right <= left or bottom <= top or not projection_domain_mask([matrix], corners)[0]:
            raise ValueError('This area crosses an invalid Camera projection.')
        mapped = transform_points_homography(corners, matrix)
        return (*mapped.min(axis=0), *mapped.max(axis=0))

    def solve_scale_review(self, mode, options=None):
        """Use the same registered observations and exclusion rules for Preview and Apply."""
        if options is None:
            options = {k: v for k, _, v in self.scale_review_fields()}
            options['cross_axis_equal_first_tick'] = self.scale_ruler_assumption_default()
        raw, constraints = self.scale_review_observations()
        if not raw:
            return None, dict(status='no_absolute_length')
        raw, _ = prepare_ruler_evidence(raw, constraints)
        lines, measured = prepare_ruler_evidence(self.scale_lines_at_reference(raw, strict=True), constraints)
        ids = {line['id'] for line in lines}
        active_angles = [con for con in constraints if {con['line_a'], con['line_b']} <= ids]
        rect, corners = (None, None) if mode == 'ruler_1d' else self.scale_review_rectangle(options['roi'])
        settings = {name: float(options[name]) for name in
                    ('click_sigma_px', 'length_rel_tol', 'angle_deg_tol', 'model_disagreement_rel')}
        primary = parallel_ruler_reference(measured, settings['angle_deg_tol'])
        reverse = bool(int(options['direction']))
        if not measured:
            if mode != 'auto':
                return None, dict(status='no_absolute_length')
            cal = unreviewed_scale_evidence(lines, active_angles)
            result = dict(status='no_absolute_length')
        elif mode == 'ruler_1d':
            if len(measured) != 1:
                raise ValueError('Use one measured ruler for this model.')
            line, = measured
            direction = np.subtract(line['points'][-1], line['points'][0]) * (-1 if reverse else 1)
            cal = ruler_line_calibration(line, positive_direction_px=direction, click_sigma_px=float(options['sigma']))
            cal.update(lines=lines, constraints=active_angles, dimension_intent='1d_only')
            result = dict(status=cal['diagnostics']['fit_status'], selected_mode=mode)
        elif mode == 'local_field':
            current = dict(type='local_field', lines=lines, constraints=active_angles)
            cal = fixed_local_field(current, anchor_px=rect[:2], domain_px=rect)
            if cal['field_domain_review'] != 'sampled_no_fold':
                return None, dict(status='The local field folds or is invalid in the source image.')
            result = dict(status='exploratory_local_field')
        else:
            result = None
            cal = None
            if mode != 'restricted' and (primary is None or mode in ('affine', 'homography')
                                         or mode == 'auto' and active_angles and options.get('cross_axis_equal_first_tick')):
                result = fit_planar_calibration(lines, active_angles, pixel_corners=corners, requested=mode, **settings)
                cal = result['calibration']
                if cal is not None:
                    cal['fit_tolerances'] = settings
            if cal is None and mode in ('auto', 'uniform', 'restricted') and (primary is not None or mode == 'restricted'):
                cross = None
                equal = options.get('cross_axis_equal_first_tick', True) or mode == 'uniform'
                basis = str(tr('Assume equal along-ruler and perpendicular scales at the first tick.'))
                if not equal:
                    basis = str(options['basis']).strip()
                    if not basis:
                        raise ValueError('Describe the measured cross-axis evidence before applying.')
                    angle = math.radians(float(options['angle']))
                    cross = dict(cross_direction_px=(math.cos(angle), math.sin(angle)),
                        cross_scale_px_per_cm=float(options['scale']),
                        cross_scale_reference_px=tuple(map(float, options['reference'].split(','))))
                cal, selected = fit_directional_scale(lines, measured, active_angles, pixel_corners=corners,
                    requested=mode, reverse=reverse, cross=cross, click_sigma_px=float(options['sigma']),
                    length_rel_tol=settings['length_rel_tol'], angle_deg_tol=settings['angle_deg_tol'])
                cal['cross_scale_basis'] = basis
                result = dict(status=cal['diagnostics']['fit_status'], selected_mode=selected)
                report = getattr(self.session, 'geometry_revision', None) or {}
                previous_cal = (report.get('candidate') or {}).get('scale_calibration')
                if isinstance(previous_cal, dict) and 'original_scale_sha256' in previous_cal:
                    cal['original_scale_sha256'] = previous_cal['original_scale_sha256']
                    cal['original_scale_model'] = previous_cal['original_scale_model']
            if cal is None:
                return None, result

        if self.scale_edit_active:
            excluded = [bar for bar in self.scale_pending_bars if bar['id'] in self._excluded_scale_ids]
        else:
            saved = self.current_committed_scale_calibration()
            excluded = saved.get('excluded_lines', []) if isinstance(saved, dict) else []
        if excluded:
            cal['excluded_lines'] = copy.deepcopy(excluded)
            cal['original_constraints'] = copy.deepcopy(constraints)
        # Keep the directional/one-dimensional review as visible as the planar
        # optimizer report. These are saved diagnostics, not a second fit.
        result = dict(result)
        diagnostic = cal.get('diagnostics') or {}
        for name in ('ruler_observation_reviews', 'review_reasons'):
            if diagnostic.get(name):
                result.setdefault(name, diagnostic[name])
        observation = (cal.get('ruler_fit') or {}).get('observation_review')
        if observation and not result.get('ruler_observation_reviews'):
            result['ruler_observation_reviews'] = [observation]
        if not result.get('candidates'):
            for name in ('length_residuals', 'angle_residuals'):
                if diagnostic.get(name):
                    result[name] = diagnostic[name]
        cal['camera_geometry_fingerprint'] = self.scale_camera_fingerprint()
        return cal, result

    def scale_for_camera_revision(self, cal, camera):
        """Refit in the same immutable source picture, preserving all evidence defined there."""
        from core.camera_geometry import saved_camera_motion
        if not isinstance(cal, dict) or not cal.get('lines'):
            return cal, True
        references = {line.get('reference_frame') for line in cal['lines']}
        if (not cal.get('geometry_engine_version') or cal.get('space', 'source') != 'source'
                or len(references) != 1 or None in references):
            return cal, False
        reference, = references
        motion = saved_camera_motion(camera)
        reference_pose = motion.matrix(reference)
        if not np.isfinite(inverse_camera_matrices([reference_pose], strict=True)).all():
            return cal, False
        if fixed_source_scale_binding(cal) is not None:
            # Reuse the original source-picture mapping; do not refit or rotate
            # it merely because the route from other frames has changed.
            fitted = copy.deepcopy(cal)
            fitted['camera_geometry_fingerprint'] = camera_geometry_fingerprint(camera)
            return fitted, True
        timeline = self.geometry_timeline()
        lines = []
        for line in cal['lines']:
            raw = line.get('raw_observations', [])
            if len(raw) != len(line['points']) or not all(raw):
                return cal, False
            for observation in raw:
                if any(observation.get(key) and timeline.get(key) and observation[key] != timeline[key]
                       for key in ('width', 'height', 'video_sample_sha256')):
                    return cal, False
                times = timeline['pts_us']
                if observation.get('timestamp_source') == 'pts' and (
                        not times or not 1 <= observation['frame'] <= len(times)
                        or times[observation['frame'] - 1] != observation.get('source_observation_pts')):
                    return cal, False
            pixels = motion.to_reference([r['frame'] for r in raw], [r['source_px'] for r in raw])
            points = transform_points_homography(pixels, reference_pose)
            if not np.isfinite(points).all():
                return cal, False
            updated = normalize_line(dict(line, points=points.tolist(), raw_click_points=points.tolist()))
            if updated is None or len(updated['points']) != len(raw):
                return cal, False
            lines.append(updated)
        try:
            fitted = self.refit_scale_evidence(cal, lines)
        except (ValueError, ArithmeticError, np.linalg.LinAlgError):
            return cal, False
        if fitted is None:
            return cal, False
        fitted['camera_geometry_fingerprint'] = camera_geometry_fingerprint(camera)
        for name in ('excluded_lines', 'original_constraints', 'fit_tolerances'):
            if name in cal:
                fitted[name] = copy.deepcopy(cal[name])
        return fitted, True

    def open_geometry_review(self, mode=None, report=None):
        from ui.geometry_review import GeometryReviewDialog
        existing = getattr(self, '_geometry_review_dialog', None)
        if existing is not None:
            if existing.owns_project():
                if mode is not None:
                    existing.select_model(mode)
                existing.show()
                existing.raise_()
                if existing.signature != existing.evidence_key():
                    existing.recalculate()
                return existing
            existing.reject()
        if mode is None:
            mode = (self.scale_model_combo.currentData() if self.scale_edit_active
                    else saved_scale_mode(self.current_committed_scale_calibration()))
        dialog = GeometryReviewDialog(self, mode, report)
        self._geometry_review_dialog = dialog
        dialog.mode_changed()
        dialog.show()
        dialog.recalculate()
        return dialog

    def preview_geometry(self):
        dialog = getattr(self, '_geometry_review_dialog', None)
        if dialog is not None and dialog.owns_project() and dialog.preview is not None:
            if dialog.signature == dialog.evidence_key():
                return dialog.preview
        return None

    def current_display_scale_calibration(self):
        review = self.preview_geometry()
        return review['calibration'] if review is not None else self.current_committed_scale_calibration()

    def refresh_geometry_review_preview(self):
        self.refresh_scale_bar_overlay()
        if not self._closing:
            self.refresh_display()

    def review_ruler_scale(self, options=None, *, suggested=None):
        mode = self.scale_model_combo.currentData()
        if options is None:
            return self.open_geometry_review()
        cal, _ = self.solve_scale_review('restricted' if options['mode'] else 'ruler_1d', options)
        if cal is not None:
            self.preview_reviewed_scale(cal)
        return cal

    def review_planar_scale(self, *, interactive=False):
        if interactive:
            model = self.scale_model_combo.currentData()
            return self.open_geometry_review(model if model in ('uniform', 'affine', 'homography', 'restricted', 'ruler_1d') else 'auto')
        calibration, _ = self.solve_scale_review('auto')
        if calibration is not None:
            self.preview_reviewed_scale(calibration)
        return calibration

    def review_fixed_scale_field(self, *, interactive=False):
        if interactive:
            return self.open_geometry_review('local_field')
        calibration, _ = self.solve_scale_review('local_field')
        if calibration is not None:
            self.preview_reviewed_scale(calibration)
        return calibration

    def preview_reviewed_scale(self, calibration):
        calibration['camera_geometry_fingerprint'] = self.scale_camera_fingerprint()
        self._scale_reviewed_calibration = (self.scale_evidence_signature(), calibration)
        self._scale_domain_preview = self.scale_domain_preview(calibration)
        self.set_scale_field_text(calibration)
        self.update_scale_status_labels()
        self.refresh_scale_bar_overlay()

    def scale_domain_preview(self, calibration):
        if not (calibration.get('measurement_roi_px') or calibration.get('field_domain_px')):
            return None
        rows = self.session.working_df
        if rows.empty or not {'frame', 'x', 'y'} <= set(rows.columns):
            return None
        sampled = rows.iloc[np.linspace(0, len(rows) - 1, min(256, len(rows)), dtype=int)]
        points = sampled[['x', 'y']].to_numpy(dtype=float)
        camera = self.trail_camera_motion()
        if camera is not None:
            points = camera.to_reference(sampled['frame'].to_numpy(dtype=int), points)
            points = transform_points_homography(points, camera.matrix(self.scale_reference_frame()))
        valid = np.isfinite(points).all(axis=1)
        inside = calibration_measurement_domain(calibration, points)
        return int((valid & ~inside).sum()), int(valid.sum())

    def refresh_scale_drag_preview(self) -> None:
        if self._scale_drag_active:
            self.refresh_metric_grid_overlay(preview=True)

    def refresh_scale_drag_full(self) -> None:
        if not self._scale_drag_active:
            return
        calibration = self.scale_pending_calibration()
        self.set_scale_field_text(calibration)
        self.refresh_scale_bar_overlay()

    def set_scale_field_text(self, calibration: Any) -> None:
        if not hasattr(self, "point_scale_edit"):
            return
        text = calibration_display_text(calibration)
        self.point_scale_edit.blockSignals(True)
        self.point_scale_edit.setText(text)
        self.point_scale_edit.blockSignals(False)

    def scale_text_edited(self, _text: str) -> None:
        if self.scale_edit_active:
            self.scale_text_user_dirty = True

    def update_scale_status_labels(self) -> None:
        if not hasattr(self, "scale_metric_status_label"):
            return
        active = self.current_committed_scale_calibration()
        review = self.preview_geometry()
        calibration = (review['calibration'] if review is not None else
                       self.scale_pending_calibration() if self.scale_edit_active else active)
        if not self.scale_edit_active:
            with QSignalBlocker(self.scale_model_combo):
                self.scale_model_combo.setCurrentIndex(self.scale_model_combo.findData(saved_scale_mode(active)))
            self.review_scale_btn.setEnabled(bool(calibration_lines(active)) and
                (not isinstance(active, dict) or active.get('space', 'source') == 'source'))
        diag = calibration_diagnostics(calibration)
        typ = calibration_type(calibration)
        engine = calibration.get('geometry_engine_version') if isinstance(calibration, dict) else None
        model_name = {'uniform': 'Uniform', 'ruler_1d': 'Ruler 1D', 'affine': 'Affine',
                      'homography': 'Homography', 'local_field': 'Local field'}.get(typ, typ)
        if engine == 'restricted-ruler-v2':
            model_name = 'Ruler-based 2D'
        absolute = bool(diag.get("absolute_scale", False) or isinstance(calibration, (float, int)))
        ar = safe_int(diag.get("affine_rank"), 0) or 0
        hr = safe_int(diag.get("homography_rank"), 0) or 0
        one_d = "2/2 ✓" if typ == "projective_1d" else ("1/2" if absolute and ar < 2 else "—")
        metric = tr(
            "Scale metric: Abs {v0} | 1D proj. {v1} | Affine {v2}/3{v3} | Homography {v4}/5{v5} | Selected: {v6}",
            v0='✓' if absolute else '✗', v1=one_d, v2=ar, v3='', v4=hr, v5='', v6=tr(model_name),
        )
        summary = tr('Scale metric: {v0}', v0=tr(model_name))
        if typ in ('projective_1d', 'local_field') and not engine:
            summary = tr('Scale metric: {v0} (legacy)', v0=tr(model_name))
        if self.scale_edit_active:
            obs = self.geometry_observation((0, 0))
            summary = tr('{v0} · F{v1} · {v2} µs · Ref {v3}', v0=summary, v1=obs['frame'],
                         v2=obs['source_observation_pts'], v3=self.scale_reference_frame())
        if review is not None:
            summary = tr('Preview: {model} · Active: {active}', model=self.scale_model_name(calibration),
                         active=self.scale_model_name(active))
        self.scale_metric_status_label.setText(summary)
        n_lines = safe_int(diag.get("line_count"), 0) or 0
        n_lengths = safe_int(diag.get("length_count"), 0) or 0
        n_angles = safe_int(diag.get("angle_count"), 0) or 0
        condition = str(diag.get("condition", "—") or "—")
        self.scale_condition_label.setText(tr('Condition: {v0}', v0=tr(condition)))
        if self.scale_revision_stale(calibration):
            need = "Camera evidence changed. Review and apply Scale again."
        elif typ == "ruler_1d":
            need = "along-ruler distances only; supply cross-axis evidence for a plane"
        elif typ == "scale_evidence":
            need = "observations saved without an accepted measurement model"
        elif diag.get('fit_status') == 'assumed_cross_axis':
            need = "conditional plane within the declared rectangle"
        elif not absolute:
            need = "add an absolute segment length"
        elif typ == "projective_1d":
            need = "cross-axis evidence for 2D measurement"
        elif typ == "local_field":
            need = ('exploratory fixed field; independent planar evidence required'
                    if diag.get('fit_status') == 'exploratory_fixed_field'
                    else 'legacy local field; review incompatible or missing planar constraints')
        elif typ == "uniform" and ar < 3:
            extra = tr('Full affine: {count} more independent constraints', count=3-ar)
            if ar >= 1:
                extra = join_text(' ', [extra, tr('(another direction length or a real angle)')])
            need = tr('Current model is complete; optional upgrade: {detail}', detail=extra)
        elif typ == "affine" and hr < 5:
            need = tr('Current affine model is complete; Homography needs {count} more independent projective constraints (optional)', count=5-hr)
        elif condition == "Weak" or diag.get("validation_level") in ("conditional_minimum_constraints", "conditional_uncertain_validation"):
            need = "fit available, but independent validation is limited; keep valid constraints and check the ROI"
        elif condition in {"Poor", "Degenerate"}:
            need = "none required; adding another direction/position would improve numerical conditioning"
        else:
            need = "none; metric definition complete"
        self.scale_need_label.setText(tr('Next: {v0}', v0=tr(need)))
        details = [
            summary, metric,
            tr('Inputs: {v0} lines · {v1} lengths · {v2} angles | Need: {v3}',
               v0=n_lines, v1=n_lengths, v2=n_angles, v3=tr(need)),
            help_message('operations.scale.diagnostic', v0=typ),
            help_message('operations.scale.diagnostic_2', v0=n_lines),
            help_message('operations.scale.diagnostic_3', v0=n_lengths),
            help_message('operations.scale.diagnostic_4', v0=n_angles),
            help_message('operations.scale.diagnostic_5', v0=ar),
            help_message('operations.scale.diagnostic_6', v0=hr),
            help_message('operations.scale.diagnostic_7', v0=tr(condition)),
        ]
        for key in ('measurement_roi_px', 'field_domain_px', 'reviewed_roi_px'):
            if isinstance(calibration, dict) and calibration.get(key) is not None:
                details.append(tr('Measurement rectangle in Scale reference pixels') + ' ' + str(calibration[key]))
        if isinstance(calibration, dict) and calibration.get('cross_scale_basis'):
            details.append(calibration['cross_scale_basis'])
        reviewed = self._scale_reviewed_calibration if self.scale_edit_active else None
        coverage = getattr(self, '_scale_domain_preview', None)
        if reviewed is not None and reviewed[0] == self.scale_evidence_signature() and coverage is not None:
            outside, valid = coverage
            if valid:
                details.append(tr('Outside measurement rectangle in sampled centres')
                               + f' {outside}/{valid} ({outside / valid:.1%})')
        candidate_labels = {
            'insufficient_rank': 'insufficient independent constraints',
            'invalid_evidence_prediction': 'invalid constraint projection',
            'mean_length_residual': 'mean length residual exceeds tolerance',
            'maximum_angle_residual': 'maximum angle residual exceeds tolerance',
        }
        for model, candidate in diag.get('candidates', {}).items():
            reasons = candidate.get('rejection_reasons', [])
            if reasons:
                details.append(tr('{model} · Rank {rank}/{required} · {reason}', model=tr(model.capitalize()),
                    rank=candidate['rank'], required=candidate['required_rank'],
                    reason=join_text(', ', [tr(candidate_labels.get(reason, reason)) for reason in reasons])))
            for item in candidate.get('angle_residuals', []):
                if 'error_deg' in item:
                    details.append(f'{model.capitalize()} · {item["line_a"]} / {item["line_b"]} · {item["error_deg"]:+.3f}°')
            for item in candidate.get('cv_length_predictions', []):
                details.append(f'{model.capitalize()} · {item["line"]} · '
                               f'{item["expected_cm"]:.3g} → {item["predicted_cm"]:.3g} cm')
        lines = calibration.get("lines", []) if isinstance(calibration, dict) else []
        for index, line in enumerate(lines, 1):
            frame = line.get("placement_frame", line.get("reference_frame"))
            if frame is not None:
                details.append(help_message('operations.scale.line_frame', v0=line.get('id', f'L{index}'), v1=frame))
        if math.isfinite(safe_float(diag.get("condition_number"), math.nan)):
            details.append(help_message('operations.scale.diagnostic_11', v0=safe_float(diag.get('condition_number'))))
        if math.isfinite(safe_float(diag.get("fit_rms_cm"), math.nan)):
            details.append(help_message('operations.scale.diagnostic_12', v0=safe_float(diag.get('fit_rms_cm'))))
        if math.isfinite(safe_float(diag.get("max_abs_length_error_cm"), math.nan)):
            details.append(help_message('operations.scale.diagnostic_13', v0=safe_float(diag.get('max_abs_length_error_cm'))))
        if math.isfinite(safe_float(diag.get("angle_rms_deg"), math.nan)):
            details.append(help_message('operations.scale.diagnostic_14', v0=safe_float(diag.get('angle_rms_deg'))))
        cv_mean = safe_float(diag.get("cv_length_error_pct"), math.nan)
        cv_max = safe_float(diag.get("cv_max_length_error_pct"), math.nan)
        details.append(help_message('operations.scale.diagnostic_8', v0=cv_mean) if math.isfinite(cv_mean) else help_message('operations.scale.diagnostic_9'))
        if math.isfinite(cv_max):
            details.append(help_message('operations.scale.diagnostic_15', v0=cv_max))
        details.append(help_message('operations.scale.diagnostic_10'))
        tip = join_text("\n", details)
        set_help(self.scale_condition_label, tip)
        set_help(self.scale_metric_status_label, tip)
        set_help(self.scale_need_label, tip)

    def begin_scale_edit(self) -> None:
        if self.scale_edit_active:
            return
        baseline = calibration_to_json_value(
            self.current_committed_scale_calibration(),
            getattr(self.session, "scale_px_per_cm", math.nan),
        )
        self.scale_edit_baseline = copy.deepcopy(baseline)
        self.scale_pending_bars = calibration_lines(baseline)
        self._scale_used_line_ids = {str(bar['id']) for bar in self.scale_pending_bars}
        for line in self.scale_pending_bars:
            if line.pop('legacy_total_length_only_cm', None) is not None:
                line.pop('lengths_cm', None)
        self.scale_pending_constraints = calibration_constraints(baseline)
        if isinstance(baseline, dict) and baseline.get('excluded_lines'):
            self.scale_pending_bars.extend(copy.deepcopy(baseline['excluded_lines']))
            self._scale_used_line_ids.update(str(bar['id']) for bar in baseline['excluded_lines'])
            self.scale_pending_constraints = copy.deepcopy(baseline.get('original_constraints', self.scale_pending_constraints))
        if isinstance(baseline, dict):
            self.scale_pending_space = str(baseline.get("space", "source") or "source")
        else:
            self.scale_pending_space = self.current_scale_storage_space()
        if self.scale_pending_space == "source":
            self.scale_pending_bars = self.scale_lines_at_reference(self.scale_pending_bars)
        self._excluded_scale_ids = {bar['id'] for bar in baseline.get('excluded_lines', [])} if isinstance(baseline, dict) else set()
        self.update_scale_exclusion_tip()
        dialog = getattr(self, '_geometry_review_dialog', None)
        chosen = (dialog.model.currentData() if dialog is not None and dialog.owns_project() else None)
        if chosen not in SCALE_MODE_KEYS:
            chosen = saved_scale_mode(baseline)
        with QSignalBlocker(self.scale_model_combo):
            self.scale_model_combo.setCurrentIndex(self.scale_model_combo.findData(chosen))
        self.scale_model_combo.setEnabled(self.scale_pending_space == 'source')
        self.scale_exclude_btn.setEnabled(self.scale_pending_space == 'source')
        self._scale_edit_start_evidence = self.scale_evidence_signature()
        self._scale_edit_camera_fingerprint = self.scale_camera_fingerprint()
        self._scale_reviewed_calibration = None
        self.review_scale_btn.setEnabled(self.scale_pending_space == 'source')
        self.scale_selected_point = None
        self.scale_selected_lines = []
        self.scale_text_user_dirty = False
        self.scale_edit_active = True
        self.geometry_revision_button.setEnabled(False)
        self.close_scale_segment_editor()
        if hasattr(self, "point_scale_edit"):
            self.point_scale_edit.setReadOnly(False)
            self.set_scale_field_text(baseline)
            self.point_scale_edit.setFocus()
            self.point_scale_edit.selectAll()
        if hasattr(self, "apply_point_scale_btn"):
            self.apply_point_scale_btn.blockSignals(True)
            self.apply_point_scale_btn.setChecked(True)
            self.apply_point_scale_btn.setText(tr("Apply"))
            self.apply_point_scale_btn.blockSignals(False)
        if hasattr(self, "add_scale_bar_btn"):
            self.add_scale_bar_btn.setEnabled(True)
        self.refresh_scale_bar_overlay()
        self.update_scale_status_labels()
        self.statusBar().showMessage(tr("Scale calibration edit mode: Apply commits all changes as one History operation."))

    def finish_scale_edit_ui(self) -> None:
        report = getattr(self.session, 'geometry_revision', None)
        self.geometry_revision_button.setEnabled(bool(report and report.get('status') != 'current'))
        self.scale_model_combo.setEnabled(False)
        self.scale_exclude_btn.setEnabled(False)
        self.close_scale_segment_editor()
        self._scale_reviewed_calibration = None
        self.delete_scale_bar_btn.setEnabled(False)
        self.scale_edit_active = False
        self.scale_edit_baseline = None
        self.scale_pending_bars = []
        self.scale_pending_constraints = []
        self.scale_selected_point = None
        self.scale_selected_lines = []
        self.scale_text_user_dirty = False
        self.close_scale_angle_editor()
        if hasattr(self, "point_scale_edit"):
            self.point_scale_edit.setReadOnly(True)
            self.set_scale_field_text(self.current_committed_scale_calibration())
        if hasattr(self, "apply_point_scale_btn"):
            self.apply_point_scale_btn.blockSignals(True)
            self.apply_point_scale_btn.setChecked(False)
            self.apply_point_scale_btn.setText(tr("Edit"))
            self.apply_point_scale_btn.blockSignals(False)
        if hasattr(self, "add_scale_bar_btn"):
            self.add_scale_bar_btn.setEnabled(False)
        self.refresh_scale_bar_overlay()
        self.update_scale_status_labels()

    def cancel_scale_edit(self) -> None:
        if not self.scale_edit_active:
            return
        self.finish_scale_edit_ui()
        dialog = getattr(self, '_geometry_review_dialog', None)
        if dialog is not None and dialog.owns_project():
            dialog.select_model('saved')
        self.statusBar().showMessage(tr("Scale calibration changes cancelled."), 4000)

    def scale_model_changed(self):
        self._scale_reviewed_calibration = None
        dialog = getattr(self, '_geometry_review_dialog', None)
        if self.scale_edit_active and dialog is not None and dialog.owns_project():
            chosen = self.scale_model_combo.currentData()
            if chosen in SCALE_MODE_KEYS and chosen != dialog.model.currentData():
                dialog.select_model(chosen)
            else:
                dialog.schedule()

    def scale_evidence_changed(self):
        """Invalidate the reviewed draft and debounce the open review, without changing model."""
        self._scale_reviewed_calibration = None
        dialog = getattr(self, '_geometry_review_dialog', None)
        if dialog is not None and dialog.owns_project():
            dialog.schedule()

    def update_scale_exclusion_tip(self):
        tip = tr('Exclude or restore selected ruler')
        if self._excluded_scale_ids:
            tip = tr('{v0} · {v1}', v0=tip, v1=', '.join(sorted(self._excluded_scale_ids)))
        set_help(self.scale_exclude_btn, tip)

    def toggle_scale_exclusion(self):
        selected = set(self.scale_selected_lines)
        if self.scale_selected_point is not None:
            selected.add(self.scale_selected_point[0])
        for index in selected:
            self._excluded_scale_ids.symmetric_difference_update({self.scale_pending_bars[index]['id']})
        self.scale_evidence_changed()
        self.update_scale_exclusion_tip()
        self.refresh_scale_bar_overlay()

    def apply_scale_edit(self) -> bool:
        if not self.scale_edit_active:
            return False
        dialog = getattr(self, '_geometry_review_dialog', None)
        # Deleting the last ruler is explicit: either enter a new numeric
        # ratio, or confirm removing the metric model. Never resurrect it.
        if (not self.scale_pending_bars and calibration_lines(self.scale_edit_baseline)
                and not self.scale_text_user_dirty):
            answer = QMessageBox.question(self, tr('Remove Scale?'),
                tr('All rulers were deleted. Remove the metric calibration and keep pixel coordinates?'),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return False
            if self.commit_geometry_selection(dict(calibration=None), getattr(self.session, 'geometry_revision', None)):
                if dialog is not None and dialog.owns_project():
                    dialog.accept()
                return True
            return False
        if (dialog is not None and dialog.owns_project() and dialog.model.currentData() != 'saved'
                and not self.scale_text_user_dirty):
            return dialog.apply_choice()
        if self.scale_text_user_dirty:
            value = safe_float(self.point_scale_edit.text(), math.nan)
            if not math.isfinite(value) or value <= 0:
                QMessageBox.warning(
                    self,
                    tr("Invalid scale"),
                    tr("Scale must be a positive number in pixels per centimetre. "
                    "A variable Scale range cannot be edited directly; edit its scale bar instead."),
                )
                return False
            if self.scale_pending_bars or self.scale_pending_constraints:
                answer = QMessageBox.question(
                    self,
                    tr("Replace scale calibration?"),
                    tr("Setting a single numeric Scale will remove all Scale lines and real-angle constraints. Continue?"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    self.set_scale_field_text(self.scale_pending_calibration())
                    self.scale_text_user_dirty = False
                    return False
                self.scale_pending_bars = []
                self.scale_pending_constraints = []
                self.scale_selected_point = None
                self.scale_selected_lines = []
            calibration: Any = dict(type='uniform', mean=float(value), geometry_engine_version='uniform-v2',
                                    uniform_basis='user_declared_uniform', measurement_roi_px=self.scale_review_rectangle()[1])
        else:
            reviewed = self._scale_reviewed_calibration
            current_review = reviewed is not None and reviewed[0] == self.scale_evidence_signature()
            if not current_review and (self.scale_revision_stale(self.scale_edit_baseline)
                                       or self._scale_edit_camera_fingerprint != self.scale_camera_fingerprint()):
                self.open_geometry_review(self.scale_model_combo.currentData())
                return False
            calibration = self.scale_pending_calibration()
            if (not current_review and self.scale_pending_space == 'source' and self.scale_pending_bars
                    and self.scale_evidence_signature() != self._scale_edit_start_evidence):
                mode = self.scale_model_combo.currentData()
                self.open_geometry_review(mode)
                return False
        calibration = normalize_calibration(
            calibration,
            getattr(self.session, "scale_px_per_cm", math.nan),
        )
        mean = calibration_mean_scale(calibration, math.nan)
        if calibration is None or not math.isfinite(mean) or mean <= 0:
            QMessageBox.warning(self, tr("Invalid scale"), tr("The current Scale calibration does not define a valid positive px/cm scale."))
            return False
        new_payload = calibration_to_json_value(calibration, mean)
        if isinstance(new_payload, dict) and new_payload.get('geometry_engine_version') and new_payload.get('lines'):
            new_payload['camera_geometry_fingerprint'] = self.scale_camera_fingerprint()
        old_payload = calibration_to_json_value(
            self.scale_edit_baseline,
            getattr(self.session, "scale_px_per_cm", math.nan),
        )
        if compact_scale_json(new_payload) == compact_scale_json(old_payload):
            self.finish_scale_edit_ui()
            self.statusBar().showMessage(tr("Scale calibration unchanged."), 3000)
            return True
        report = getattr(self.session, 'geometry_revision', None)
        revision = report if (report and report.get('status') != 'current' and self.session.annotation_path
                              and isinstance(new_payload, dict) and new_payload.get('geometry_engine_version')) else None
        applied = self.commit_geometry_selection(dict(calibration=new_payload), revision)
        if applied and dialog is not None and dialog.owns_project():
            dialog.accept()
        return applied

    def next_scale_line_id(self) -> str:
        used = set(getattr(self, '_scale_used_line_ids', ())) | {str(line.get("id", "")) for line in self.scale_pending_bars}
        index = max((int(name[1:]) for name in used if name.startswith('L') and name[1:].isdigit()), default=0) + 1
        identity = f'L{index}'
        self._scale_used_line_ids = used | {identity}
        return identity

    @staticmethod
    def scale_length_map(line: dict[str, Any]) -> dict[int, float]:
        result: dict[int, float] = {}
        points = list(line.get("points", []) or [])
        raw = line.get("lengths_cm", []) or []
        # Accept legacy dense lists during migration.
        if raw and not any(isinstance(item, dict) for item in raw):
            for idx, value in enumerate(raw[: max(0, len(points) - 1)]):
                cm = safe_float(value, math.nan)
                if math.isfinite(cm) and cm > 0:
                    result[idx] = float(cm)
            return result
        for item in raw:
            if not isinstance(item, dict):
                continue
            idx = safe_int(item.get("segment"), None)
            cm = safe_float(item.get("cm"), math.nan)
            if idx is not None and 0 <= idx < len(points) - 1 and math.isfinite(cm) and cm > 0:
                result[int(idx)] = float(cm)
        return result

    @staticmethod
    def write_scale_length_map(line: dict[str, Any], values: dict[int, float]) -> None:
        valid = [
            {"segment": int(idx), "cm": float(cm)}
            for idx, cm in sorted(values.items())
            if math.isfinite(float(cm)) and float(cm) > 0
        ]
        if valid:
            line["lengths_cm"] = valid
        else:
            line.pop("lengths_cm", None)
        line.pop("segments_cm", None)
        line.pop("fit", None)

    def can_pin_scale_bar(self) -> bool:
        return (
            self.scale_edit_active
            and len(self.scale_pending_bars) == 1
            and not self.scale_pending_constraints
            and self.scale_pending_space == "source"
            and ('reference_frame' not in self.scale_pending_bars[0]
                 or self.scale_pending_bars[0]['reference_frame'] != (self.camera_geometry_reference_frame() or 1))
            and self.camera_expanded_canvas_enabled()
        )

    def pin_scale_bar(self) -> None:
        if not self.can_pin_scale_bar():
            return
        bar = self.scale_pending_bars[0]
        frame = bar.get("reference_frame", self.current_frame)
        if not 1 <= frame <= self.session.max_frame:
            frame = self.current_frame
        reference = self.camera_geometry_reference_frame() or 1
        matrix = self.camera_reference_matrix(frame, reference, expanded=False)
        points = [self.camera_canvas_transform_point(matrix, x, y) for x, y in bar["points"]]
        raw_clicks = [self.camera_canvas_transform_point(matrix, x, y)
                      for x, y in bar.get('raw_click_points', bar['points'])]
        if any(point is None or not all(map(math.isfinite, point)) for point in points + raw_clicks):
            self.statusBar().showMessage(tr("The scale bar cannot be mapped to the canvas at this frame."), 5000)
            return
        self.close_scale_segment_editor()
        self.close_scale_angle_editor()
        bar["points"] = [list(point) for point in points]
        if 'raw_click_points' in bar:
            bar['raw_click_points'] = [list(point) for point in raw_clicks]
        bar.setdefault("placement_frame", frame)
        bar["reference_frame"] = reference
        self.scale_pending_space = "source"
        self.scale_text_user_dirty = False
        self.set_scale_field_text(self.scale_pending_calibration())
        self.update_scale_status_labels()
        self.refresh_scale_bar_overlay()

    def add_scale_bar(self) -> None:
        if not self.scale_edit_active:
            return
        if not self.scale_pending_bars:
            self.scale_pending_space = self.current_scale_storage_space()
        geometry = self.camera_canvas_geometry() if self.scale_pending_space == "camera_canvas" else None
        width, height = (geometry["width"], geometry["height"]) if geometry else self.session.annotation_view_size()
        cx = width / 2.0
        top = height / 4.0
        bottom = top + height / 2.0
        # New calibration lines intentionally have no default real length.
        reference = self.scale_reference_frame()
        points = [[cx, top], [cx, bottom]]
        observations = [self.geometry_observation(p) for p in points]
        if self.scale_pending_space == "source":
            projected = [self.scale_space_point_from_source(x, y) for x, y in points]
            if any(p is None for p in projected):
                self.statusBar().showMessage(tr('Source frame · registration unavailable'))
                return
            points = [list(p) for p in projected]
        self.scale_pending_bars.append(
            {"id": self.next_scale_line_id(), "points": points, "role": "metric_ruler",
             "reference_frame": reference, "placement_frame": int(self.current_frame),
             "created_frame": int(self.current_frame), "last_edited_frame": int(self.current_frame),
             "created_timestamp_us": observations[0]["source_observation_pts"],
             "raw_observations": observations if self.scale_pending_space == "source" else []}
        )
        self.scale_selected_point = None
        self.scale_selected_lines = []
        self.scale_text_user_dirty = False
        self.set_scale_field_text(self.scale_pending_calibration())
        self.update_scale_status_labels()
        self.refresh_scale_bar_overlay()

    def scale_line_point_fractions(self, bar_index: int) -> list[float]:
        """Return endpoint-chord fractions for every point on one straight line."""
        if not (0 <= int(bar_index) < len(self.scale_pending_bars)):
            return []
        pts = np.asarray(self.scale_pending_bars[int(bar_index)].get("points", []), dtype=float)
        if pts.ndim != 2 or len(pts) < 2:
            return []
        a, b = pts[0], pts[-1]
        d = b - a
        denom = float(np.dot(d, d))
        if denom <= 1e-12:
            return [0.0 if i == 0 else 1.0 if i == len(pts)-1 else i/max(1,len(pts)-1) for i in range(len(pts))]
        result = [float(np.dot(p-a, d)/denom) for p in pts]
        result[0], result[-1] = 0.0, 1.0
        return result

    def scale_reline_middle_points(self, bar_index: int, fractions: list[float] | None = None) -> None:
        """Keep all middle points exactly on the endpoint-defined straight line."""
        if not (0 <= int(bar_index) < len(self.scale_pending_bars)):
            return
        line = self.scale_pending_bars[int(bar_index)]
        points = [list(map(float, p[:2])) for p in list(line.get("points", []) or []) if isinstance(p, (list, tuple)) and len(p) >= 2]
        if len(points) < 2:
            return
        a = np.asarray(points[0], dtype=float); b = np.asarray(points[-1], dtype=float)
        d = b-a; denom=float(np.dot(d,d))
        if denom <= 1e-12:
            return
        if fractions is None or len(fractions) != len(points):
            fractions = [float(np.dot(np.asarray(p)-a,d)/denom) for p in points]
            fractions[0], fractions[-1] = 0.0, 1.0
        eps = min(1e-5, 0.1/max(2,len(points)))
        ts=list(map(float,fractions)); ts[0],ts[-1]=0.0,1.0
        for i in range(1,len(ts)-1):
            lo=ts[i-1]+eps; hi=1.0-eps*(len(ts)-1-i)
            ts[i]=min(max(ts[i],lo),hi)
        for i in range(len(ts)-2,0,-1):
            lo=eps*i; hi=ts[i+1]-eps
            ts[i]=min(max(ts[i],lo),hi)
        line["points"] = [[float((a+t*d)[0]), float((a+t*d)[1])] for t in ts]
        line.pop("fit", None)

    def scale_project_middle_point(self, bar_index: int, point_index: int, x: float, y: float) -> tuple[float, float] | None:
        """Project one middle point onto its ruler and keep point order."""
        if not (0 <= int(bar_index) < len(self.scale_pending_bars)):
            return None
        points = [list(map(float,p[:2])) for p in self.scale_pending_bars[int(bar_index)].get("points", [])]
        if not (0 < int(point_index) < len(points)-1):
            return float(x), float(y)
        a=np.asarray(points[0],float); b=np.asarray(points[-1],float); d=b-a
        denom=float(np.dot(d,d))
        if denom <= 1e-12:
            return None
        target=np.asarray([float(x),float(y)],float)
        t=float(np.dot(target-a,d)/denom)
        # Clamp between adjacent points so middle points cannot cross.
        def frac(p): return float(np.dot(np.asarray(p,float)-a,d)/denom)
        prev_t=frac(points[point_index-1]); next_t=frac(points[point_index+1])
        margin=max(1e-6, 0.25/math.sqrt(denom))  # roughly 0.25 image pixel
        lo=min(prev_t,next_t)+margin; hi=max(prev_t,next_t)-margin
        if hi < lo:
            t=0.5*(prev_t+next_t)
        else:
            t=min(max(t,lo),hi)
        q=a+t*d
        return float(q[0]),float(q[1])

    def move_scale_point_to(self, bar_index: int, point_index: int, x: float, y: float, *, interactive: bool = False, source_point=None) -> bool:
        """Move an endpoint freely or a middle point along the straight ruler."""
        if not self.scale_edit_active or not (0 <= int(bar_index) < len(self.scale_pending_bars)):
            return False
        line=self.scale_pending_bars[int(bar_index)]
        points=[list(map(float,p[:2])) for p in list(line.get("points",[]) or [])]
        original_points = copy.deepcopy(points)
        if not (0 <= int(point_index) < len(points)):
            return False
        raw = copy.deepcopy(line.get('raw_click_points', original_points))
        is_middle = 0 < int(point_index) < len(points)-1
        if is_middle:
            q=self.scale_project_middle_point(int(bar_index),int(point_index),float(x),float(y))
            if q is None:
                return False
            points[int(point_index)] = [float(q[0]),float(q[1])]
            line["points"] = points
        else:
            fractions=self.scale_line_point_fractions(int(bar_index))
            target = [float(x), float(y)]
            points[int(point_index)] = target
            line["points"] = points
            self.scale_reline_middle_points(int(bar_index), fractions)
        if line["points"] != original_points or raw[int(point_index)] != [float(x), float(y)]:
            line["last_edited_frame"] = int(self.current_frame)
            line.setdefault("created_frame", line.get("placement_frame", int(self.current_frame)))
            line["placement_frame"] = int(self.current_frame)
            raw[int(point_index)] = [float(x), float(y)]
            if not is_middle:
                raw[1:-1] = copy.deepcopy(line['points'][1:-1])
            line['raw_click_points'] = raw
            if self.scale_pending_space == 'source':
                evidence = line.setdefault('raw_observations', [None] * len(points))
                matrix = self.camera_reference_matrix(self.scale_reference_frame(), self.current_frame, expanded=False)
                if source_point is None:
                    source_point = self.camera_canvas_transform_point(matrix, x, y)
                evidence[int(point_index)] = (self.geometry_observation(source_point)
                                              if source_point is not None else None)
                if not is_middle:
                    for idx in range(1, len(points) - 1):
                        source = self.camera_canvas_transform_point(matrix, *line['points'][idx])
                        evidence[idx] = (dict(self.geometry_observation(source), derived='endpoint_move')
                                         if source is not None else None)

        line.pop("fit",None)
        self.scale_text_user_dirty=False
        if interactive:
            self.refresh_scale_bar_overlay(interactive=True)
            self._scale_drag_preview_timer.start()
            self._scale_drag_finalize_timer.start()
        else:
            calibration = self.scale_pending_calibration()
            self.set_scale_field_text(calibration)
            self.refresh_scale_bar_overlay()
        return True

    def begin_scale_point_drag(self, bar_index: int, point_index: int, source_x: float, source_y: float) -> None:
        if not self.scale_edit_active:
            return
        key=(int(bar_index),int(point_index))
        self._scale_drag_was_selected = self.scale_selected_point == key
        self._scale_drag_moved = False
        self._scale_drag_start_source = (float(source_x),float(source_y))
        self._scale_drag_active = True
        self.scale_selected_point = key
        self.scale_selected_lines = []
        self.close_scale_angle_editor()
        self.refresh_scale_bar_overlay()

    def move_scale_point_drag(self, bar_index: int, point_index: int, source_x: float, source_y: float) -> None:
        if not self.scale_edit_active:
            return
        start=getattr(self,"_scale_drag_start_source",(float(source_x),float(source_y)))
        if math.hypot(float(source_x)-float(start[0]),float(source_y)-float(start[1])) > 0.15:
            self._scale_drag_moved=True
        canonical=self.scale_space_point_from_source(float(source_x),float(source_y),space=self.scale_pending_space,frame_id=int(self.current_frame))
        if canonical is None:
            return
        self.move_scale_point_to(
            int(bar_index), int(point_index), float(canonical[0]), float(canonical[1]), interactive=True,
            source_point=(float(source_x), float(source_y)),
        )

    def finish_scale_point_drag(self, bar_index: int, point_index: int, source_x: float, source_y: float) -> None:
        if not self.scale_edit_active:
            return
        key=(int(bar_index),int(point_index))
        moved=bool(getattr(self,"_scale_drag_moved",False))
        was_selected=bool(getattr(self,"_scale_drag_was_selected",False))
        if moved:
            canonical=self.scale_space_point_from_source(float(source_x),float(source_y),space=self.scale_pending_space,frame_id=int(self.current_frame))
            if canonical is not None:
                self.move_scale_point_to(
                    key[0], key[1], float(canonical[0]), float(canonical[1]), interactive=True,
                    source_point=(float(source_x), float(source_y)),
                )
        self._scale_drag_active = False
        self._scale_drag_preview_timer.stop()
        self._scale_drag_finalize_timer.stop()
        if moved:
            # Dropping a middle point near either adjacent point is equivalent
            # to deleting that middle control point.
            if 0 <= key[0] < len(self.scale_pending_bars):
                points=list(self.scale_pending_bars[key[0]].get("points",[]) or [])
                if 0 < key[1] < len(points)-1:
                    p=np.asarray(points[key[1]],float)
                    threshold=10.0/max(0.05,float(self.canvas.display_scale()))
                    if min(float(np.linalg.norm(p-np.asarray(points[key[1]-1],float))),float(np.linalg.norm(p-np.asarray(points[key[1]+1],float)))) <= threshold:
                        self.scale_selected_point=key
                        self.scale_delete_selected_point()
                        return
        elif was_selected:
            self.scale_selected_point=None
            self.refresh_scale_bar_overlay()
            return
        self.scale_selected_point=key if 0 <= key[0] < len(self.scale_pending_bars) else None
        calibration = self.scale_pending_calibration()
        self.set_scale_field_text(calibration)
        self.refresh_scale_bar_overlay()

    def nudge_selected_scale_point(self, dx: int, dy: int) -> bool:
        if not self.scale_edit_active or self.scale_selected_point is None:
            return False
        bi,pi=self.scale_selected_point
        if not (0 <= bi < len(self.scale_pending_bars)):
            return False
        pts=list(self.scale_pending_bars[bi].get("points",[]) or [])
        if not (0 <= pi < len(pts)):
            return False
        p=np.asarray(pts[pi],float)
        if 0 < pi < len(pts)-1:
            a=np.asarray(pts[0],float); b=np.asarray(pts[-1],float); u=b-a
            n=float(np.linalg.norm(u))
            if n <= 1e-12:
                return False
            u=u/n
            key_vec=np.asarray([float(dx),float(dy)],float)
            dot=float(np.dot(key_vec,u))
            if abs(dot) < 1e-9:
                # Arrow nearly perpendicular to the line: use the line
                # direction that has the largest component along that key.
                dot=float(u[0] if dx else u[1] if dy else 0.0)
            if abs(dot) < 1e-9:
                return True
            target=p+u*(1.0 if dot>0 else -1.0)
        else:
            target=p+np.asarray([float(dx),float(dy)],float)
        return self.move_scale_point_to(int(bi),int(pi),float(target[0]),float(target[1]))

    @staticmethod
    def scale_point_segment_projection(
        point: tuple[float, float],
        left: tuple[float, float],
        right: tuple[float, float],
    ) -> tuple[float, float, float, float]:
        px, py = float(point[0]), float(point[1])
        ax, ay = float(left[0]), float(left[1])
        bx, by = float(right[0]), float(right[1])
        dx, dy = bx - ax, by - ay
        denom = dx * dx + dy * dy
        if denom <= 1.0e-12:
            return 0.0, ax, ay, math.hypot(px - ax, py - ay)
        t = ((px - ax) * dx + (py - ay) * dy) / denom
        t_clamped = max(0.0, min(1.0, t))
        qx, qy = ax + t_clamped * dx, ay + t_clamped * dy
        return float(t_clamped), float(qx), float(qy), float(math.hypot(px - qx, py - qy))

    def scale_hit_test(self, x: float, y: float) -> tuple[str, int, int, float, tuple[float, float]] | None:
        bars = self.scale_pending_bars if self.scale_edit_active else calibration_bars(self.current_committed_scale_calibration())
        if not bars:
            return None
        threshold = 12.0 / max(0.05, float(self.canvas.display_scale()))
        best_point: tuple[float, int, int] | None = None
        for bar_index, bar in enumerate(bars):
            points = list(bar.get("points", []) or [])
            for point_index, raw in enumerate(points):
                if not isinstance(raw, (list, tuple)) or len(raw) < 2:
                    continue
                dist = math.hypot(float(x) - float(raw[0]), float(y) - float(raw[1]))
                if dist <= threshold and (best_point is None or dist < best_point[0]):
                    best_point = (dist, bar_index, point_index)
        if best_point is not None:
            _dist, bi, pi = best_point
            raw = bars[bi]["points"][pi]
            return "point", bi, pi, 0.0, (float(raw[0]), float(raw[1]))
        best_segment: tuple[float, int, int, float, tuple[float, float]] | None = None
        for bar_index, bar in enumerate(bars):
            points = list(bar.get("points", []) or [])
            for segment_index in range(max(0, len(points) - 1)):
                left = (float(points[segment_index][0]), float(points[segment_index][1]))
                right = (float(points[segment_index + 1][0]), float(points[segment_index + 1][1]))
                t, qx, qy, dist = self.scale_point_segment_projection((x, y), left, right)
                if dist <= threshold and (best_segment is None or dist < best_segment[0]):
                    best_segment = (dist, bar_index, segment_index, t, (qx, qy))
        if best_segment is None:
            return None
        _dist, bi, si, t, proj = best_segment
        return "segment", bi, si, t, proj

    def scale_delete_selected_lines(self, indices=None) -> bool:
        """Remove whole rulers and dependent angles from the draft, not the saved model."""
        if not self.scale_edit_active:
            return False
        if indices is None:
            indices = set(self.scale_selected_lines)
            if self.scale_selected_point is not None:
                indices.add(self.scale_selected_point[0])
        indices = {i for i in indices if 0 <= i < len(self.scale_pending_bars)}
        if not indices:
            return False
        ids = {str(self.scale_pending_bars[i]['id']) for i in indices}
        self.close_scale_segment_editor()
        self.close_scale_angle_editor()
        self.scale_pending_bars = [bar for i, bar in enumerate(self.scale_pending_bars) if i not in indices]
        self.scale_pending_constraints = [c for c in self.scale_pending_constraints
                                          if not ({str(c.get('line_a')), str(c.get('line_b'))} & ids)]
        self._excluded_scale_ids.difference_update(ids)
        self.scale_selected_lines = []
        self.scale_selected_point = None
        self.scale_text_user_dirty = False
        self.scale_evidence_changed()
        self.update_scale_exclusion_tip()
        self.set_scale_field_text(self.scale_pending_calibration())
        self.refresh_scale_bar_overlay()
        return True

    def scale_delete_selected_point(self) -> bool:
        if not self.scale_edit_active or self.scale_selected_point is None:
            return False
        bar_index, point_index = self.scale_selected_point
        if not (0 <= bar_index < len(self.scale_pending_bars)):
            self.scale_selected_point = None
            return False
        line = self.scale_pending_bars[bar_index]
        points = [list(point) for point in line.get("points", [])]
        lengths = self.scale_length_map(line)
        if not (0 <= point_index < len(points)):
            self.scale_selected_point = None
            return False
        if len(points) <= 2:
            return self.scale_delete_selected_lines({bar_index})
        else:
            new_lengths: dict[int, float] = {}
            if point_index == 0:
                points.pop(0)
                for idx, cm in lengths.items():
                    if idx == 0:
                        continue
                    new_lengths[idx - 1] = cm
            elif point_index == len(points) - 1:
                old_last_seg = len(points) - 2
                points.pop()
                for idx, cm in lengths.items():
                    if idx != old_last_seg:
                        new_lengths[idx] = cm
            else:
                left_idx, right_idx = point_index - 1, point_index
                left_cm, right_cm = lengths.get(left_idx), lengths.get(right_idx)
                points.pop(point_index)
                for idx, cm in lengths.items():
                    if idx < left_idx:
                        new_lengths[idx] = cm
                    elif idx > right_idx:
                        new_lengths[idx - 1] = cm
                # A merged segment is known only when both adjacent real
                # lengths were known; otherwise the new segment remains unknown.
                if left_cm is not None and right_cm is not None:
                    new_lengths[left_idx] = float(left_cm + right_cm)
            line["points"] = points
            if 'raw_observations' in line:
                line['raw_observations'].pop(point_index)
            if 'raw_click_points' in line:
                line['raw_click_points'].pop(point_index)
            self.write_scale_length_map(line, new_lengths)
        self.scale_selected_point = None
        self.scale_text_user_dirty = False
        self.set_scale_field_text(self.scale_pending_calibration())
        self.update_scale_status_labels()
        self.refresh_scale_bar_overlay()
        return True

    def scale_insert_middle_point(self, bar_index: int, segment_index: int, point: tuple[float, float], *, source_point=None) -> bool:
        if not self.scale_edit_active or not (0 <= bar_index < len(self.scale_pending_bars)):
            return False
        line = self.scale_pending_bars[bar_index]
        points = [list(value) for value in line.get("points", [])]
        if not (0 <= segment_index < len(points) - 1):
            return False
        lengths = self.scale_length_map(line)
        points.insert(segment_index + 1, [float(point[0]), float(point[1])])
        new_lengths: dict[int, float] = {}
        for idx, cm in lengths.items():
            if idx < segment_index:
                new_lengths[idx] = cm
            elif idx > segment_index:
                new_lengths[idx + 1] = cm
        # The earlier total does not tell us the two new physical lengths.
        line["points"] = points
        if 'raw_click_points' in line:
            line['raw_click_points'].insert(segment_index + 1, list(point))
        if self.scale_pending_space == 'source':
            evidence = line.setdefault('raw_observations', [None] * (len(points) - 1))
            line.setdefault('created_frame', line.get('placement_frame', int(self.current_frame)))
            line['placement_frame'] = line['last_edited_frame'] = int(self.current_frame)
            evidence.insert(segment_index + 1, self.geometry_observation(source_point)
                            if source_point is not None else None)
        self.write_scale_length_map(line, new_lengths)
        self.scale_selected_point = (bar_index, segment_index + 1)
        self.scale_text_user_dirty = False
        self.set_scale_field_text(self.scale_pending_calibration())
        self.update_scale_status_labels()
        self.refresh_scale_bar_overlay()
        return True

    def close_scale_segment_editor(self) -> None:
        widget = getattr(self, "scale_segment_editor", None)
        if widget is not None:
            try:
                widget.hide()
                widget.deleteLater()
            except Exception:
                pass
        self.scale_segment_editor = None
        self.scale_segment_length_edit = None
        self.scale_segment_direction_only = None
        self.scale_segment_editor_target = None

    def open_scale_segment_editor(self, bar_index: int, segment_index: int, source_x: float, source_y: float) -> None:
        if not self.scale_edit_active or not (0 <= bar_index < len(self.scale_pending_bars)):
            return
        line = self.scale_pending_bars[bar_index]
        points = list(line.get("points", []) or [])
        if not (0 <= segment_index < len(points) - 1):
            return
        lengths = self.scale_length_map(line)
        self.close_scale_segment_editor()
        editor = QFrame(self.canvas)
        editor.setProperty('playbackInputPopup',True)
        editor.setFrameShape(QFrame.Shape.StyledPanel)
        editor.setStyleSheet("QFrame { background: rgba(245,245,245,235); border: 1px solid #777; } QLineEdit { background: white; color: black; } QPushButton { min-width: 24px; }")
        layout = QHBoxLayout(editor)
        layout.setContentsMargins(3, 2, 3, 2)
        layout.setSpacing(3)
        line_edit = QLineEdit(editor)
        set_help(editor, help_message("scale.segment_length"))
        set_help(line_edit, help_message("scale.segment_length"))
        line_edit.setValidator(QDoubleValidator(0.000001, 1000000.0, 6, line_edit))
        if segment_index in lengths:
            line_edit.setText(('{v0:g}').format(v0=float(lengths[segment_index])))
        else:
            line_edit.setPlaceholderText(tr("cm"))
        role = QCheckBox(tr('Direction only'), editor)
        role.setStyleSheet('QCheckBox { color: black; }')
        direction_only = line.get('role') == 'direction_only' or (
            line.get('role') is None and not lengths and
            any(line['id'] in (con['line_a'], con['line_b']) for con in self.scale_pending_constraints))
        role.setChecked(direction_only)
        role.setToolTip(tr('Use this bar for direction or explicit angles. A direction bar supplies no length.'))
        role.toggled.connect(line_edit.setDisabled)
        line_edit.setDisabled(direction_only)
        line_edit.setFixedWidth(76)
        confirm = QPushButton(tr("✓"), editor)
        set_help(confirm, help_message("scale.segment_length"))
        confirm.setFixedWidth(28)
        layout.addWidget(line_edit)
        layout.addWidget(role)
        layout.addWidget(confirm)
        self.scale_segment_editor = editor
        self.scale_segment_length_edit = line_edit
        self.scale_segment_direction_only = role
        self.scale_segment_editor_target = (int(bar_index), int(segment_index))
        widget_pos = self.canvas.video_to_widget_float(float(source_x), float(source_y))
        editor.adjustSize()
        x = max(0, min(self.canvas.width() - editor.width(), int(round(widget_pos.x())) + 8))
        y = max(0, min(self.canvas.height() - editor.height(), int(round(widget_pos.y())) + 8))
        editor.move(x, y)
        confirm.clicked.connect(self.commit_scale_segment_editor)
        line_edit.returnPressed.connect(self.commit_scale_segment_editor)
        editor.show()
        line_edit.setFocus()
        QTimer.singleShot(0,line_edit,lambda:line_edit.setFocus(Qt.FocusReason.OtherFocusReason))
        if line_edit.text():
            line_edit.selectAll()

    def commit_scale_segment_editor(self) -> None:
        target = self.scale_segment_editor_target
        line_edit = self.scale_segment_length_edit
        if target is None or line_edit is None:
            self.close_scale_segment_editor()
            return
        bar_index, segment_index = target
        text = line_edit.text().strip()
        if not (0 <= bar_index < len(self.scale_pending_bars)):
            self.close_scale_segment_editor()
            return
        line = self.scale_pending_bars[bar_index]
        if self.scale_segment_direction_only.isChecked():
            line['role'] = 'direction_only'
        else:
            lengths = self.scale_length_map(line)
            if not text:
                lengths.pop(int(segment_index), None)
            else:
                value = safe_float(text, math.nan)
                if not math.isfinite(value) or value <= 0:
                    QMessageBox.warning(self, tr("Invalid length"), tr("Scale-bar segment length must be a positive value in centimetres, or blank to clear it."))
                    return
                lengths[int(segment_index)] = float(value)
            line['role'] = 'metric_ruler'
            self.write_scale_length_map(line, lengths)
        self.close_scale_segment_editor()
        self.scale_text_user_dirty = False
        self.set_scale_field_text(self.scale_pending_calibration())
        self.update_scale_status_labels()
        self.refresh_scale_bar_overlay()

    def close_scale_angle_editor(self) -> None:
        widget = getattr(self, "scale_angle_editor", None)
        if widget is not None:
            try:
                widget.hide()
                widget.deleteLater()
            except Exception:
                pass
        self.scale_angle_editor = None
        self.scale_angle_edit = None
        self.scale_angle_editor_pair = None

    def scale_line_direction_pair(self, line_index: int, direction: int) -> tuple[np.ndarray, np.ndarray] | None:
        if not (0 <= line_index < len(self.scale_pending_bars)):
            return None
        points = np.asarray(self.scale_pending_bars[line_index].get("points", []), dtype=float)
        if points.ndim != 2 or len(points) < 2:
            return None
        a = points[0] if int(direction) >= 0 else points[-1]
        b = points[-1] if int(direction) >= 0 else points[0]
        vec = b - a
        norm = float(np.linalg.norm(vec))
        if norm <= 1.0e-9:
            return None
        return a, vec / norm

    def scale_pair_existing_constraint(self, first: int, second: int) -> tuple[int, dict[str, Any]] | None:
        if not (0 <= first < len(self.scale_pending_bars) and 0 <= second < len(self.scale_pending_bars)):
            return None
        id_a = str(self.scale_pending_bars[first].get("id", ""))
        id_b = str(self.scale_pending_bars[second].get("id", ""))
        for idx, con in enumerate(self.scale_pending_constraints):
            ca, cb = str(con.get("line_a", "")), str(con.get("line_b", ""))
            if {ca, cb} == {id_a, id_b} and str(con.get("type", "")) == "angle":
                if ca == id_a:
                    return idx, dict(con)
                swapped = dict(con)
                swapped["line_a"], swapped["line_b"] = swapped.get("line_b"), swapped.get("line_a")
                swapped["dir_a"], swapped["dir_b"] = swapped.get("dir_b"), swapped.get("dir_a")
                return idx, swapped
        return None

    def scale_image_angle_deg(self, first: int, second: int, branch: int) -> float:
        pair_a = self.scale_line_direction_pair(first, 1)
        pair_b = self.scale_line_direction_pair(second, 1 if int(branch) == 0 else -1)
        if pair_a is None or pair_b is None:
            return math.nan
        ua, ub = pair_a[1], pair_b[1]
        return math.degrees(math.acos(float(np.clip(np.dot(ua, ub), -1.0, 1.0))))

    def open_scale_angle_editor(self, first: int, second: int) -> None:
        if not self.scale_edit_active:
            return
        if not (0 <= first < len(self.scale_pending_bars) and 0 <= second < len(self.scale_pending_bars)) or first == second:
            return
        self.close_scale_angle_editor()
        existing = self.scale_pair_existing_constraint(first, second)
        current_text = ""
        if existing is not None:
            _idx, con = existing
            self.scale_angle_branch = 0 if int(con.get("dir_b", 1)) >= 0 else 1
            current_text = f"{float(con.get('deg', 0.0)):g}"
        else:
            self.scale_angle_branch = 0
        editor = QFrame(self.canvas)
        editor.setProperty('playbackInputPopup',True)
        editor.setFrameShape(QFrame.Shape.StyledPanel)
        editor.setStyleSheet("QFrame { background: rgba(245,245,245,238); border: 1px solid #777; } QLineEdit { background: white; color: black; } QPushButton { min-width: 24px; }")
        layout = QHBoxLayout(editor)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(4)
        image_label = QLabel(editor)
        real_label = QLabel(tr("Real:"), editor)
        set_help(real_label, help_message("scale.real_angle"))
        angle_edit = QLineEdit(editor)
        set_help(angle_edit, help_message("scale.real_angle"))
        angle_edit.setValidator(QDoubleValidator(0.0001, 179.9999, 6, angle_edit))
        angle_edit.setFixedWidth(70)
        angle_edit.setText(current_text)
        branch_btn = QPushButton(tr("↔"), editor)
        set_help(branch_btn, help_message("scale.angle_branch"))
        branch_btn.setFixedWidth(30)
        confirm = QPushButton(tr("✓"), editor)
        confirm.setFixedWidth(28)
        layout.addWidget(image_label)
        layout.addWidget(real_label)
        layout.addWidget(angle_edit)
        layout.addWidget(QLabel(tr("°"), editor))
        layout.addWidget(branch_btn)
        layout.addWidget(confirm)
        self.scale_angle_editor = editor
        self.scale_angle_edit = angle_edit
        self.scale_angle_editor_pair = (int(first), int(second))

        def refresh_image_label() -> None:
            value = self.scale_image_angle_deg(first, second, self.scale_angle_branch)
            image_label.setText(tr('Image: {value:.2f}°', value=value) if math.isfinite(value) else tr('Image: —'))
            self.refresh_scale_bar_overlay()

        def toggle_branch() -> None:
            self.scale_angle_branch = 1 - int(self.scale_angle_branch)
            refresh_image_label()

        branch_btn.clicked.connect(toggle_branch)
        confirm.clicked.connect(self.commit_scale_angle_editor)
        angle_edit.returnPressed.connect(self.commit_scale_angle_editor)
        refresh_image_label()
        editor.adjustSize()
        # Keep editor visible even when the mathematical line intersection lies
        # outside the viewport.  The on-canvas bridge arc identifies the pair.
        x = max(4, int((self.canvas.width() - editor.width()) / 2))
        y = max(4, min(self.canvas.height() - editor.height() - 4, 12))
        editor.move(x, y)
        editor.show()
        angle_edit.setFocus()
        QTimer.singleShot(0,angle_edit,lambda:angle_edit.setFocus(Qt.FocusReason.OtherFocusReason))
        if current_text:
            angle_edit.selectAll()

    def commit_scale_angle_editor(self) -> None:
        pair = self.scale_angle_editor_pair
        edit = self.scale_angle_edit
        if pair is None or edit is None:
            self.close_scale_angle_editor()
            return
        first, second = pair
        if not (0 <= first < len(self.scale_pending_bars) and 0 <= second < len(self.scale_pending_bars)):
            self.close_scale_angle_editor()
            return
        existing = self.scale_pair_existing_constraint(first, second)
        text = edit.text().strip()
        if not text:
            if existing is not None:
                idx, _ = existing
                if 0 <= idx < len(self.scale_pending_constraints):
                    self.scale_pending_constraints.pop(idx)
        else:
            deg = safe_float(text, math.nan)
            if not math.isfinite(deg) or not (0.0 < deg < 180.0):
                QMessageBox.warning(self, tr("Invalid angle"), tr("Real angle must be between 0 and 180 degrees, or blank to clear the constraint."))
                return
            con = {
                "type": "angle",
                "line_a": str(self.scale_pending_bars[first].get("id", f"L{first+1}")),
                "dir_a": 1,
                "line_b": str(self.scale_pending_bars[second].get("id", f"L{second+1}")),
                "dir_b": 1 if int(self.scale_angle_branch) == 0 else -1,
                "deg": float(deg),
            }
            if existing is None:
                self.scale_pending_constraints.append(con)
            else:
                idx, _ = existing
                self.scale_pending_constraints[idx] = con
        self.close_scale_angle_editor()
        self.scale_text_user_dirty = False
        self.set_scale_field_text(self.scale_pending_calibration())
        self.update_scale_status_labels()
        self.refresh_scale_bar_overlay()

    def scale_select_line(self, line_index: int) -> None:
        if not (0 <= line_index < len(self.scale_pending_bars)):
            return
        if line_index in self.scale_selected_lines:
            self.scale_selected_lines.remove(line_index)
            self.close_scale_angle_editor()
        else:
            if len(self.scale_selected_lines) >= 2:
                self.scale_selected_lines.pop(0)
            self.scale_selected_lines.append(line_index)
        self.scale_selected_point = None
        if len(self.scale_selected_lines) == 2:
            self.open_scale_angle_editor(self.scale_selected_lines[0], self.scale_selected_lines[1])
        self.refresh_scale_bar_overlay()

    @staticmethod
    def scale_line_intersection(a0: np.ndarray, a1: np.ndarray, b0: np.ndarray, b1: np.ndarray) -> np.ndarray | None:
        da, db = a1 - a0, b1 - b0
        cross = float(da[0] * db[1] - da[1] * db[0])
        if abs(cross) <= 1.0e-10:
            return None
        d = b0 - a0
        t = float((d[0] * db[1] - d[1] * db[0]) / cross)
        return a0 + t * da

    def build_scale_angle_overlay(self, first: int, second: int, constraint: dict[str, Any] | None, *, editing: bool = False) -> dict[str, Any] | None:
        if not (0 <= first < len(self.scale_pending_bars) and 0 <= second < len(self.scale_pending_bars)):
            return None
        line_a, line_b = self.scale_pending_bars[first], self.scale_pending_bars[second]
        pa = np.asarray(line_a.get("points", []), dtype=float); pb = np.asarray(line_b.get("points", []), dtype=float)
        if pa.ndim != 2 or pb.ndim != 2 or len(pa) < 2 or len(pb) < 2:
            return None
        display_a = [self.scale_space_point_to_display(float(x), float(y), space=self.scale_pending_space, frame_id=int(self.current_frame)) for x, y in (pa[0], pa[-1])]
        display_b = [self.scale_space_point_to_display(float(x), float(y), space=self.scale_pending_space, frame_id=int(self.current_frame)) for x, y in (pb[0], pb[-1])]
        if any(v is None for v in display_a + display_b):
            return None
        a0, a1 = np.asarray(display_a[0], float), np.asarray(display_a[1], float)
        b0, b1 = np.asarray(display_b[0], float), np.asarray(display_b[1], float)
        branch = self.scale_angle_branch if editing else (0 if constraint is None or int(constraint.get("dir_b", 1)) >= 0 else 1)
        da = a1 - a0; db = b1 - b0
        if np.linalg.norm(da) <= 1e-9 or np.linalg.norm(db) <= 1e-9:
            return None
        da = da / np.linalg.norm(da)
        db = db / np.linalg.norm(db) * (1.0 if branch == 0 else -1.0)
        intersection = self.scale_line_intersection(a0, a1, b0, b1)
        width, height = self.session.annotation_view_size()
        curve: list[list[float]] = []
        label_point: np.ndarray
        if intersection is not None and -2*width <= intersection[0] <= 3*width and -2*height <= intersection[1] <= 3*height:
            # Circular arc around the true infinite-line intersection.  Radius
            # is large enough to pull an off-screen intersection arc into view
            # when practicable, then clipped naturally by the canvas painter.
            mid_visible = (np.clip(intersection[0], 0, width), np.clip(intersection[1], 0, height))
            r = max(24.0, min(math.hypot(width, height) * 0.45, math.hypot(mid_visible[0]-intersection[0], mid_visible[1]-intersection[1]) + 48.0))
            theta0 = math.atan2(da[1], da[0]); theta1 = math.atan2(db[1], db[0])
            delta = (theta1 - theta0) % (2*math.pi)
            if delta > math.pi:
                delta -= 2*math.pi
            ts = np.linspace(theta0, theta0 + delta, 33)
            pts = np.column_stack([intersection[0] + r*np.cos(ts), intersection[1] + r*np.sin(ts)])
            curve = pts.tolist(); label_point = pts[len(pts)//2]
        else:
            # Very remote or parallel intersection: display-only quadratic
            # bridge between the visible lines.  It identifies the constrained
            # pair but never participates in the angle mathematics.
            p0 = (a0+a1)/2; p2 = (b0+b1)/2; mid=(p0+p2)/2
            sep=p2-p0; n=np.array([-sep[1],sep[0]],float); nn=float(np.linalg.norm(n)); n=n/nn if nn>1e-9 else np.array([0.0,-1.0])
            control = mid + n * min(80.0, max(24.0, float(np.linalg.norm(sep))*0.18))
            pts=[]
            for t in np.linspace(0,1,33):
                q=(1-t)*(1-t)*p0+2*(1-t)*t*control+t*t*p2; pts.append(q.tolist())
            curve=pts; label_point=np.asarray(pts[len(pts)//2],float)
        if constraint is not None:
            label=f"{float(constraint.get('deg',0.0)):g}°"
        elif editing and self.scale_angle_edit is not None and self.scale_angle_edit.text().strip():
            label=f"{self.scale_angle_edit.text().strip()}°"
        else:
            label="?°" if editing else ""
        return {"curve":curve,"label_point":label_point.tolist(),"label":label,"pair":[first,second]}

    def scale_angle_label_hit(self, x: float, y: float) -> tuple[int, int] | None:
        threshold = 18.0 / max(0.05, float(self.canvas.display_scale()))
        for item in self.scale_angle_display_overlays:
            p = item.get("label_point")
            pair = item.get("pair")
            if isinstance(p, (list, tuple)) and len(p) >= 2 and isinstance(pair, (list, tuple)) and len(pair) >= 2:
                if math.hypot(float(x)-float(p[0]), float(y)-float(p[1])) <= threshold:
                    return int(pair[0]), int(pair[1])
        return None

    def handle_scale_left_click(self, x: float, y: float, *, ctrl: bool = False) -> bool:
        if not self.scale_edit_active or not self.scale_calibration_page_visible():
            return False
        if self.scale_segment_editor is not None:
            self.close_scale_segment_editor()
            return True
        canonical = self.scale_space_point_from_source(float(x), float(y), space=self.scale_pending_space, frame_id=int(self.current_frame))
        if canonical is None:
            return False
        hit = self.scale_hit_test(*canonical)
        if ctrl and hit is not None:
            self.scale_select_line(int(hit[1]))
            return True
        angle_pair = self.scale_angle_label_hit(float(x), float(y))
        if angle_pair is not None:
            self.scale_selected_lines = [int(angle_pair[0]), int(angle_pair[1])]
            self.open_scale_angle_editor(*angle_pair)
            return True
        if hit is not None and hit[0] == "point":
            _kind, bi, pi, _t, _point = hit
            key = (int(bi), int(pi))
            self.scale_selected_point = None if self.scale_selected_point == key else key
            self.refresh_scale_bar_overlay()
            return True
        if self.scale_selected_point is not None:
            bi, pi = self.scale_selected_point
            if self.move_scale_point_to(int(bi), int(pi), float(canonical[0]), float(canonical[1]), source_point=(x, y)):
                return True
        if hit is not None and hit[0] == "segment":
            _kind, bi, si, _t, proj = hit
            display_proj = self.scale_space_point_to_display(*proj, space=self.scale_pending_space, frame_id=int(self.current_frame))
            if display_proj is not None:
                self.open_scale_segment_editor(int(bi), int(si), float(display_proj[0]), float(display_proj[1]))
            return True
        if self.scale_selected_lines:
            self.scale_selected_lines = []
            self.close_scale_angle_editor()
            self.refresh_scale_bar_overlay()
            return True
        return False

    def handle_canvas_right_click(self, x: int, y: int, ctrl: bool, shift: bool) -> None:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            return
        if self.scale_edit_active and self.scale_calibration_page_visible():
            if self.scale_segment_editor is not None:
                self.close_scale_segment_editor()
                return
            canonical = self.scale_space_point_from_source(float(x), float(y), space=self.scale_pending_space, frame_id=int(self.current_frame))
            if canonical is not None:
                hit = self.scale_hit_test(*canonical)
                if hit is not None and hit[0] == "point":
                    _kind, bi, pi, _t, _point = hit
                    key = (int(bi), int(pi))
                    if self.scale_selected_point == key:
                        self.scale_delete_selected_point()
                    else:
                        self.scale_selected_point = key
                        self.refresh_scale_bar_overlay()
                    return
                if hit is not None and hit[0] == "segment":
                    _kind, bi, si, _fraction, proj = hit
                    self.scale_insert_middle_point(int(bi), int(si), proj, source_point=(x, y))
                    return
        self.handle_canvas_confirm_requested()

    def metric_overlay_scene(self, calibration, *, preview=False, origin_override=None, reviewed=False):
        """Describe the reference plane shared by the Axis and metric grid."""
        point = origin_override or self.marker_reference_point('origin')
        placement = int(point[2]) if point is not None else 1
        lines = calibration.get('lines', ()) if isinstance(calibration, dict) else ()
        expanded = self.camera_expanded_canvas_enabled()
        moving = self.camera_enabled_for_display()
        legacy_canvas = isinstance(calibration, dict) and calibration.get('space') == 'camera_canvas'
        camera_reference = 1
        if moving and not legacy_canvas:
            preview_motion = (getattr(self, '_display_geometry_review', None) or {}).get('motion')
            camera_reference = (preview_motion.reference_frame if preview_motion is not None
                                else self.camera_geometry_reference_frame()) or 1
        reference = int((lines[0].get('reference_frame') if lines else None) or camera_reference)
        frame = int(self.current_frame)
        transform = np.eye(3)
        reference_to_motion = None
        origin = None if point is None else tuple(point[:2])
        if legacy_canvas:
            # Legacy Scale data expressed in the expanded canvas.
            source_to_canvas = self.camera_canvas_matrix_for_frame(reference)
            if source_to_canvas is not None:
                if point is not None:
                    matrix = self.camera_canvas_matrix_for_frame(placement) if moving else source_to_canvas
                    origin = self.camera_canvas_transform_point(matrix, *point[:2]) if matrix is not None else None
                if not expanded:
                    canvas_to_source = np.linalg.inv(source_to_canvas)
                    if moving:
                        reference_to_motion = inverse_camera_matrices(
                            [self.camera_motion_matrix_for_frame(reference)], strict=True,
                        )[0] @ canvas_to_source
                        transform = self.camera_motion_matrix_for_frame(frame) @ reference_to_motion
                    else:
                        transform = canvas_to_source
            else:
                transform = np.full((3, 3), np.nan)
        elif moving:
            if point is None:
                origin, placement = (0., 0.), camera_reference
            if placement != reference:
                origin = self.camera_canvas_transform_point(
                    self.camera_reference_matrix(placement, reference, expanded=False), *origin)
            if expanded:
                transform = self.camera_reference_matrix(reference, expanded=True)
            else:
                reference_to_motion = inverse_camera_matrices([self.camera_motion_matrix_for_frame(reference)], strict=True)[0]
                transform = self.camera_motion_matrix_for_frame(frame) @ reference_to_motion

        if (point is not None or (moving and not legacy_canvas)) and origin is None:
            transform, reference_to_motion = np.full((3, 3), np.nan), None
        if not reviewed and self.scale_revision_stale(calibration):
            calibration = None

        spacing = self.metric_grid_size_spin.value()
        scope = self.metric_grid_scope_combo.currentData()
        samples = 9 if preview else 33
        return {
            'calibration': calibration,
            'signature': (compact_scale_json(calibration), origin, spacing, samples),
            'origin': (0., 0.) if origin is None else origin,
            'has_origin': point is not None and origin is not None,
            'spacing': spacing,
            'samples': samples,
            'scope': scope,
            'transform': transform,
            'reference_to_motion': reference_to_motion,
        }

    def metric_grid_style(self):
        return {
            'color': self.color_tuple(self.metric_grid_color),
            'alpha': opacity_percent_to_qt_alpha(self.metric_grid_opacity_spin.value()),
            'width': self.metric_grid_width_spin.value(),
            'style': self.metric_grid_style_combo.currentText(),
            'outline_width': self.metric_grid_outline_spin.value(),
        }

    def refresh_metric_grid_overlay(self, *, preview=False):
        if not hasattr(self, 'canvas') or not hasattr(self, 'metric_grid_check'):
            return
        review = self.preview_geometry()
        show_grid = self.metric_grid_check.isChecked() or review is not None
        if not (show_grid or self.axis_check.isChecked() or self._marker_origin_preview):
            self.canvas.set_metric_overlay(None)
            return
        calibration = self.current_display_scale_calibration()
        reviewed_scale = self._scale_reviewed_calibration
        if review is None and self.scale_edit_active and reviewed_scale and reviewed_scale[0] == self.scale_evidence_signature():
            calibration = reviewed_scale[1]
        scene = self.metric_overlay_scene(
            calibration, preview=preview or (self._marker_origin_preview is not None and self._marker_draft is None),
            origin_override=self._marker_origin_preview, reviewed=review is not None,
        )
        if show_grid and calibration is not None:
            scene['style'] = self.metric_grid_style()
            if review is not None and isinstance(calibration, dict):
                scene['preview_bounds'] = calibration.get('measurement_roi_px') or calibration.get('field_domain_px')
        self.canvas.set_metric_overlay(scene)

    def refresh_scale_bar_overlay(self, *, interactive: bool = False) -> None:
        if not hasattr(self, "canvas"):
            return
        review_dialog = getattr(self, '_geometry_review_dialog', None)
        reviewing = review_dialog is not None and review_dialog.owns_project()
        visible = self.scale_calibration_page_visible() or self.preview_geometry() is not None or reviewing
        review_current = reviewing and review_dialog.signature == review_dialog.evidence_key()
        highlights = (review_dialog.review_highlights if review_current else
                      saved_ruler_highlights(self.current_committed_scale_calibration()) if not self.scale_edit_active else {})
        highlights = dict(highlights)
        if hasattr(self, 'delete_scale_bar_btn'):
            self.delete_scale_bar_btn.setEnabled(bool(self.scale_edit_active and
                (self.scale_selected_lines or self.scale_selected_point is not None)))
        if reviewing and not interactive and review_dialog.signature != review_dialog.evidence_key():
            review_dialog.schedule()
        if hasattr(self, "pin_scale_bar_btn"):
            self.pin_scale_bar_btn.setEnabled(visible and self.can_pin_scale_bar())
        if not visible:
            self.close_scale_segment_editor()
            self.close_scale_angle_editor()
            self.scale_angle_display_overlays = []
            self.canvas.scale_bar_edit_enabled = False
            if self.canvas.scale_bar_overlay_visible or self.canvas.scale_angle_overlay:
                self.canvas.set_scale_bar_overlay([], visible=False, angles=[])
            self.refresh_metric_grid_overlay()
            return
        if self.scale_edit_active:
            lines = self.scale_pending_bars if interactive else copy.deepcopy(self.scale_pending_bars)
            constraints = [] if interactive else copy.deepcopy(self.scale_pending_constraints)
            space = str(self.scale_pending_space or "source")
            selected_point = self.scale_selected_point
            selected_lines = set(int(i) for i in self.scale_selected_lines)
            excluded = set(self._excluded_scale_ids)
        else:
            calibration = self.current_display_scale_calibration()
            lines = calibration_lines(calibration)
            constraints = calibration_constraints(calibration)
            extra = calibration.get('excluded_lines', []) if isinstance(calibration, dict) else []
            lines.extend(copy.deepcopy(extra))
            excluded = {str(line['id']) for line in extra}
            space = str(calibration.get("space", "source") if isinstance(calibration, dict) else "source")
            if space == "source":
                lines = self.scale_lines_at_reference(lines)
            selected_point = None
            selected_lines = set()
        overlays: list[dict[str, Any]] = []
        for line_index, line in enumerate(lines):
            raw_points = list(line.get("points", []) or [])
            display_points: list[list[float]] = []
            for raw in raw_points:
                if not isinstance(raw, (list, tuple)) or len(raw) < 2:
                    continue
                mapped = self.scale_space_point_to_display(float(raw[0]), float(raw[1]), space=space, frame_id=int(self.current_frame))
                if mapped is not None:
                    display_points.append([float(mapped[0]), float(mapped[1])])
            if len(display_points) != len(raw_points) or len(display_points) < 2:
                continue
            direction_only = line.get('role') == 'direction_only'
            fitted = None if interactive or direction_only else fit_bar(line)
            ticks: list[dict[str, Any]] = []
            if fitted is not None:
                local_mean = safe_float(fitted.get("mean_px_per_cm"), math.nan)
                if math.isfinite(local_mean) and local_mean > 0:
                    major_step = nice_tick_step_cm(local_mean, self.canvas.display_scale(), target_px=70.0)
                    minor_step = major_step / 5.0
                    if minor_step * local_mean * max(self.canvas.display_scale(), 1e-9) < 8.0:
                        minor_step = major_step / 2.0
                    length_cm = float(fitted.get("length_cm", 0.0))
                    if length_cm > 0 and minor_step > 0:
                        count = int(math.floor(length_cm / minor_step + 1e-9))
                        for tick_index in range(count + 1):
                            distance_cm = tick_index * minor_step
                            if distance_cm > length_cm + 1e-8:
                                break
                            point = bar_point_at_cm(fitted, distance_cm)
                            if point is None:
                                continue
                            mapped = self.scale_space_point_to_display(*point, space=space, frame_id=int(self.current_frame))
                            if mapped is None:
                                continue
                            ratio = distance_cm / major_step if major_step > 0 else 0.0
                            major = abs(ratio - round(ratio)) <= 1e-6
                            ticks.append({"point":[float(mapped[0]),float(mapped[1])],"major":bool(major),"label":f"{distance_cm:g}" if major else ""})
                        if not ticks or abs((count * minor_step) - length_cm) > 1e-6:
                            point = bar_point_at_cm(fitted, length_cm)
                            if point is not None:
                                mapped = self.scale_space_point_to_display(*point, space=space, frame_id=int(self.current_frame))
                                if mapped is not None:
                                    ticks.append({"point":[float(mapped[0]),float(mapped[1])],"major":True,"label":f"{length_cm:g}"})
            dimensions: list[dict[str, Any]] = []
            if not interactive and not direction_only:
                length_map = self.scale_length_map(line)
                for seg_index, cm in sorted(length_map.items()):
                    if not (0 <= int(seg_index) < len(display_points)-1):
                        continue
                    dimensions.append({
                        "p0": [float(display_points[int(seg_index)][0]), float(display_points[int(seg_index)][1])],
                        "p1": [float(display_points[int(seg_index)+1][0]), float(display_points[int(seg_index)+1][1])],
                        "label": f"{float(cm):g} cm",
                    })
            identity = str(line.get('id', f'L{line_index+1}'))
            if self.scale_edit_active and line.get('role') == 'metric_ruler' and len(self.scale_length_map(line)) < len(raw_points) - 1:
                highlights[identity] = 'error'
            overlays.append({
                "points": display_points,
                "ticks": ticks,
                "dimensions": dimensions,
                "selected_point": selected_point[1] if selected_point is not None and selected_point[0] == line_index else None,
                "selected_line": bool(line_index in selected_lines),
                "line_id": str(line.get("id", f"L{line_index+1}")),
                "review_severity": highlights.get(str(line.get('id', '')), ''),
                "review_label": str(line.get('id', f'L{line_index+1}')),
                "excluded": str(line.get('id', '')) in excluded,
                "color": ruler_color(line.get('id', f'L{line_index+1}'),
                    highlights.get(str(line.get('id', '')), ''), str(line.get('id', '')) in excluded,
                    direction_only or not self.scale_length_map(line)),
            })

        # Build angle overlays from committed/pending constraints.  The helper
        # operates on pending lines, so temporarily expose the active set when
        # rendering committed calibration.
        old_lines = self.scale_pending_bars
        old_space = self.scale_pending_space
        self.scale_pending_bars = lines
        self.scale_pending_space = space
        angle_overlays: list[dict[str, Any]] = []
        id_to_index = {str(line.get("id", f"L{i+1}")): i for i, line in enumerate(lines)}
        for con in constraints:
            a = id_to_index.get(str(con.get("line_a", "")))
            b = id_to_index.get(str(con.get("line_b", "")))
            if a is None or b is None or {str(con.get('line_a')), str(con.get('line_b'))} & excluded:
                continue
            item = self.build_scale_angle_overlay(a, b, con, editing=False)
            if item is not None:
                levels = [highlights.get(con.get('line_a')), highlights.get(con.get('line_b'))]
                item['review_severity'] = 'error' if 'error' in levels else 'warning' if 'warning' in levels else ''
                if item['review_severity']:
                    item['label'] = f"{con['line_a']} ∠ {con['line_b']} · {item['label']}"
                angle_overlays.append(item)
        if not interactive and self.scale_edit_active and len(self.scale_selected_lines) == 2:
            a, b = self.scale_selected_lines
            existing = self.scale_pair_existing_constraint(a, b)
            con = existing[1] if existing is not None else None
            item = self.build_scale_angle_overlay(a, b, con, editing=True)
            if item is not None:
                # Replace duplicate committed arc for this pair with editing arc.
                angle_overlays = [x for x in angle_overlays if set(x.get("pair", [])) != {a,b}]
                angle_overlays.append(item)
        self.scale_pending_bars = old_lines
        self.scale_pending_space = old_space
        self.scale_angle_display_overlays = copy.deepcopy(angle_overlays)
        self.canvas.scale_bar_edit_enabled = bool(self.scale_edit_active and visible)
        self.canvas.set_scale_bar_overlay(overlays, visible=visible, angles=angle_overlays)
        if interactive:
            return
        self.refresh_metric_grid_overlay()
        self.update_scale_status_labels()
