"""Map exported source box centres through the saved Camera and Scale reference."""

import hashlib
import json

import numpy as np
import pandas as pd

from core.camera_geometry import camera_geometry_fingerprint, saved_camera_motion, transform_points_homography
from core.scale_calibration import (calibration_measurement_domain, calibration_metric_evidence,
                                    normalize_calibration, pixels_to_metric)


REGISTERED_COLUMNS = ('registered_x_px', 'registered_y_px', 'registered_x_cm', 'registered_y_cm',
                      'registered_ruler_s_cm', 'metric_status', 'metric_contract_id')


def geometry_fingerprint(value):
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(payload.encode('ascii')).hexdigest()


def registered_annotation_rows(rows, metadata):
    """Register original centres and return per-row QC in the saved Scale reference."""
    camera = metadata.get('camera_anchor_keyframes') or {}
    calibration = normalize_calibration(metadata.get('scale_calibration'), metadata.get('scale_px_per_cm'))
    if calibration is None or isinstance(calibration, dict) and calibration.get('space') == 'camera_canvas':
        raise ValueError('Saved Scale has no usable source-image reference')
    scale_evidence = calibration_metric_evidence(calibration)
    camera_hash = camera_geometry_fingerprint(camera)
    expected_camera = scale_evidence['assumptions'].get('camera_geometry_fingerprint')
    if expected_camera and expected_camera != camera_hash:
        raise ValueError('Scale depends on earlier Camera anchors. Review and apply the calibration before exporting.')
    if not camera:
        for column in ('camera_motion_dx', 'camera_motion_dy'):
            if column in rows and pd.to_numeric(rows[column], errors='coerce').fillna(0).ne(0).any():
                raise ValueError('Legacy Camera displacement lacks a reference-space contract')
    motion = saved_camera_motion(camera)
    lines = calibration.get('lines', ()) if isinstance(calibration, dict) else ()
    ruler_frames = {line['reference_frame'] for line in lines if 'reference_frame' in line}
    if motion.samples and len(ruler_frames) > 1:
        raise ValueError('Scale evidence spans incompatible reference frames')
    reference = next(iter(ruler_frames), None)
    stable_to_scale = motion.matrix(reference) if reference is not None else np.eye(3)
    markers = metadata.get('info_points') or {}
    hive = np.asarray([markers.get('hive_x_px'), markers.get('hive_y_px')], dtype=float)
    has_hive = np.isfinite(hive).all()
    origin_frame = markers.get('hive_reference_frame')
    if has_hive and motion.samples and origin_frame is None:
        raise ValueError('Camera is enabled but the Hive marker has no source frame')
    if has_hive and origin_frame is not None:
        hive = motion.to_reference([int(origin_frame)], hive.reshape(1, 2))[0]
    origin = transform_points_homography([hive if has_hive else np.zeros(2)], stable_to_scale)[0]

    frames = pd.to_numeric(rows['frame'], errors='coerce').to_numpy(float)
    xy = rows[['x', 'y']].apply(pd.to_numeric, errors='coerce').to_numpy(dtype=float)
    has_pixel = np.isfinite(xy).all(axis=1)
    valid = has_pixel & np.isfinite(frames) & (frames >= 1) & (frames == np.floor(frames))
    stable = np.full(xy.shape, np.nan)
    stable[valid] = motion.to_reference(frames[valid].astype(int), xy[valid])
    native = transform_points_homography(stable, stable_to_scale)
    inside = calibration_measurement_domain(calibration, native)
    status = np.full(len(rows), 'invalid_source_point', dtype=object)
    status[valid] = 'invalid_camera_projection'
    mapped = valid & np.isfinite(native).all(axis=1)
    status[mapped] = 'outside_measurement_domain'
    eligible = mapped & inside
    status[eligible] = 'invalid_scale_projection'
    coordinates = np.full(xy.shape, np.nan)
    coordinates[eligible] = pixels_to_metric(calibration, native[eligible], origin_px=tuple(origin))
    status[np.isfinite(coordinates).all(axis=1)] = 'valid'
    ruler = np.full(len(rows), np.nan)
    unit = 'cm'
    space = 'registered_hive' if has_hive else 'stable_image_origin'
    if scale_evidence['quality'] == 'longitudinal_only':
        from core.scale_calibration import ruler_axis_positions
        ruler[eligible] = ruler_axis_positions(calibration, native[eligible])
        status[eligible] = 'outside_ruler_support'
        status[np.isfinite(ruler)] = 'valid_1d'
        unit = 'cm_along_ruler'
        space = 'ruler_axis'
    elif scale_evidence['quality'] == 'observations_only':
        status[eligible] = 'no_accepted_scale'
        unit = 'pixel_only'
    axis = ('declared_plane_axes' if scale_evidence['quality'] in
            {'conditional_plane', 'plane_constraints_compatible'} else
            'along_ruler_from_first_tick' if unit == 'cm_along_ruler' else 'image_x_right_y_down')
    tags, counts = np.unique(status, return_counts=True)
    contract = dict(version=2, unit=unit, space=space, pixel_columns_space='camera_stabilized_reference',
                    camera_engine=motion.key, camera_evidence_sha256=camera_hash, scale=scale_evidence,
                    camera_review=motion.review, camera_model=motion.reviewed_model() if motion.review and motion.samples else camera.get('model'),
                    scale_evidence_sha256=geometry_fingerprint(metadata.get('scale_calibration')),
                    scale_reference_frame=reference, hive_reference_frame=origin_frame,
                    origin_px_in_scale=origin.tolist() if np.isfinite(origin).all() else None,
                    axes=axis, position='projected_source_box_center', smoothing='none',
                    source_save_revision=metadata.get('save_revision'), qc=dict(zip(tags.tolist(), counts.tolist())))
    contract['id'] = geometry_fingerprint(contract)
    return dict(zip(REGISTERED_COLUMNS, (*stable.T, *coordinates.T, ruler, status, contract['id']))), contract


def registered_export_coordinates(rows, metadata):
    """Compatibility API for callers requiring a complete two-coordinate result."""
    values, contract = registered_annotation_rows(rows, metadata)
    return np.column_stack([values['registered_x_cm'], values['registered_y_cm']]), contract
