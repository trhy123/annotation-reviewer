"""Actionable display hints. No proposed measurement is used by the solver."""
import math

import numpy as np

from app.i18n import tr


def correction_rows(diagnostics):
    key = diagnostics.get('selected_model') or diagnostics.get('requested_model')
    report = diagnostics.get('candidates', {}).get(key, diagnostics)
    rows = {}
    for quantity, unit in (('length', 'cm'), ('angle', 'deg')):
        for source in (quantity + '_residuals', 'cv_' + quantity + '_predictions'):
            for item in report.get(source, ()):
                if item.get('severity') not in ('warning', 'error') or not item.get('prediction_precise', True):
                    continue
                expected, predicted = item.get('expected_' + unit), item.get('predicted_' + unit)
                if expected is None or predicted is None or not math.isfinite(predicted):
                    continue
                if quantity == 'length':
                    target = item['line'], item['segment']
                    label = f'{target[0]}:P{target[1]+1}–P{target[1]+2}'
                    suffix = ' cm'
                else:
                    target = item['line_a'], item['line_b']
                    label = ' ∠ '.join(target)
                    suffix = '°'
                held = source.startswith('cv_')
                limit = item.get('predictive_limit' if held else 'limit_' + unit)
                text = tr('{label} · input {a} · independent prediction {b}' if held else
                          '{label} · input {a} · fitted {b}', label=label,
                          a=f'{expected:.4g}{suffix}', b=f'{predicted:.4g}{suffix}')
                if limit is not None:
                    text += tr(' · tolerance ±{value}', value=f'{limit:.3g}{suffix}')
                rows[target] = (text, *target)
    return list(rows.values())


def needs_independent_bar(calibration, diagnostics=None):
    from ui.geometry_diagnostics import holdout_notices, validation_only
    if validation_only(calibration):
        return False
    if holdout_notices(calibration):
        return True
    diag = diagnostics or (calibration.get('diagnostics') if isinstance(calibration, dict) else None) or {}
    model = diag.get('selected_model') or diag.get('requested_model')
    if model not in ('affine', 'homography'):
        return False
    fit = diag.get('candidates', {}).get(model, diag)
    return (fit.get('rank', 0) < fit.get('required_rank', 0)
            or fit.get('validation_status') == 'insufficient_validation')


def suggested_bars(lines, size):
    # Prefer a missing direction, then distance from parallel measured rulers.
    # A direction-only line is not a known length.
    size = np.asarray(size, float)
    if min(size) < 2:
        return []
    measured = []
    for line in lines:
        if (line.get('role') == 'direction_only' or len(line.get('points', ())) < 2 or
                not (line.get('lengths_cm') or line.get('segments_cm') or line.get('length_cm'))):
            continue
        a, b = np.asarray(line['points'], float)[[0, -1]]
        if (length := np.linalg.norm(b-a)) > 0:
            measured.append(((b-a)/length, (a+b)/2))
    choices = []
    for name, vector in [('horizontal', (1, 0)), ('vertical', (0, 1)),
                         ('diagonal ↘', (1, 1)), ('diagonal ↗', (1, -1))]:
        unit = np.asarray(vector) / np.linalg.norm(vector)
        normal = np.array([-unit[1], unit[0]])
        parallel = [mid for direction, mid in measured if abs(direction @ unit) > .92]
        centers = [size/2 + normal * k * min(size) for k in (0., -.23, .23)]
        center = max(centers, key=lambda c: min((abs((c-p) @ normal) for p in parallel), default=0.))
        extent = min(min(x, n-1-x) / abs(u) for u, x, n in zip(unit, center, size) if u)
        half = .76 * extent * unit
        gap = min((abs((center-p) @ normal) for p in parallel), default=0.)
        score = (not parallel, gap / min(size) - .1*len(parallel))
        choices.append((score, name, [tuple(center-half), tuple(center+half)]))
    choices.sort(key=lambda entry: entry[0], reverse=True)
    return [(name, pair) for _, name, pair in choices[:2]]
