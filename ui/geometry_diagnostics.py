"""Localized, accessible review messages; raw diagnostic codes stay in reports."""
from __future__ import annotations

from html import escape
import re

from app.i18n import TranslatedText, display_text, tr


def geometry_issue_text(code):
    code = str(code)
    if code == 'some_rulers_not_independently_validated':
        return tr('Some bars lack independent checks')
    if code == 'held_out_prediction_uncertain':
        return tr('Uncertain held-out prediction')
    if code == 'camera_coordinates_changed':
        return tr('The proposed Camera changes registered coordinates.')
    if code == 'review_scale_binding':
        return tr('Check the Scale registration before applying the proposed Camera.')
    if code == 'camera_review_changes_frame_quality':
        return tr('Review frame availability for the proposed Camera.')
    if code == 'confirm_measurement_roi':
        return tr('Check the measurement area before applying the saved matrix.')
    if code == 'assumed_cross_axis':
        return tr('Using the declared cross-axis assumption.')
    if code == 'confirm_local_field_domain':
        return tr('Check the Local field measurement area and integration anchor before applying.')
    if code == 'exploratory_local_field':
        return tr('Exploratory local field. Independent planar measurements are needed to validate it.')
    if match := re.fullmatch(r'unregistered_frame_(\d+)', code):
        return tr('Insufficient Camera support at frame {frame}. The proposed motion cannot map it to the reference frame. Check anchors there or keep the current Camera.', frame=match[1])
    if match := re.fullmatch(r'missing_observation_(.+)_(\d+)', code):
        return tr('{ruler} point {point}: source observation is missing.', ruler=match[1], point=match[2])
    return tr(code)


def validation_only(calibration):
    """The selected plane is usable. Only the independent check is missing."""
    if not isinstance(calibration, dict):
        return False
    diag = calibration.get('diagnostics') or {}
    name = diag.get('selected_model') or calibration.get('type')
    fit = (diag.get('candidates') or {}).get(name) or diag
    if (name not in ('uniform', 'affine', 'homography') or not fit.get('required_rank')
            or fit.get('rank') != fit['required_rank'] or fit.get('domain_valid') is not True
            or fit.get('rejection_reasons') or fit.get('cv_invalid_holdouts') or fit.get('cv_invalid_rulers')
            or fit.get('cv_uncertain_rulers') or ruler_warning(calibration)):
        return False
    reasons = set(diag.get('review_reasons', ())) | set(fit.get('review_reasons', ()))
    return (not reasons - {'some_rulers_not_independently_validated'}
            and (fit.get('validation_status') == 'insufficient_validation' or bool(fit.get('cv_skipped_rulers')))
            and all(row.get('reason') == 'insufficient_training_constraints'
                    for row in fit.get('cv_skipped_rulers', ())))


def scale_status_style(calibration, state, warning=False):
    if state == 'conflict':
        return 'color: #ef5350;'
    if warning or state in ('conditional', 'incomplete', 'choice'):
        return 'color: #d19b37;'
    if calibration is None or state == 'pending':
        return ''
    from PySide6.QtGui import QGuiApplication, QPalette
    dark = QGuiApplication.palette().color(QPalette.Window).lightness() < 128
    if validation_only(calibration):
        return 'color: #82ccff;' if dark else 'color: #247cb5;'
    return 'color: #67d791;' if dark else 'color: #188346;'


def holdout_notices(calibration):
    """Identify the omitted observations, separately from residual errors."""
    if not isinstance(calibration, dict):
        return []
    diag = calibration.get('diagnostics') or {}
    selected = diag.get('selected_model') or calibration.get('type')
    fit = (diag.get('candidates') or {}).get(selected) or diag
    notices = []
    if ids := fit.get('cv_uncertain_rulers'):
        notices.append(tr('Unstable without {bars}', bars=', '.join(ids)))
    if skipped := fit.get('cv_skipped_rulers'):
        weak = [item['ruler_id'] for item in skipped if item.get('reason') == 'weak_training_design']
        insufficient = [item['ruler_id'] for item in skipped if item.get('reason') != 'weak_training_design']
        if weak:
            notices.append(tr('Poor constraint distribution without {bars}', bars=', '.join(weak)))
        if insufficient:
            notices.append(tr('Insufficient constraints without {bars}', bars=', '.join(insufficient)))
    if ids := fit.get('cv_invalid_rulers'):
        notices.append(tr('Cannot predict without {bars}', bars=', '.join(ids)))
    elif fit.get('cv_invalid_holdouts'):
        notices.append(tr('Some held-out predictions could not be computed.'))
    return notices


def ruler_warning(calibration):
    """Report the first highlighted residual of the active fit on the Scale panel."""
    if not isinstance(calibration, dict):
        return None
    diag = calibration.get('diagnostics') or {}
    selected = diag.get('selected_model') or calibration.get('type')
    fit = (diag.get('candidates') or {}).get(selected) or diag
    for review in diag.get('ruler_observation_reviews', ()):
        for point in review.get('points', ()):
            if point.get('severity') == 'warning':
                return tr('{ruler}:P{point} · residual {error:.3g} px · limit {limit:.3g} px',
                          ruler=point['ruler_id'], point=point['point_index'] + 1,
                          error=point['total_px'], limit=point['limit_px'])
    return residual_message(fit, 'warning')


def residual_message(fit, severity):
    for row in fit.get('length_residuals', ()):
        if row.get('severity') == severity and row.get('limit_cm') is not None:
            i = row['segment'] + 1
            return tr('{ruler}:P{a}–P{b} · residual {error:+.3g} cm · limit {limit:.3g} cm',
                      ruler=row['line'], a=i, b=i + 1, error=row['error_cm'], limit=row['limit_cm'])
    for row in fit.get('angle_residuals', ()):
        if row.get('severity') == severity and row.get('limit_deg') is not None:
            return tr('{a} ∠ {b} · residual {error:+.3g}° · limit {limit:.3g}°',
                      a=row['line_a'], b=row['line_b'], error=row['error_deg'], limit=row['limit_deg'])
    return None


def evidence_label(target):
    key, index, *kind = target
    if kind == ['angle']:
        return f'{key} ∠ {index}'
    return f'{key}:P{index+1}' + (f'–P{index+2}' if kind else '')


def evidence_links(text):
    """Only local scale targets are links. All annotation text is escaped."""
    def render():
        pattern = r'([\w.-]+)(?::P(\d+)(?:[–-]P(\d+))?| ∠ ([\w.-]+))'
        def link(match):
            key, point, last, other = match.groups()
            target = f'angle/{key}/{other}' if other else f'{"interval" if last else "point"}/{key}/{int(point)-1}'
            return f'<a href="{target}">{match[0]}</a>'
        return re.sub(pattern, link, escape(str(display_text(text))))
    return TranslatedText(render)


def evidence_target(link):
    kind, key, value = link.split('/')
    if kind == 'angle':
        return key, value, kind
    return (key, int(value), kind) if kind == 'interval' else (key, int(value))


def diagnostic_html(entries):
    """Retain translation recipes, escape user IDs, and pair color with words."""
    entries = tuple(entries)

    def render():
        paragraphs = []
        for entry in entries:
            text = entry.get('text', '') if isinstance(entry, dict) else entry
            severity = entry.get('severity', '') if isinstance(entry, dict) else ''
            color = {'error': '#ef5350', 'warning': '#e8a137'}.get(severity)
            prefix = tr('Conflict') if severity == 'error' else tr('Review') if severity == 'warning' else ''
            label = (str(display_text(prefix)) + ' · ') if prefix else ''
            style = f'color:{color};font-weight:600;' if color else ''
            paragraphs.append('<p style="margin:3px 0;' + style + '">' +
                              str(evidence_links(label + str(display_text(text)))) + '</p>')
        return ''.join(paragraphs)

    return TranslatedText(render)
