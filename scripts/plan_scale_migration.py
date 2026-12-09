"""Read-only Scale migration inventory; never alters or activates a project.

Run from the repository root:
    python scripts/plan_scale_migration.py project.sqlite --out migration-plan

``automatic`` means eligible for the planned saved-result migration pipeline,
not that a project was written or that sampled coordinates validate every row.
Complete 2-D models and explicit 1-D intent remain unchanged. Existing Camera
models may be explicitly frozen once; Camera model/policy upgrades are separate.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

import numpy as np
import pandas as pd

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.annotation_geometry import registered_annotation_rows
from core.camera_geometry import CAMERA_REVIEW_POLICY, camera_geometry_fingerprint
from core.camera_solution import analysis_camera_motion, freeze_camera_solution
from core.geometry_revision import _inherited_uniform_scale
from core.scale_binding import fixed_source_scale_binding
from core.scale_calibration import (calibration_to_json_value, load_saved_calibration, normalize_calibration,
                                    fit_planar_calibration, needs_directional_scale_compatibility, resolve_effective_scale_calibration,
                                    scale_definition_fingerprint)
from examples.analysis_example.utils.readers import AR_APPLICATION_ID, AR_SCHEMA_VERSION, _json_load
from media.analysis_clock import resolve_analysis_timeline

POLICY = 'saved-geometry-results-plan-v2'
BLOCKING_RESOLUTIONS = {
    'incomplete_ruler_intervals', 'missing_ruler_points', 'unsupported_scale_version',
    'invalid_saved_scale', 'missing_source_scale_reference', 'missing_measurement_area',
}
CONDITIONAL_LEVELS = {'conditional_minimum_constraints', 'conditional_uncertain_validation',
                      'conditional_ruler_observations'}
INFORMATIONAL_FIT_WARNINGS = {'noise_tolerated_ruler_observation', 'noise_tolerated_residual'}


def file_sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _json_safe(value):
    """JSON has no NaN: report unavailable numeric values explicitly as null."""
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [_json_safe(v) for v in value]
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def _identity(path):
    wal = Path(str(path) + '-wal')
    wal_size = wal.stat().st_size if wal.is_file() else 0
    # SQLite may create an empty WAL while opening a read-only WAL-mode DB;
    # an empty sidecar contains no additional source records.
    return dict(sha256=file_sha256(path), bytes=path.stat().st_size,
                wal_sha256=file_sha256(wal) if wal_size else None, wal_bytes=wal_size)


def _snapshot_metadata_rows(path, sample_size):
    """Read metadata and sparse rows in one SQLite read transaction, including WAL."""
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        if db.execute('PRAGMA application_id').fetchone()[0] != AR_APPLICATION_ID:
            raise ValueError('Not an Annotation Reviewer result database')
        if db.execute('PRAGMA user_version').fetchone()[0] != AR_SCHEMA_VERSION:
            raise ValueError('Unsupported result database schema')
        metadata = {k: _json_load(v) for k, v in db.execute('SELECT key,value FROM metadata')}
        if metadata.get('has_reviewed') is False:
            raise ValueError('Raw inference cache has no reviewed annotations')
        actual = {row[1] for row in db.execute('PRAGMA table_info(reviewed_detections)')}
        declared = metadata.get('columns')
        if not isinstance(declared, list) or not declared or any(c not in actual for c in declared):
            raise ValueError('Missing or inconsistent metadata.columns')
        if not {'frame', 'x', 'y'} <= actual:
            raise ValueError('Reviewed annotations need source frame, x and y columns')
        count, low, high = db.execute('SELECT COUNT(*),MIN(rowid),MAX(rowid) FROM reviewed_detections').fetchone()
        fields = [name for name in declared if name not in {'_review_uid', '_row_hash', '_row_order'}]
        quote = lambda s: '"' + s.replace('"', '""') + '"'
        select = ','.join(quote(name) for name in fields)
        ids = np.unique(np.linspace(low, high, min(sample_size, count)).astype(np.int64)) if count else []
        sampled = {}
        for rowid in ids:
            row = db.execute(f'SELECT rowid,{select} FROM reviewed_detections WHERE rowid>=? ORDER BY rowid LIMIT 1',
                             (int(rowid),)).fetchone()
            if row is not None:
                sampled[row[0]] = row[1:]
        rows = pd.DataFrame(list(sampled.values()), columns=fields)
        for col in metadata.get('json_columns', []):
            if col in rows:
                rows[col] = rows[col].map(_json_load)
    return metadata, rows, dict(total_rows=count, sampled_rows=len(rows), sample_rule='evenly_spaced_sqlite_rowid',
                                full_row_validation=False)


def _camera_scope(metadata):
    camera = metadata.get('camera_anchor_keyframes') or {}
    loaded = analysis_camera_motion(camera)
    active = loaded.active
    return dict(active=active, saved_model=camera.get('model', 'auto'),
                action='preserve_saved_camera', reference_frame=loaded.reference_frame,
                solution_status=loaded.solution_status, solution_sha256=loaded.solution_sha256,
                separate_review_needed=active and (camera.get('review') or {}).get('policy') != CAMERA_REVIEW_POLICY)


def classify_scale(metadata, target_model=None, *, persist_missing_coefficients=False, click_sigma_px=None):
    """Classify an in-memory Scale-only proposal using shared application fitting."""
    prior = copy.deepcopy(metadata.get('scale_calibration'))
    fit_prior = copy.deepcopy(prior)
    if click_sigma_px is not None:
        sigma = float(click_sigma_px)
        if not np.isfinite(sigma) or sigma <= 0:
            raise ValueError('click_sigma_px must be a finite positive measurement uncertainty.')
        if not isinstance(fit_prior, dict) or (target_model is None and not needs_directional_scale_compatibility(prior)):
            raise ValueError('Changing click uncertainty needs an explicit model target or an incomplete directional model.')
        fit_prior['click_sigma_px'] = sigma
    video = metadata.get('info_video') or {}
    size = video.get('size') or (video.get('width'), video.get('height'))
    camera = metadata.get('camera_anchor_keyframes') or {}
    active = _camera_scope(metadata)['active']
    effective, resolution = resolve_effective_scale_calibration(fit_prior, metadata.get('scale_px_per_cm'),
                                                               image_size=size, camera_active=active, mode='upgrade_candidate')
    status = resolution['status']
    result = dict(classification='unchanged', reasons=[], resolution=resolution, previous_scale=prior,
                  candidate_scale=prior, assumption=None, camera=_camera_scope(metadata))
    if click_sigma_px is not None:
        result['click_uncertainty'] = dict(requested_sigma_px=sigma, previous_sigma_px=prior.get('click_sigma_px', 1.),
                                           source='explicit_migration_manifest')
    if target_model is not None:
        if target_model not in ('uniform', 'affine', 'homography'):
            raise ValueError('A batch target must be uniform, affine or homography.')
        if not isinstance(prior, dict) or not prior.get('lines'):
            return dict(result, candidate_scale=None, classification='blocked', reasons=['missing_scale_observations'])
        if prior.get('space', 'source') != 'source' or (active and fixed_source_scale_binding(prior) is None
                and len({line.get('reference_frame') for line in prior['lines']}) != 1):
            return dict(result, candidate_scale=None, classification='blocked', reasons=['missing_source_scale_reference'])
        if active and any(not line.get('reference_frame') for line in prior['lines']):
            return dict(result, candidate_scale=None, classification='blocked', reasons=['missing_source_scale_reference'])
        try:
            width, height = size
            roi = prior.get('measurement_roi_px') or [[0.,0.],[width,0.],[width,height],[0.,height]]
            fit = fit_planar_calibration(prior['lines'], prior.get('constraints'), pixel_corners=roi,
                                         requested=target_model, click_sigma_px=float(fit_prior.get('click_sigma_px',1.)))
        except (ValueError, KeyError, TypeError, ArithmeticError, np.linalg.LinAlgError) as error:
            return dict(result, candidate_scale=None, classification='blocked', reasons=['invalid_scale_evidence'],
                        target_diagnostics=dict(detail=str(error), ruler_id=getattr(error,'ruler_id',None),
                            missing_segments=getattr(error,'missing_segments',()),missing_points=getattr(error,'missing_points',())))
        fitted = fit.get('calibration')
        candidate = calibration_to_json_value(fitted) if fitted is not None else None
        if isinstance(candidate, dict) and active:
            candidate['camera_geometry_fingerprint'] = camera_geometry_fingerprint(camera)
        result.update(candidate_scale=candidate, classification='needs_review',
                      reasons=['explicit_model_requires_review'] if candidate is not None else [fit['status']],
                      target_diagnostics={k:v for k,v in fit.items() if k != 'calibration'})
        return result
    if status in BLOCKING_RESOLUTIONS:
        result.update(classification='blocked', reasons=[status])
        return result
    if status == 'ruler_review_required' or status == 'insufficient_directional_evidence':
        result.update(classification='needs_review', reasons=[status])
        return result
    if status == 'no_scale' and isinstance(prior, dict) and prior:
        return dict(result, classification='blocked', reasons=['invalid_saved_scale'])
    if status in ('no_scale', 'no_absolute_length'):
        result['reasons'] = [status]
        return result
    if needs_directional_scale_compatibility(prior):
        if status != 'derived_directional_scale' or not isinstance(effective, dict):
            result.update(classification='needs_review', reasons=[status])
            return result
        candidate = calibration_to_json_value(effective)
        candidate['original_scale_sha256'] = scale_definition_fingerprint(prior)
        candidate['camera_geometry_fingerprint'] = camera_geometry_fingerprint(camera)
        result.update(classification='automatic', candidate_scale=candidate,
                      reasons=['complete_longitudinal_evidence_default_first_tick_cross_axis'],
                      assumption='equal_along_and_transverse_scale_at_first_tick')
    else:
        uniform = _inherited_uniform_scale(prior)
        if uniform is not None:
            if uniform.get('lines') or uniform.get('bars'):
                uniform['camera_geometry_fingerprint'] = camera_geometry_fingerprint(camera)
            result.update(classification='automatic', candidate_scale=calibration_to_json_value(uniform),
                          reasons=['algebraically_equivalent_uniform'])
        elif persist_missing_coefficients and isinstance(prior, dict) and load_saved_calibration(prior) is None:
            candidate = calibration_to_json_value(effective)
            if candidate is None:
                return dict(result, classification='blocked', reasons=['invalid_saved_scale'])
            result.update(classification='automatic',candidate_scale=candidate,reasons=['persist_complete_legacy_scale'])
        else:
            result['reasons'] = ['explicit_1d_intent_preserved' if isinstance(prior, dict) and
                                 prior.get('dimension_intent') == '1d_only' else 'saved_complete_model_preserved']
    diagnostics = (result['candidate_scale'] or {}).get('diagnostics', {}) if isinstance(result['candidate_scale'], dict) else {}
    review_reasons = diagnostics.get('review_reasons') or (result['candidate_scale'].get('review_reasons')
                    if isinstance(result['candidate_scale'], dict) else None)
    diagnostic_reasons = set(review_reasons or ())
    manual_reasons = diagnostic_reasons - INFORMATIONAL_FIT_WARNINGS
    validation_level = str(diagnostics.get('validation_level') or '')
    # Ordinary clicks within the accepted error budget are not unresolved
    # model evidence. Keep their diagnostics while allowing a complete default
    # directional upgrade. Unknown reasons and conditional validation remain
    # opt-in; shared interval budgets, holdouts and ambiguity are not waived.
    if result['classification'] == 'automatic':
        result['nonblocking_warnings'] = sorted(diagnostic_reasons & INFORMATIONAL_FIT_WARNINGS)
        if manual_reasons or validation_level in CONDITIONAL_LEVELS or validation_level.startswith('conditional_'):
            result.update(classification='needs_review', reasons=['conditional_fit_requires_review'],
                          manual_review_reasons=sorted(manual_reasons))
    return result


def plan_metadata(metadata, rows, *, target_model=None, frame_count_source='declared_frame_count',
                  persist_missing_coefficients=False, click_sigma_px=None):
    """Build pre/post coordinate contracts and sampled differences without saving."""
    original = copy.deepcopy(metadata)
    result = classify_scale(metadata, target_model, persist_missing_coefficients=persist_missing_coefficients,
                            click_sigma_px=click_sigma_px)
    result.update(policy=POLICY, action='plan_only_no_database_write', original_scale_sha256=
                  scale_definition_fingerprint(metadata.get('scale_calibration')))
    result['candidate_scale_sha256'] = scale_definition_fingerprint(result['candidate_scale'])
    try:
        timeline = resolve_analysis_timeline(metadata, (metadata.get('camera_anchor_keyframes') or {}).get('review'))
        result['time'] = {key: timeline.get(key) for key in ('timestamp_source', 'rate_verified', 'fps',
                                                          'decoded_picture_count', 'video_sample_sha256')}
        result['time']['separate_review_needed'] = not timeline['rate_verified']
    except (ValueError, TypeError, KeyError) as exc:
        result['time'] = dict(separate_review_needed=True, error=str(exc))
        result.update(classification='blocked', reasons=[*result['reasons'], 'conflicting_or_invalid_source_clock'])
        return result
    result['scale_classification'] = result['classification']
    before_metadata = copy.deepcopy(metadata)
    old_camera = metadata.get('camera_anchor_keyframes') or {}
    result['previous_camera'] = copy.deepcopy(old_camera)
    result['candidate_camera'] = copy.deepcopy(old_camera)
    if result['camera']['active'] and result['camera']['solution_status'] != 'saved_camera_solution':
        if result['camera']['solution_status'] != 'missing_saved_camera_solution':
            result.update(classification='blocked', reasons=[*result['reasons'], 'invalid_or_stale_saved_camera_solution'])
            return result
        try:
            # Explicit upgrade work may fit the existing Camera once. Preserve
            # its chosen model/policy; the analysis Reader only sees this result.
            total = (metadata.get('info_video') or {}).get('total_frames')
            frozen = freeze_camera_solution(old_camera, total, frame_count_source=frame_count_source)
            result['candidate_camera'] = frozen
            before_metadata['camera_anchor_keyframes'] = frozen
            result['camera'].update(action='freeze_existing_policy_without_model_change',
                candidate_solution_sha256=analysis_camera_motion(frozen).solution_sha256)
            if result['classification'] == 'unchanged':
                result['classification'] = 'automatic'
            result['reasons'].append('save_final_camera_solution_once')
        except (ValueError, TypeError, OverflowError, np.linalg.LinAlgError) as exc:
            result['camera']['error'] = str(exc)
            result.update(classification='needs_review' if result['classification'] != 'blocked' else 'blocked',
                          reasons=[*result['reasons'], 'camera_solution_requires_review'])
            return result
    if result['classification'] == 'blocked' or (target_model is not None and result['candidate_scale'] is None):
        return result
    try:
        # If the historical file lacks final Scale parameters, reconstruct its
        # old rule only within this explicit planning tool for a labeled baseline.
        # This result is never a hidden fit in read_sqlite/read_csv.
        prior = metadata.get('scale_calibration')
        if (result['scale_classification'] == 'automatic' and prior is not None
                and load_saved_calibration(prior) is None):
            replay = calibration_to_json_value(normalize_calibration(prior))
            if replay is not None:
                before_metadata['scale_calibration'] = replay
                result['baseline_scale_source'] = 'explicit_planner_reconstruction_of_historical_rule'
        old, before = registered_annotation_rows(rows, before_metadata, scale_mode='saved')
        after_metadata = dict(metadata, scale_calibration=result['candidate_scale'],
                              camera_anchor_keyframes=result['candidate_camera'])
        new, after = registered_annotation_rows(rows, after_metadata, scale_mode='saved')
        result['contracts'] = dict(before=before, after=after)
        old_xy = np.column_stack([old['registered_x_cm'], old['registered_y_cm']])
        new_xy = np.column_stack([new['registered_x_cm'], new['registered_y_cm']])
        paired = np.isfinite(old_xy).all(axis=1) & np.isfinite(new_xy).all(axis=1)
        delta = np.linalg.norm(new_xy[paired] - old_xy[paired], axis=1)
        dimension = '2d'
        if before.get('unit') == after.get('unit') == 'cm_along_ruler':
            old_s, new_s = np.asarray(old['registered_ruler_s_cm']), np.asarray(new['registered_ruler_s_cm'])
            paired = np.isfinite(old_s) & np.isfinite(new_s)
            delta = np.abs(new_s[paired] - old_s[paired])
            dimension = '1d'
        result['sample_comparison'] = dict(rows=len(rows), paired=int(paired.sum()), coordinate_dimension=dimension,
            before_status=dict(Counter(old['metric_status'])), after_status=dict(Counter(new['metric_status'])),
            max_coordinate_delta_cm=float(delta.max()) if len(delta) else None,
            median_coordinate_delta_cm=float(np.median(delta)) if len(delta) else None,
            note='Model difference on sampled rows; not physical ground-truth error or full-cohort acceptance.')
        if result['classification'] == 'automatic':
            allowed = {'valid', 'extrapolated'}
            if after.get('unit') == 'cm_along_ruler':
                allowed.add('valid_1d')
            invalid = sorted({str(s) for s in new['metric_status'] if s not in allowed})
            if after.get('scale_status') != 'available' or invalid:
                result.update(classification='needs_review', reasons=[*result['reasons'],
                              'candidate_coordinate_registration_needs_review'])
                result['candidate_registration_issues'] = invalid or [after.get('scale_status')]
    except (ValueError, TypeError, KeyError, np.linalg.LinAlgError) as exc:
        result['coordinate_error'] = str(exc)
        result.update(classification='blocked', reasons=[*result['reasons'], 'coordinate_contract_error'])
    if scale_definition_fingerprint(metadata) != scale_definition_fingerprint(original):
        raise RuntimeError('Planning unexpectedly changed input metadata')
    return result


def plan_file(path, *, sample_size=256):
    path = Path(path).resolve()
    if sample_size < 2:
        raise ValueError('sample_size must be at least 2')
    before = _identity(path)
    metadata, rows, sample = _snapshot_metadata_rows(path, sample_size)
    result = plan_metadata(metadata, rows)
    after = _identity(path)
    result.update(source=str(path), source_identity=before, source_unchanged=before == after,
                  metadata_sha256=scale_definition_fingerprint(metadata), sample=sample)
    if before != after:
        result.update(classification='blocked', reasons=[*result['reasons'], 'source_changed_during_read'])
        result['source_identity_after'] = after
    if before['wal_bytes']:
        result['snapshot_note'] = 'SQLite read transaction included WAL; apply must compare both DB and WAL or take a new snapshot.'
    return result


def _write_new_json(path, value):
    """Identical reruns are idempotent; never overwrite an existing different plan."""
    raw = (json.dumps(_json_safe(value), ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
    try:
        with Path(path).open('xb') as stream:
            stream.write(raw)
    except FileExistsError:
        if Path(path).read_bytes() != raw:
            raise FileExistsError(f'Existing plan differs; choose a fresh output directory: {path}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='+', type=Path, help='SQLite projects; directories are searched recursively')
    parser.add_argument('--out', required=True, type=Path, help='A new plan directory (contains JSON only)')
    parser.add_argument('--sample-size', type=int, default=256)
    args = parser.parse_args(argv)
    paths = sorted({p.resolve() for item in args.files for p in
                    (item.rglob('*.sqlite') if item.is_dir() else [item])})
    args.out.mkdir(parents=True, exist_ok=True)
    entries = []
    for path in paths:
        try:
            result = plan_file(path, sample_size=args.sample_size)
        except Exception as exc:
            result = dict(source=str(path), classification='blocked', reasons=['input_error'], error=str(exc),
                          action='plan_only_no_database_write', policy=POLICY)
        token = hashlib.sha256(str(path).encode('utf-8')).hexdigest()[:12]
        report_name = f'{path.stem}-{token}.plan.json'
        _write_new_json(args.out / report_name, result)
        entries.append(dict(source=str(path), classification=result['classification'], reasons=result['reasons'],
                            report=report_name, source_identity=result.get('source_identity')))
        print(json.dumps(entries[-1], ensure_ascii=False))
    manifest = dict(policy=POLICY, action='plan_only_no_database_write',
                    counts=dict(Counter(item['classification'] for item in entries)), entries=entries,
                    next_step='Full-row and domain validation on copied projects before any explicit apply implementation.')
    _write_new_json(args.out / 'manifest.json', manifest)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
