"""Model selection and ruler appearance helpers (no Qt or fitting dependency)."""

from zlib import crc32

SCALE_MODE_KEYS = frozenset(('auto', 'uniform', 'ruler_1d', 'restricted', 'affine', 'homography', 'local_field'))

def saved_scale_mode(cal):
    if isinstance(cal, (int, float)):
        return 'uniform'
    if isinstance(cal, dict):
        if cal.get('geometry_engine_version') == 'restricted-ruler-v2':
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
    for ruler in item.get('cv_uncertain_rulers', []):
        mark(ruler, 'warning')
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
