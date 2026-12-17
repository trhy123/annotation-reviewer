"""Evaluate independent copies of the editor's Scale evidence."""
from dataclasses import dataclass
from typing import Mapping
import copy
import math

import numpy as np

from ui.geometry_diagnostics import validation_only
from core.camera_geometry import (CANVAS_PADDING_PX, TrailCameraMotion, inverse_camera_matrices, projection_domain_mask,
                                  saved_camera_motion, transform_points_homography)
from core.scale_calibration import (RulerAngleConflict, RulerLengthConflict, RulerObservationError, UNIFORM_SCALE,
                                    _matrix_jacobian_px_to_cm, _same_projection_branch,
                                    calibration_type, calibration_diagnostics_from_parts, declared_uniform_scale,
                                    line_length_observations, normalize_calibration,
                                    fit_directional_scale, fit_planar_calibration, fixed_local_field,
                                    parallel_ruler_reference, prepare_ruler_evidence, ruler_line_calibration,
                                    unreviewed_scale_evidence, saved_scale_review_reasons)


@dataclass(frozen=True)
class ScaleFitInputs:
    mode: str
    options: Mapping
    lines: tuple
    constraints: tuple
    excluded: tuple
    camera_fingerprint: str
    provenance: Mapping
    area: tuple
    numeric: str | None = None
    coverage: tuple | None = None
    axis_reference: Mapping | None = None
    stored_plane: Mapping | None = None
    annotation_points: np.ndarray | None = None


def _axis_tangent(matrix, point, direction):
    jacobian = _matrix_jacobian_px_to_cm(matrix, *point)
    if jacobian is not None:
        tangent = jacobian @ np.asarray(direction, float)
        length = math.hypot(*tangent)
        if math.isfinite(length) and length > 1e-12:
            return tangent / length
    raise ValueError('The reference direction cannot be mapped at the Scale axis reference point.')


def rebase_scale_axes(axes, matrix, frame):
    """Carry the same physical axis reference into a new Scale reference frame."""
    point = axes['reference_px']
    mapped = transform_points_homography([point], matrix)[0]
    direction = _axis_tangent(matrix, point, axes['positive_x_px'])
    if not np.isfinite(mapped).all():
        raise ValueError('The reference direction cannot be mapped at the Scale axis reference point.')
    return dict(axes, reference_frame=frame, reference_px=tuple(mapped), positive_x_px=tuple(direction))


def orient_restricted_plane(calibration, axes):
    """Choose output rotation after fitting. Preserve metric scale and handedness."""
    matrix = np.asarray(calibration['matrix_px_to_cm'], float)
    point = np.asarray(axes['reference_px'], float)
    roi_center = np.asarray(calibration['measurement_roi_px'], float).mean(axis=0)
    if not _same_projection_branch(matrix, point[None], roi_center).all():
        raise ValueError('The Scale axis reference point is outside the valid projection branch.')
    ux, uy = _axis_tangent(matrix, point, axes['positive_x_px'])
    rotation = np.array([[ux, uy, 0.], [-uy, ux, 0.], [0., 0., 1.]])
    return dict(calibration, matrix_px_to_cm=(rotation @ matrix).tolist(), plane_axes=dict(axes))


def calculate_coverage(camera, legacy, size, reference, count, policy):
    """Bound the registered image corners in the ruler's reference picture."""
    w, h = size
    corners = [[0., 0.], [w, 0.], [w, h], [0., h]]
    motion = (saved_camera_motion(camera) if camera else
              TrailCameraMotion('scale-coverage', (), legacy, 0.))
    if camera is None and reference not in legacy:
        raise ValueError('No registered Camera coverage is available.')
    basis = motion.matrix(reference)
    if not projection_domain_mask([basis], corners)[0]:
        raise ValueError('No registered Camera coverage is available.')
    homogeneous = np.column_stack((corners, np.ones(4)))
    lower, upper = np.full(2, np.inf), np.full(2, -np.inf)
    frames = range(1, count + 1) if camera else sorted(f for f in legacy if 1 <= f <= count)
    for start in range(0, len(frames), 512):
        poses = motion.matrices(frames[start:start+512])
        inverses = inverse_camera_matrices(poses, strict=True)
        to_reference = basis @ inverses if policy == 'coverage' else inverses
        good = projection_domain_mask(to_reference, corners)
        if good.any():
            projected = (to_reference[good] @ homogeneous.T).transpose(0, 2, 1)
            points = projected[:, :, :2] / projected[:, :, 2:]
            lower = np.minimum(lower, points.min(axis=(0, 1)))
            upper = np.maximum(upper, points.max(axis=(0, 1)))
    if not np.isfinite(lower).all():
        raise ValueError('No registered Camera coverage is available.')
    if policy == 'canvas':
        left, top = np.floor(np.minimum(lower, (0., 0.))) - CANVAS_PADDING_PX
        right, bottom = np.ceil(np.maximum(upper, size)) + CANVAS_PADDING_PX
        if (right-left) * (bottom-top) > max(64 * 1024 * 1024, w*h):
            raise ValueError('Expanded Camera canvas exceeds the pixel budget')
        bounds = [[left, top], [right, top], [right, bottom], [left, bottom]]
        if not projection_domain_mask([basis], bounds)[0]:
            raise ValueError('This area crosses an invalid Camera projection.')
        mapped = transform_points_homography(bounds, basis)
        lower, upper = mapped.min(axis=0), mapped.max(axis=0)
    return (*lower, *upper)


def solve_scale_snapshot(inputs, rect):
    """Use the existing solver for preview, review and final application."""
    mode, options = inputs.mode, inputs.options
    x0, y0, x1, y1 = rect
    corners = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    if inputs.numeric is not None:
        if mode not in ('auto', 'uniform'):
            return None, dict(status='Choose Auto or Uniform for a numeric scale.')
        try:
            value = float(inputs.numeric)
        except ValueError:
            value = math.nan
        if not math.isfinite(value) or value <= 0.:
            return None, dict(status='Enter a positive scale in px/cm.')
        return dict(declared_uniform_scale(value), measurement_roi_px=corners,
                    placement_frame=options.get('placement_frame', 1),
                    scale_editor=dict(mode='auto' if mode == 'auto' else 'uniform', area=options['area_policy'])), dict(status='accepted')
    if inputs.stored_plane is not None:
        from core.geometry_revision import saved_plane_with_domain
        plane = saved_plane_with_domain(inputs.stored_plane, corners)
        if plane is None:
            raise ValueError('The saved matrix cannot be used over this measurement area.')
        plane['scale_editor'] = dict(mode=mode, area=options['area_policy'])
        return plane, dict(status='accepted')
    if not inputs.lines:
        return None, dict(status='no_absolute_length')
    constraints, excluded = list(inputs.constraints), list(inputs.excluded)
    lines, measured = prepare_ruler_evidence(list(inputs.lines), constraints)
    ids = {line['id'] for line in lines}
    active_angles = [con for con in constraints if {con['line_a'], con['line_b']} <= ids]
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
        cal = ruler_line_calibration(line, positive_direction_px=direction, click_sigma_px=settings['click_sigma_px'],
                                    explicit_projection=True)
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
            if result['status'] == 'complex_model_needs_independent_validation':
                # Auto has ruled out divergent predictions. Request a complete fit for
                # its preferred plane when only the independent check is missing.
                candidate = next(name for name, fit in result['candidates'].items() if not fit['rejection_reasons'])
                if validation_only(dict(type=candidate, diagnostics=result)):
                    result = fit_planar_calibration(lines, active_angles, pixel_corners=corners,
                                                    requested=candidate, **settings)
            cal = result['calibration']
            if cal is not None:
                cal['fit_tolerances'] = settings
        if cal is None and mode in ('auto', 'uniform', 'restricted') and (primary is not None or mode == 'restricted'):
            cross = None
            equal = options.get('cross_axis_equal_first_tick', True) or mode == 'uniform'
            basis = 'Assume equal along-ruler and perpendicular scales at the first tick.'
            if not equal:
                basis = str(options['basis']).strip()
                if not basis:
                    raise ValueError('Describe the measured cross-axis evidence before applying.')
                angle = math.radians(float(options['angle']))
                cross = dict(cross_direction_px=(math.cos(angle), math.sin(angle)),
                    cross_scale_px_per_cm=float(options['scale']),
                    cross_scale_reference_px=tuple(map(float, options['reference'].split(','))))
            fit_options = dict(pixel_corners=corners, requested=mode, reverse=reverse, cross=cross,
                               click_sigma_px=settings['click_sigma_px'], length_rel_tol=settings['length_rel_tol'],
                               angle_deg_tol=settings['angle_deg_tol'])
            conflict = None
            try:
                cal, selected = fit_directional_scale(lines, measured, active_angles, **fit_options)
            except (RulerAngleConflict, RulerLengthConflict) as exc:
                # These checks follow the primary ruler fit. Reconstruct that same plane for display only.
                conflict = exc
                cal, selected = fit_directional_scale([primary], [primary], [], **fit_options)
                cal.update(lines=lines, constraints=active_angles)
            cal['cross_scale_basis'] = basis
            if selected == 'restricted' and inputs.axis_reference is not None:
                cal = orient_restricted_plane(cal, inputs.axis_reference)
            if conflict is not None:
                cal['camera_geometry_fingerprint'] = inputs.camera_fingerprint
                return None, dict(status=str(conflict), error=conflict, diagnostic_preview=cal)
            result = dict(status=cal['diagnostics']['fit_status'], selected_mode=selected)
            if inputs.provenance:
                cal.update(inputs.provenance)
        if cal is None:
            return None, result

    if excluded:
        cal['excluded_lines'] = copy.deepcopy(excluded)
        cal['original_constraints'] = copy.deepcopy(constraints)
    # Keep the directional/one-dimensional review as visible as the planar
    # optimizer report. These are saved diagnostics, not a second fit.
    result = dict(result)
    diagnostic = cal.setdefault('diagnostics', {})
    if not result.get('candidates') and 'affine_rank' not in diagnostic:
        ranks = calibration_diagnostics_from_parts(lines, active_angles, line_length_observations(lines),
                                                  selected_type=cal['type'])
        for name in ('affine_rank', 'homography_rank', 'absolute_scale'):
            diagnostic.setdefault(name, ranks[name])
    for name in ('affine_rank', 'homography_rank', 'absolute_scale'):
        if name in diagnostic:
            result.setdefault(name, diagnostic[name])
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
    cal['camera_geometry_fingerprint'] = inputs.camera_fingerprint
    cal['scale_editor'] = dict(mode=mode, area=options['area_policy'])
    return cal, result


@dataclass(frozen=True)
class ScaleFitOutcome:
    calibration: dict | None
    diagnostics: dict
    state: str
    area: tuple | None = None
    notice: str = ''
    error: Exception | None = None
    diagnostic_preview: dict | None = None
    canvas_area: tuple | None = None

    @property
    def display_calibration(self):
        return self.diagnostic_preview if self.diagnostic_preview is not None else self.calibration


def diagnostic_plane(inputs, report):
    """Expose a finite trial matrix for drawing only. Never promote it to a saved fit."""
    from ui.scale_review_state import compatible_plane_choices
    candidates = report.get('candidates') or {}
    mode = inputs.mode
    if mode == 'auto':
        choices = compatible_plane_choices(report)
        mode = next(iter(choices), None) or next((name for name in ('homography', 'affine', 'uniform')
                    if candidates.get(name, {}).get('matrix_px_to_cm') is not None), None)
    matrix = candidates.get(mode, {}).get('matrix_px_to_cm')
    if matrix is None or not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) <= 1e-15:
        return None
    data = dict(type=mode, matrix_px_to_cm=matrix, lines=list(inputs.lines), constraints=list(inputs.constraints),
                measurement_roi_px=report['measurement_roi_px'], camera_geometry_fingerprint=inputs.camera_fingerprint,
                diagnostics=dict(report, selected_model=mode))
    if mode == 'uniform':
        data.update(geometry_engine_version=UNIFORM_SCALE, mean=1 / matrix[0][0])
    return normalize_calibration(data)


def conditional_scale_reasons(calibration, status):
    if validation_only(calibration):
        return []
    reasons = saved_scale_review_reasons(calibration)
    if not reasons and any(word in status for word in ('conditional', 'ambiguous', 'exploratory')):
        return [status]
    return reasons


def evaluate_scale_draft(inputs):
    rect = inputs.area
    notice = ''
    if inputs.coverage is not None:
        try:
            rect = calculate_coverage(*inputs.coverage)
        except (ValueError, ArithmeticError, np.linalg.LinAlgError):
            notice = 'Requested area unavailable. Check the reference image bounds before applying.'
    try:
        cal, result = solve_scale_snapshot(inputs, rect)
        if error := result.get('error'):
            return ScaleFitOutcome(None, dict(status=str(error)), 'conflict', rect, notice, error,
                                   diagnostic_preview=result['diagnostic_preview'])
        if error := result.get('ruler_observation_error'):
            raise RulerObservationError(error['ruler_id'], error['point_index'],
                                        error['along_px'], error['off_line_px'], error['limit_px'])
    except (ValueError, TypeError, ArithmeticError, np.linalg.LinAlgError) as exc:
        return scale_fit_error(exc, rect, notice)
    status = result.get('status', '')
    if cal is None or calibration_type(cal) == 'scale_evidence':
        candidates = result.get('candidates', {})
        attempted = (candidates[inputs.mode],) if inputs.mode in candidates else candidates.values()
        residual_conflicts = {'mean_length_residual', 'maximum_length_residual', 'maximum_angle_residual',
                              'held_out_length_residual', 'held_out_angle_residual'}
        conflict = any(residual_conflicts.intersection(item.get('rejection_reasons', ())) for item in attempted)
        state = ('choice' if status in ('model_ambiguous', 'complex_model_needs_independent_validation')
                 else 'conflict' if conflict else 'incomplete')
    elif notice or conditional_scale_reasons(cal, status):
        state = 'conditional'
    else:
        # The explicit first-tick assumption completes the requested 2-D model.
        state = 'accepted'
    preview = diagnostic_plane(inputs, result) if cal is None else None
    canvas = rect
    if cal is not None and inputs.annotation_points is not None:
        from core.scale_calibration import extend_measurement_domain
        extended = extend_measurement_domain(cal, inputs.annotation_points)
        if extended is not cal:
            cal = extended
            rect = (tuple(cal['field_domain_px']) if 'field_domain_px' in cal else
                    (*cal['measurement_roi_px'][0], *cal['measurement_roi_px'][2]))
    return ScaleFitOutcome(cal, result, state, rect, notice, diagnostic_preview=preview, canvas_area=canvas)


def scale_fit_error(exc, rect=None, notice=''):
    state = ('conflict' if isinstance(exc, (RulerLengthConflict, RulerAngleConflict, RulerObservationError))
             else 'incomplete')
    return ScaleFitOutcome(None, dict(status=str(exc)), state, rect, notice, exc)
