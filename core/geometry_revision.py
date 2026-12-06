"""Non-destructive review of saved geometry. Run with python -m core.geometry_revision."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import os
import tempfile
from contextlib import closing
from pathlib import Path

import numpy as np

from core.camera_geometry import (CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY, camera_geometry_fingerprint,
                                  projection_domain_mask, saved_camera_motion, transform_points_homography)
from core.scale_calibration import (calibration_to_json_value, fit_planar_calibration, fixed_local_field,
                                    line_metric_fits, ruler_line_calibration)


def _inherited_uniform_scale(scale, corners):
    if isinstance(scale, (int, float)) and not isinstance(scale, bool):
        stored, basis = dict(type='uniform', mean=scale), 'legacy_scalar'
    elif isinstance(scale, dict) and scale.get('type') in ('uniform', 'scalar') and not scale.get('geometry_engine_version'):
        stored, basis = scale, 'inherited_legacy_uniform'
    else:
        return None
    mean = stored.get('mean')
    if (not isinstance(mean, (int, float)) or not np.isfinite(mean) or mean <= 0
            or stored.get('space', 'source') != 'source' or 'input_to_scale_px' in stored):
        return None
    # Some historical payloads tagged uniform still used varying local fits.
    # Inherit isotropy only when all saved intervals use the same constant.
    if not np.allclose(stored.get('range', mean), mean, rtol=1e-9, atol=1e-12):
        return None
    for line in stored.get('lines', stored.get('bars', [])):
        for fit in line_metric_fits(line):
            a, _, c = fit['coeff']
            if abs(c) > 1e-12 or not np.isclose(a, mean, rtol=1e-9, atol=1e-12):
                return None
    matrix = stored.get('matrix_px_to_cm', stored.get('matrix'))
    if matrix is not None and not np.allclose(matrix, np.diag([1/mean, 1/mean, 1]), rtol=1e-9, atol=1e-12):
        return None
    result = dict(stored, type='uniform', geometry_engine_version='uniform-v2', uniform_basis=basis)
    if corners:
        result.setdefault('measurement_roi_px', corners)
    return result


def inspect_revision(metadata):
    old = {key: metadata.get(key) for key in ('scale_calibration', 'camera_anchor_keyframes')}
    candidate = dict(old)
    issues = []
    report = dict(previous=old, candidate=candidate, status='current', issues=issues)
    video = metadata.get('info_video') or {}
    width, height = video.get('size') or [video.get('width'), video.get('height')]
    camera = old['camera_anchor_keyframes'] or {}
    scale = old['scale_calibration']
    active = camera.get('enabled', bool(camera.get('keyframes')))
    upgrade = active and (camera.get('review') or {}).get('policy') != CAMERA_REVIEW_POLICY
    legacy = bool(scale) and not (isinstance(scale, dict) and scale.get('geometry_engine_version'))
    if not legacy and not upgrade:
        return report
    corners = [[0, 0], [width, 0], [width, height], [0, height]] if width and height else None
    uniform = _inherited_uniform_scale(scale, corners)
    if not corners and uniform is None:
        return dict(report, status='legacy', issues=['missing_video_dimensions'])
    if upgrade and (not corners or not camera.get('keyframes')):
        issues.append('missing_video_dimensions' if not corners else 'missing_camera_anchors')
    elif upgrade:
        review = dict(policy=CAMERA_REVIEW_POLICY, roi_px=corners, observation_sigma_px=1.,
                      max_disagreement_px=2., timeline=metadata.get('geometry_timeline') or dict(fps=video.get('fps')))
        revised = dict(camera, geometry_engine_version=CAMERA_ENGINE_V2, review=review)
        before, after = saved_camera_motion(camera), saved_camera_motion(revised)
        frames = range(1, int(video.get('total_frames') or before.bounds[1]) + 1)
        delta = 0.
        for frame in frames:
            matrix = after.matrix(frame)
            previous_matrix = before.matrix(frame)
            if not projection_domain_mask([previous_matrix, matrix], corners).all():
                issues.append('unregistered_frame_' + str(frame))
                break
            change = transform_points_homography(corners, previous_matrix) - transform_points_homography(corners, matrix)
            delta = max(delta, float(np.linalg.norm(change, axis=1).max()))
        report['max_camera_delta_px'] = delta
        if delta > 1e-8:
            issues.append('camera_coordinates_changed')
        candidate['camera_anchor_keyframes'] = revised
        if scale and not legacy:
            issues.append('review_scale_binding')
    if uniform is not None:
        if issues:
            # An equivalent Scale revision can use the exact historical Camera.
            report['camera_review_issues'] = issues.copy()
            issues.clear()
            candidate['camera_anchor_keyframes'] = old['camera_anchor_keyframes']
        if uniform.get('lines') or uniform.get('bars'):
            uniform['camera_geometry_fingerprint'] = camera_geometry_fingerprint(candidate['camera_anchor_keyframes'] or {})
        candidate['scale_calibration'] = uniform
    elif legacy:
        lines = scale.get('lines', [])
        if scale.get('space') == 'camera_canvas':
            issues.append('legacy_canvas_transform')
        if not lines:
            issues.append('missing_scale_observations')
        for line in lines:
            raw = line.get('raw_observations', [])
            for i in range(len(line['points'])):
                if i >= len(raw) or not raw[i] or not raw[i].get('frame'):
                    issues.append(f"missing_observation_{line.get('id')}_{i + 1}")
        if not any(item.startswith(('missing_', 'legacy_canvas')) for item in issues):
            motion = saved_camera_motion(candidate['camera_anchor_keyframes'] or {})
            reference = motion.bounds[0] if motion.bounds else 1
            projected = []
            for line in lines:
                raw = line['raw_observations']
                points = motion.to_reference([r['frame'] for r in raw], [r['source_px'] for r in raw])
                if not np.isfinite(points).all():
                    return dict(report, status='legacy', issues=issues + ['unregistered_scale'])
                projected.append(dict(line, points=points.tolist(), reference_frame=reference))
            if scale['type'] == 'local_field':
                fit = fixed_local_field(dict(scale, lines=projected), anchor_px=[0, 0], domain_px=[0, 0, width, height])
                if fit['field_domain_review'] != 'sampled_no_fold':
                    return dict(report, status='legacy', issues=issues + ['fold_or_invalid_derivative'])
            elif len(projected) == 1:
                line = projected[0]
                direction = np.subtract(line['points'][-1], line['points'][0])
                fit = ruler_line_calibration(line, positive_direction_px=direction)
                issues.append('review_transverse_assumption')
            else:
                result = fit_planar_calibration(projected, scale.get('constraints'), pixel_corners=corners)
                fit = result['calibration']
                if fit is None:
                    return dict(report, status='legacy', issues=issues + [result['status']])
            candidate['scale_calibration'] = dict(calibration_to_json_value(fit),
                camera_geometry_fingerprint=camera_geometry_fingerprint(candidate['camera_anchor_keyframes'] or {}))
            issues.append('confirm_measurement_roi')
    report['status'] = 'equivalent' if not issues else 'review'
    if any(issue.startswith(('missing_', 'legacy_canvas', 'unregistered_', 'review_scale_binding')) for issue in issues):
        report['status'] = 'legacy'
    return report


def migrate_copy(path, directory, *, apply=False):
    from examples.analysis_example.utils.readers import _metadata_sqlite
    path, directory = Path(path).resolve(), Path(directory).resolve()
    _, metadata = _metadata_sqlite(path, metadata_only=True)
    report = inspect_revision(metadata)
    with path.open('rb') as stream:
        source_digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    report.update(source=str(path), sha256=source_digest)
    if not apply or report['status'] != 'equivalent':
        return report
    directory.mkdir(parents=True, exist_ok=True)
    # Use one SQLite snapshot for the backup, revision and content identity, including WAL.
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        snapshot = Path(tmp) / 'original.sqlite'
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as src, closing(sqlite3.connect(snapshot)) as db:
            src.backup(db)
        _, metadata = _metadata_sqlite(snapshot, metadata_only=True)
        with snapshot.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        report = dict(inspect_revision(metadata), source=str(path), sha256=source_digest, snapshot_sha256=digest)
        if report['status'] != 'equivalent':
            return report
        base = directory / (path.stem + '-' + digest[:16])
        backup, result = Path(str(base) + '.original.sqlite'), Path(str(base) + '.revision.sqlite')
        report.update(backup=str(backup), revision=str(result))
        try:
            os.link(snapshot, backup)
        except FileExistsError:
            with backup.open('rb') as stream:
                if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                    raise ValueError('Existing backup differs from the source snapshot')
        staging = Path(tmp) / 'revision.sqlite'
        with closing(sqlite3.connect(snapshot)) as src, closing(sqlite3.connect(staging)) as db:
            src.backup(db)
            updates = dict(report['candidate'], geometry_revision=dict(report, activated=True))
            db.executemany('INSERT OR REPLACE INTO metadata(key,value) VALUES (?,?)',
                           [(k, json.dumps(v, allow_nan=False)) for k,v in updates.items() if v is not None])
            db.commit()
        try:
            os.link(staging, result)
        except FileExistsError:
            with closing(sqlite3.connect(result.as_uri() + '?mode=ro', uri=True)) as db:
                row = db.execute("SELECT value FROM metadata WHERE key='geometry_revision'").fetchone()
            if not row or json.loads(row[0]).get('snapshot_sha256') != digest:
                raise FileExistsError(result)
        return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('files', nargs='+', type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--apply', action='store_true', help='Create separate equivalent revisions and backups')
    args = parser.parse_args()
    for source in args.files:
        try:
            print(json.dumps(migrate_copy(source, args.out.resolve(), apply=args.apply), allow_nan=False))
        except Exception as exc:
            print(json.dumps(dict(source=str(source), status='error', error=str(exc))))
