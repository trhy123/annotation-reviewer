"""Manual acquisition evidence is independent of the decoded playback clock."""
from datetime import datetime, timezone
from fractions import Fraction
import json

import pandas as pd
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
                               QLineEdit, QMessageBox, QPlainTextEdit)
from app.i18n import tr
from core.annotation_geometry import geometry_fingerprint
from core.camera_geometry import camera_geometry_fingerprint
from core.scale_calibration import scale_definition_fingerprint
from media.analysis_clock import resolve_analysis_timeline
from ui.widgets import QComboBox


def timeline_for_save(window):
    session = window.session
    video = session.metadata.get('info_video') or {}
    saved = session.metadata.get('geometry_timeline') or video.get('geometry_timeline') or {}
    current = window.geometry_timeline() if session.video_path else {}
    if current.get('video_sample_sha256') and saved.get('video_sample_sha256') and (
            current['video_sample_sha256'] != saved['video_sample_sha256']):
        raise ValueError(tr('The annotation and video fingerprints differ. Check the video before saving.'))
    clock = dict(saved)
    if current.get('video_sample_sha256'):
        if current.get('decoded_picture_count'):
            resolve_analysis_timeline(dict(geometry_timeline=current), registered_timeline=saved)
            for key in ('pts_us', 'decoded_fps', 'stream', 'first_pts_s'):
                clock.pop(key, None)
            clock.update(current)
        else:
            for key, value in current.items():
                clock.setdefault(key, value)
    clock.setdefault('fps', video.get('fps') or session.fps or 0.)
    clock.setdefault('fps_source', 'unspecified')
    clock.setdefault('experiment_time', dict(mode='unknown'))
    clock['frame_numbering'] = 'decoded_order_1_based'
    validated = resolve_analysis_timeline(dict(geometry_timeline=clock))
    for field in ('timestamp_source', 'rate_verified', 'experiment_verified'):
        clock[field] = validated[field]
    return clock


def review_states(window):
    points = window.compact_session_metadata()
    fingerprints = dict(scale=scale_definition_fingerprint(window.compact_scale_calibration()),
                        camera=camera_geometry_fingerprint(window.compact_camera_state()),
                        origin=geometry_fingerprint((points.get('markers') or {}).get('origin') or points.get('axis_origin')))
    previous = window.session.metadata.get('geometry_review_states') or {}
    result = {}
    for key, digest in fingerprints.items():
        state = previous.get(key) or {}
        result[key] = state if state.get('fingerprint') == digest else dict(reviewed=False, fingerprint=digest)
    return result


def track_warnings(session, selected):
    start, end = session.working_analysis_start_frame or 1, session.working_analysis_end_frame
    rows = session.working_df
    if not end or rows is None or not {'frame', 'track_id'} <= set(rows):
        return ''
    frame = pd.to_numeric(rows.frame, errors='coerce')
    valid = frame.between(start, end) & frame.mod(1).eq(0)
    if selected:
        valid &= rows.track_id.isin(selected)
    frames = frame[valid].groupby(rows.track_id[valid]).agg(['nunique', 'size', 'max'])
    if selected:
        frames = frames.reindex(list(selected)).fillna(0)
    missing = end - start + 1 - frames['nunique']
    early = frames['max'] < end
    duplicates = frames['size'] > frames['nunique']
    affected = frames[(missing > 0) | duplicates]
    if affected.empty:
        return ''
    lines = [tr('Window {a}–{b} · {n} tracks to check', a=start, b=end, n=len(affected))]
    for key in affected.index[:10]:
        lines.append(tr('ID {id} · missing {n} · last frame {last} · duplicates {d}',
                        id=key, n=int(missing[key]), last=int(frames.loc[key, 'max']),
                        d=int(frames.loc[key, 'size']-frames.loc[key, 'nunique']))
                     + (' · ' + tr('Ends early') if early[key] else ''))
    return '\n'.join(lines)


def show_time_review(window):
    if window.annotation_commit_busy():
        return
    session = window.session
    try:
        clock = timeline_for_save(window)
    except ValueError as exc:
        QMessageBox.warning(window, tr('Time and review'), str(exc))
        return
    states = review_states(window)
    previous = clock['experiment_time']
    dialog = QDialog(window)
    dialog.setWindowTitle(tr('Time and review'))
    layout = QFormLayout(dialog)
    layout.addRow(tr('Playback:'), QLabel(f"{clock['timestamp_source']} · {clock.get('decoded_fps') or clock.get('fps')} fps · "
                                         f"{clock.get('decoded_picture_count', '—')}"))
    mode = QComboBox()
    for key, label in [('unknown', tr('Unknown')), ('original', tr('Original speed')),
                       ('fixed', tr('Fixed speed ratio')), ('mapped', tr('Time mapping'))]:
        mode.addItem(label, key)
    mode.setCurrentIndex(max(0, mode.findData(previous.get('mode'))))
    layout.addRow(tr('Experiment time:'), mode)
    confirmation = clock.get('cfr_confirmation') or {}
    rate = QLineEdit(str(confirmation.get('fps', '')))
    rate.setPlaceholderText(tr('Only for confirmed constant playback cadence'))
    rate.setEnabled(not (clock.get('pts_us') or clock.get('decoded_fps')))
    layout.addRow(tr('Confirmed CFR (fps):'), rate)
    capture = QLineEdit(str(previous.get('capture_fps', '')))
    layout.addRow(tr('Capture (fps):'), capture)
    factor = QLineEdit(str(previous.get('factor', '')))
    factor.setPlaceholderText(tr('Experiment seconds / playback seconds'))
    layout.addRow(tr('Time factor:'), factor)
    mapping = QPlainTextEdit()
    mapping.setMaximumHeight(88)
    mapping.setPlaceholderText('{"knots":[[1,0],[101,4000000]]}')
    extra = {k: previous[k] for k in ('knots', 'experiment_us', 'experiment_end_us', 'source_frames', 'duration_preserved') if k in previous}
    if extra:
        mapping.setPlainText(json.dumps(extra))
    layout.addRow(tr('Mapping (JSON):'), mapping)
    evidence = QLineEdit(previous.get('evidence') or confirmation.get('evidence', ''))
    evidence.setObjectName('experimentEvidence')
    layout.addRow(tr('Evidence:'), evidence)
    reason = QLineEdit(confirmation.get('fps_override_reason', ''))
    layout.addRow(tr('FPS override reason:'), reason)

    def changed():
        capture.setEnabled(mode.currentData() == 'fixed')
        factor.setEnabled(capture.isEnabled())
        mapping.setEnabled(mode.currentData() in ('mapped', 'original', 'fixed'))
    mode.currentIndexChanged.connect(changed)
    changed()
    checks = {}
    for key, label in [('scale', tr('Scale')), ('camera', tr('Camera')), ('origin', tr('Origin'))]:
        check = checks[key] = QCheckBox(label)
        check.setChecked(bool(states[key].get('reviewed')))
        layout.addRow(tr('Manually reviewed:') if key == 'scale' else '', check)
    warning = track_warnings(session, window.selected_track_ids)
    if warning:
        layout.addRow(QLabel(warning))
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    layout.addRow(buttons)
    buttons.rejected.connect(dialog.reject)

    def accept():
        now = datetime.now(timezone.utc).isoformat()
        data = dict(clock)
        proof = evidence.text().strip()
        policy = dict(mode=mode.currentData(), evidence=proof, source='reviewer', reviewed_at=now)
        try:
            if rate.isEnabled():
                data.pop('cfr_confirmation', None)
                if rate.text().strip():
                    fraction = Fraction(rate.text().strip())
                    resolve_analysis_timeline(dict(geometry_timeline=data), confirmed_cfr_fps=float(fraction),
                                              time_evidence=proof, fps_override_reason=reason.text())
                    data['cfr_confirmation'] = dict(fps=float(fraction), fps_fraction=str(fraction), evidence=proof,
                        source='reviewer', confirmed_at=now, fps_override_reason=reason.text().strip())
            if capture.isEnabled():
                if capture.text().strip():
                    policy['capture_fps'] = float(capture.text())
                playback = float((data.get('cfr_confirmation') or {}).get('fps') or data['fps'])
                policy['factor'] = float(factor.text()) if factor.text().strip() else playback / float(capture.text())
            if mapping.isEnabled() and mapping.toPlainText().strip():
                extra = json.loads(mapping.toPlainText())
                if not isinstance(extra, dict) or set(extra) - {'knots', 'experiment_us', 'experiment_end_us', 'source_frames', 'duration_preserved'}:
                    raise ValueError(tr('Invalid time mapping.'))
                policy.update(extra)
            data['experiment_time'] = policy
            result = resolve_analysis_timeline(dict(geometry_timeline=data))
            if policy['mode'] != 'unknown' and not result['experiment_verified']:
                raise ValueError(tr('Confirm playback cadence or supply an experiment time mapping.'))
        except (ValueError, TypeError, ZeroDivisionError, OverflowError) as exc:
            QMessageBox.warning(dialog, tr('Time and review'), str(exc))
            return
        for key, check in checks.items():
            states[key] = dict(fingerprint=states[key]['fingerprint'], reviewed=check.isChecked(), reviewed_at=now)
        session.metadata.update(geometry_timeline=data, geometry_review_states=states)
        session.mark_metadata_dirty()
        window.update_window_title()
        dialog.accept()
    buttons.accepted.connect(accept)
    dialog.exec()
