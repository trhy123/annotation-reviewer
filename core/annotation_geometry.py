"""Map exported source box centres through the saved Camera and Scale reference."""

import numpy as np
import pandas as pd

from core.camera_geometry import saved_camera_motion, transform_points_homography
from core.scale_calibration import calibration_type, normalize_calibration, pixels_to_metric


def registered_export_coordinates(rows, metadata):
    """Return unsmoothed centimetres and their coordinate contract for one frozen snapshot."""
    camera = metadata.get('camera_anchor_keyframes') or {}
    calibration = normalize_calibration(metadata.get('scale_calibration'), metadata.get('scale_px_per_cm'))
    if calibration is None or isinstance(calibration, dict) and calibration.get('space') == 'camera_canvas':
        raise ValueError('Saved Scale has no usable source-image reference')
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
    stable = motion.to_reference(frames[valid].astype(int), xy[valid])
    native = transform_points_homography(stable, stable_to_scale)
    coordinates = np.full(xy.shape, np.nan)
    coordinates[valid] = pixels_to_metric(calibration, native, origin_px=tuple(origin))
    if not np.isfinite(coordinates[has_pixel]).all():
        raise ValueError('Some source positions are outside the saved coordinate domain')
    contract = dict(version=1, unit='cm', space='registered_hive' if has_hive else 'stable_image_origin',
                    camera_engine=motion.key, scale_model=calibration_type(calibration),
                    scale_reference_frame=reference, hive_reference_frame=origin_frame,
                    smoothing='none')
    return coordinates, contract
