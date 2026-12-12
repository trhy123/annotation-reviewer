"""Model selection and ruler appearance helpers (no Qt or fitting dependency)."""

from zlib import crc32
from fractions import Fraction
import math

from core.scale_calibration import RULER_PLANE

SCALE_MODE_KEYS = frozenset(('auto', 'uniform', 'ruler_1d', 'restricted', 'affine', 'homography', 'local_field'))

def scale_axes_changed(before, after):
    """A switch of orientation policy for an existing ruler plane requires consent."""
    return (isinstance(before, dict) and isinstance(after, dict)
            and before.get('geometry_engine_version') == after.get('geometry_engine_version') == RULER_PLANE
            and bool(before.get('plane_axes')) != bool(after.get('plane_axes')))


def saved_scale_mode(cal):
    if isinstance(cal, (int, float)):
        return 'uniform'
    if isinstance(cal, dict):
        intent = (cal.get('scale_editor') or {}).get('mode')
        if intent in SCALE_MODE_KEYS:
            return intent
        if cal.get('geometry_engine_version') == RULER_PLANE:
            return 'restricted'
        if cal.get('type') in SCALE_MODE_KEYS:
            return cal['type']
    return 'auto'

def saved_ruler_highlights(cal):
    """Replay only diagnostics of the committed model, never rejected alternatives."""
    if not isinstance(cal, dict):
        return {}
    diag = cal.get('diagnostics') or {}
    selected = diag.get('selected_model') or cal.get('type')
    item = (diag.get('candidates') or {}).get(selected) or diag
    result = {}
    def mark(ruler, severity):
        if ruler and severity in ('warning', 'error') and result.get(ruler) != 'error':
            result[ruler] = severity
    for row in item.get('length_residuals', []):
        mark(row.get('line'), row.get('severity'))
    for row in item.get('angle_residuals', []):
        mark(row.get('line_a'), row.get('severity'))
        mark(row.get('line_b'), row.get('severity'))
    for review in diag.get('ruler_observation_reviews', []):
        for point in review.get('points', []):
            mark(point.get('ruler_id'), point.get('severity'))
    return result

def ruler_color(line_id, severity='', excluded=False, direction_only=False):
    """Status colours override stable identity hues; yellow and red are reserved."""
    if excluded:
        return '#9ca3af'
    if severity == 'error':
        return '#ef5350'
    if severity == 'warning':
        return '#facc15'
    if direction_only:
        return '#c084fc'
    palette = ('#38bdf8', '#60a5fa', '#2dd4bf', '#4ade80', '#818cf8', '#22d3ee')
    return palette[crc32(str(line_id).encode('utf-8')) % len(palette)]


# A saved click uncertainty takes precedence over the interactive default.
DEFAULT_SCALE_CLICK_SIGMA_PX = 4.0


def saved_scale_click_sigma(cal):
    """Return a recorded fit uncertainty, or None for older/ratio-only data."""
    if isinstance(cal, dict):
        for source in (cal.get('fit_tolerances'), cal, cal.get('ruler_fit'), cal.get('diagnostics')):
            if not isinstance(source, dict):
                continue
            try:
                sigma = float(source.get('click_sigma_px'))
            except (TypeError, ValueError):
                continue
            if math.isfinite(sigma) and sigma > 0:
                return sigma
    return None


def scale_click_sigma(cal):
    return saved_scale_click_sigma(cal) or DEFAULT_SCALE_CLICK_SIGMA_PX


def scale_absolute_available(cal, diagnostics):
    """A normalized numeric Uniform is a complete scale without any rulers."""
    if isinstance(cal, (int, float)):
        return math.isfinite(cal) and cal > 0
    if not isinstance(cal, dict):
        return False
    if cal.get('type') == 'scale_evidence':
        return False
    if cal.get('type') == 'uniform':
        try:
            mean = float(cal.get('mean'))
        except (TypeError, ValueError):
            mean = math.nan
        return math.isfinite(mean) and mean > 0
    if cal.get('type') in ('affine','homography') and cal.get('matrix_px_to_cm') is not None:
        # The caller supplies a normalized calibration: an explicit valid matrix
        # can encode physical scale even when its original evidence is unavailable.
        from core.scale_calibration import planar_calibration_matrix
        return planar_calibration_matrix(cal) is not None
    return bool(diagnostics.get('absolute_scale', False))


def scale_draft_highlights(outcome):
    """Identify the observations behind the selected candidate's diagnostics."""
    from core.scale_calibration import (RulerAngleConflict, RulerIntervalError, RulerLengthConflict,
                                        RulerObservationError, RulerPointError)
    bars, points = saved_ruler_highlights(outcome.calibration), {}
    result = outcome.diagnostics
    focus = (result.get('selected_model') or result.get('requested_model')
             or next(iter(result.get('candidates', ())), None))
    data = result.get('candidates', {}).get(focus, result)
    for review in result.get('ruler_observation_reviews', ()):
        for row in review.get('points', ()):
            if row.get('severity') in ('warning', 'error'):
                name = row['ruler_id']
                points.setdefault(name, {})[row['point_index']] = row['severity']
                if bars.get(name) != 'error':
                    bars[name] = row['severity']
    for row in data.get('length_residuals', ()):
        severity = row.get('severity')
        if severity in ('error', 'warning'):
            name = row['line']
            if bars.get(name) != 'error':
                bars[name] = severity
            for i in (row['segment'], row['segment'] + 1):
                points.setdefault(name, {}).setdefault(i, severity)
    for row in data.get('angle_residuals', ()):
        severity = row.get('severity')
        if severity in ('error', 'warning'):
            for name in (row['line_a'], row['line_b']):
                if bars.get(name) != 'error':
                    bars[name] = severity
    error = outcome.error
    if isinstance(error, RulerObservationError):
        points.setdefault(error.ruler_id, {})[error.point_index] = 'error'
    elif isinstance(error, RulerPointError):
        points[error.ruler_id] = dict.fromkeys(error.missing_points, 'error')
    elif isinstance(error, (RulerLengthConflict, RulerIntervalError)):
        segments = error.missing_segments if isinstance(error, RulerIntervalError) else [error.segment]
        points[error.ruler_id] = {i: 'error' for segment in segments for i in (segment, segment + 1)}
    elif isinstance(error, RulerAngleConflict):
        bars.update({error.line_a: 'error', error.line_b: 'error'})
    for name, issues in points.items():
        if 'error' in issues.values():
            bars[name] = 'error'
    return bars, points


def scale_selection_target(point, lines):
    """The same delete action for the panel and keyboard; a point wins."""
    return 'point' if point is not None else 'bars' if lines else None


def proportional_button_rows(rows, budgets):
    """Compute one common scale for all buttons in a panel.

    rows: positive natural widths (translated font advance + padding or native
    minimum). budgets: row width remaining AFTER labels, inputs, gaps, margins.
    The narrowest row sets the common multiplier. Remaining width goes to
    resizable inputs/combos, not arbitrarily to a few buttons. Round to integer
    pixels, never overflow a feasible row. None means the panel cannot fit its
    minimums: use the compact/scroll fallback, not clipped overlapping buttons.
    """
    if len(rows) != len(budgets):
        raise ValueError('One budget per row is required.')
    if any(not row or any(type(w) is not int or w <= 0 for w in row) for row in rows):
        raise ValueError('Use positive integer natural button widths.')
    if any(type(b) is not int or b < 0 for b in budgets):
        raise ValueError('Use nonnegative integer row budgets.')
    if not rows:
        return []
    ratio = min(Fraction(budget, sum(row)) for row, budget in zip(rows, budgets))
    if ratio < 1:
        return None
    return [[int(ratio * width) for width in row] for row in rows]


def scale_point_display(bar, index):
    """Return integer-display evidence without inferring a source observation."""
    raw = bar.get('raw_observations') or ()
    obs = raw[index] if index < len(raw) else None
    if obs is not None:
        return (*obs['source_px'], obs['frame']), 'source'
    # Reference frame is known for many historical bars even though their
    # original per-point observation is not. Placement is not a reference frame.
    clicks = bar.get('raw_click_points')
    pts = (clicks if clicks is not None and len(clicks) == len(bar['points']) else bar['points'])[index]
    ref = bar.get('reference_frame')
    return (*pts, ref), 'reference' if ref is not None else 'unknown'


def compatible_plane_choices(result):
    """Order only compatible candidates; prefer independent validation, then simplicity.

    This is an explanation/recommendation, not an automatic commitment.
    """
    candidates = result.get('candidates') or {}
    valid = [key for key in ('uniform', 'affine', 'homography')
             if key in candidates and not candidates[key].get('rejection_reasons')
             and candidates[key].get('domain_valid') is True
             and candidates[key].get('rank') == candidates[key].get('required_rank')]
    return sorted(valid, key=lambda key: candidates[key].get('validation_status') != 'held_out')


def scale_rank_progress(cal, diagnostics, *, result=None, pending=False, has_bars=False):
    """Display the latest measured rank, never a stale candidate as the new rank."""
    if pending:
        return '—', '—', '—'
    d = result if result is not None else diagnostics
    candidates = d.get('candidates') or {}
    absolute = ('✓' if scale_absolute_available(cal, diagnostics) or
                d.get('absolute_scale') or any(c.get('constraint_count', 0) and
                c.get('matrix_px_to_cm') is not None for c in candidates.values()) else '—')
    def rank(key):
        v = candidates.get(key, {}).get('rank', d.get(key+'_rank', diagnostics.get(key+'_rank') if result is None else None))
        return str(v) if v is not None else '—' if has_bars else '0'
    return absolute, rank('affine'), rank('homography')


def scale_bar_role(bar, constraints):
    """Read-only classification matching historical angle-only evidence rules."""
    role = bar.get('role')
    if role is not None:
        return role
    has_lengths = any(k in bar and bar[k] is not None and
                      not (isinstance(bar[k], (list, tuple)) and len(bar[k]) == 0)
                      for k in ('length_cm', 'lengths_cm', 'segments_cm', 'segment_cm'))
    if not has_lengths and any(bar['id'] in (c.get('line_a'), c.get('line_b')) for c in constraints):
        return 'direction_only'
    return 'metric_ruler'
