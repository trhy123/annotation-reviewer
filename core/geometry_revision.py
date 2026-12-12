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

from core.camera_geometry import (FLOAT_CAMERA, CAMERA_REVIEW_POLICY, camera_geometry_fingerprint,
                                  projection_domain_mask, saved_camera_motion, transform_points_homography)
from core.scale_calibration import UNIFORM_SCALE, PLANAR_SCALE, SCALE_EVIDENCE, _matrix_scale_summary
from core.scale_calibration import (needs_directional_scale_compatibility, calibration_to_json_value,
                                    fit_planar_calibration, fixed_local_field, line_metric_fits, load_saved_calibration,
                                    resolve_effective_scale_calibration, ruler_line_calibration)


def _inherited_uniform_scale(scale):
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
    return dict(stored, type='uniform', geometry_engine_version=UNIFORM_SCALE, uniform_basis=basis)


def saved_plane_with_domain(scale, corners):
    """Validate the saved coefficients on a declared domain without fitting clicks."""
    if scale.get('space', 'source') != 'source' or 'input_to_scale_px' in scale:
        return None
    plane = load_saved_calibration(dict(scale, geometry_engine_version=PLANAR_SCALE, measurement_roi_px=corners))
    if plane is None or not projection_domain_mask([plane['matrix_px_to_cm']], corners)[0]:
        return None
    if not plane.get('mean'):
        mean, bounds = _matrix_scale_summary(np.asarray(plane['matrix_px_to_cm']), plane['lines'])
        if not np.isfinite(mean):
            return None
        plane['mean'] = mean
        if not np.isclose(*bounds):
            plane['range'] = list(bounds)
    return calibration_to_json_value(plane)


def compare_camera_revision(before, after, frames, corners):
    """Count all frames and compare only pairs with finite transforms in the review region."""
    from collections import Counter

    previous, candidate = Counter(), Counter()
    first_invalid = None
    paired, max_delta = 0, 0.
    for frame in frames:
        old, new = before.matrix(frame), after.matrix(frame)
        old_valid, new_valid = projection_domain_mask([old, new], corners)
        previous[before.frame_quality(frame)['status'] if old_valid else 'unregistered_on_roi'] += 1
        candidate[after.frame_quality(frame)['status'] if new_valid else 'unregistered_on_roi'] += 1
        if not (old_valid and new_valid):
            first_invalid = first_invalid or frame
            continue
        paired += 1
        delta = transform_points_homography(corners, old) - transform_points_homography(corners, new)
        max_delta = max(max_delta, float(np.linalg.norm(delta, axis=1).max()))
    return dict(total=len(frames), paired=paired, previous=dict(previous), candidate=dict(candidate),
                first_invalid=first_invalid, max_delta_px=max_delta if paired else None)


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
    directional = needs_directional_scale_compatibility(scale)
    # Reuse a persisted matrix verbatim. A new domain or a fixed integration
    # anchor changes the measurement contract and requires explicit review.
    plane = None
    if legacy and isinstance(scale, dict) and scale.get('type') in ('affine', 'homography'):
        if scale.get('measurement_roi_px') is not None:
            plane = saved_plane_with_domain(scale, scale['measurement_roi_px'])
        if plane is not None:
            candidate['scale_calibration'] = plane
        elif scale.get('matrix_px_to_cm', scale.get('matrix')) is not None:
            issues.append('confirm_measurement_roi')
    local_field = (legacy and not directional and isinstance(scale, dict)
                   and scale.get('type') == 'local_field' and bool(scale.get('lines') or scale.get('bars')))
    if local_field:
        issues.append('confirm_local_field_domain')
    if not (legacy or upgrade or directional):
        return report
    corners = [[0, 0], [width, 0], [width, height], [0, height]] if width and height else None
    uniform = _inherited_uniform_scale(scale)
    if not corners and uniform is None and not directional and plane is None:
        return dict(report, status='legacy', issues=['missing_video_dimensions'])
    if upgrade and (not corners or not camera.get('keyframes')):
        issues.append('missing_video_dimensions' if not corners else 'missing_camera_anchors')
    elif upgrade:
        old_review = camera.get('review') or {}
        review = dict(policy=CAMERA_REVIEW_POLICY, roi_px=old_review.get('roi_px', corners),
                      observation_sigma_px=old_review.get('observation_sigma_px', 1.),
                      max_disagreement_px=old_review.get('max_disagreement_px', 2.),
                      timeline=old_review.get('timeline') or metadata.get('geometry_timeline') or dict(fps=video.get('fps')))
        before = saved_camera_motion(camera)
        revised = dict(camera, geometry_engine_version=FLOAT_CAMERA, review=review,
                       geometry_reference_frame=getattr(before, 'reference_frame', before.bounds[0]))
        after = saved_camera_motion(revised)
        frames = range(1, int(video.get('total_frames') or before.bounds[1]) + 1)
        comparison = compare_camera_revision(before, after, frames, review['roi_px'])
        report['camera_comparison'] = comparison
        if comparison['first_invalid'] is not None:
            issues.append('unregistered_frame_' + str(comparison['first_invalid']))
        report['max_camera_delta_px'] = comparison['max_delta_px']
        if (comparison['max_delta_px'] or 0) > 1e-8:
            issues.append('camera_coordinates_changed')
        candidate['camera_anchor_keyframes'] = revised
        if scale and not legacy:
            issues.append('review_scale_binding')
    if plane is not None or local_field or 'confirm_measurement_roi' in issues:
        if upgrade:
            report['camera_candidate'] = candidate['camera_anchor_keyframes']
            candidate['camera_anchor_keyframes'] = old['camera_anchor_keyframes']
            report['camera_review_issues'] = [i for i in issues if not i.startswith('confirm_')] or ['review_scale_binding']
            issues[:] = [i for i in issues if i.startswith('confirm_')]
        report['status'] = 'equivalent' if plane is not None else 'review'
        return report
    if upgrade and scale and not legacy and not directional:
        # A complete saved Scale is not a request to replace the Camera too.
        # Expose Camera's support losses separately, so Scale-only review can
        # use its existing coordinate registration without hiding those losses.
        report['camera_candidate'] = candidate['camera_anchor_keyframes']
        report['camera_review_issues'] = issues.copy() or ['camera_review_changes_frame_quality']
        candidate['camera_anchor_keyframes'] = old['camera_anchor_keyframes']
        report.update(status='review', issues=[], scale_review_status='current')
        return report
    if directional:
        fitted, resolution = resolve_effective_scale_calibration(scale, mode='upgrade_candidate', image_size=(width, height),
                                                                 camera_active=active)
        if upgrade:
            # The compatibility plane uses the already saved Camera reference.
            report['camera_review_issues'] = issues.copy()
            report['camera_candidate'] = candidate['camera_anchor_keyframes']
            candidate['camera_anchor_keyframes'] = old['camera_anchor_keyframes']
        status = resolution['status']
        if fitted is not None and status == 'derived_directional_scale' and active:
            motion = saved_camera_motion(camera)
            reference = fitted['lines'][0]['reference_frame']
            pose = motion.matrix(reference)
            if not np.isfinite(pose).all() or np.linalg.matrix_rank(pose) != 3:
                fitted, resolution = None, dict(status='unregistered_scale_reference')
                status = resolution['status']
        report['scale_resolution'] = resolution
        if fitted is not None and status == 'derived_directional_scale':
            fitted['camera_geometry_fingerprint'] = camera_geometry_fingerprint(camera)
            candidate['scale_calibration'] = calibration_to_json_value(fitted)
            report.update(status='review', issues=['confirm_first_tick_cross_scale'])
        elif status == 'no_absolute_length' and not upgrade and not scale.get('lines'):
            report.update(status='legacy', issues=['missing_scale_observations'])
        elif status == 'no_absolute_length' and not upgrade and scale.get('geometry_engine_version') == SCALE_EVIDENCE:
            report.update(status='current', issues=[])
        else:
            report.update(status='legacy', issues=[status])
        return report
    if uniform is not None:
        if upgrade:
            # The uniform ratio is algebraically equivalent without changing Camera status or support.
            report['camera_review_issues'] = issues.copy() or ['camera_review_changes_frame_quality']
            report['camera_candidate'] = candidate['camera_anchor_keyframes']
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
            reference = motion.reference_frame or 1
            projected = []
            for line in lines:
                raw = line['raw_observations']
                points = motion.to_reference([r['frame'] for r in raw], [r['source_px'] for r in raw])
                if not np.isfinite(points).all():
                    return dict(report, status='legacy', issues=issues + ['unregistered_scale'])
                # Raw observations are authoritative; do not reuse an older
                # raw_click_points array in a newly registered coordinate space.
                projected.append(dict(line, points=points.tolist(), raw_click_points=points.tolist(),
                                      reference_frame=reference))
            if scale['type'] == 'local_field':
                fit = fixed_local_field(dict(scale, lines=projected), anchor_px=[0, 0], domain_px=[0, 0, width, height])
                if fit['field_domain_review'] != 'sampled_no_fold':
                    return dict(report, status='legacy', issues=issues + ['fold_or_invalid_derivative'])
            elif len(projected) == 1:
                line = projected[0]
                direction = np.subtract(line['points'][-1], line['points'][0])
                try:
                    fit = ruler_line_calibration(line, positive_direction_px=direction)
                except ValueError as exc:
                    return dict(report, status='legacy', issues=issues + ['ruler_review_required', str(exc)])
                issues.append('review_transverse_assumption')
            else:
                result = fit_planar_calibration(projected, scale.get('constraints'), pixel_corners=corners)
                fit = result['calibration']
                if fit is None:
                    return dict(report, status='legacy', issues=issues + [result['status']])
            candidate['scale_calibration'] = dict(calibration_to_json_value(fit),
                camera_geometry_fingerprint=camera_geometry_fingerprint(candidate['camera_anchor_keyframes'] or {}))
            issues.append('confirm_measurement_roi')
    if upgrade and uniform is None and not issues:
        issues.append('camera_review_changes_frame_quality')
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
