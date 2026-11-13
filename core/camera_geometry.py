from __future__ import annotations

import math

import numpy as np


def interpolate_camera_points(frames, sample_frames, sample_points):
    """Interpolate one anchor in integer pixels, holding its end positions outside its range."""
    frames = np.asarray(frames, dtype=np.int64)
    keys = np.asarray(sample_frames, dtype=np.int64)
    points = np.asarray(sample_points, dtype=float)
    right = np.searchsorted(keys, frames, side='right')
    left = np.maximum(right - 1, 0)
    right = np.minimum(right, len(keys) - 1)
    ratio = (np.clip(frames, keys[0], keys[-1]) - keys[left]) / np.maximum(keys[right] - keys[left], 1)
    return np.rint(points[left] + (points[right] - points[left]) * ratio[:, None])


def translation_matrices(offsets):
    matrices = np.broadcast_to(np.eye(3, dtype=float), (len(offsets), 3, 3)).copy()
    matrices[:, :2, 2] = offsets
    return matrices


def inverse_camera_matrices(matrices):
    """Invert a stack of camera transforms, with identity for singular frames."""
    matrices = np.asarray(matrices, dtype=float).reshape(-1, 3, 3)
    if np.all(matrices[:, :, :2] == np.eye(3)[:, :2]) and np.all(matrices[:, 2, 2] == 1):
        return translation_matrices(-matrices[:, :2, 2])
    try:
        return np.linalg.inv(matrices)
    except np.linalg.LinAlgError:
        inverses = np.empty_like(matrices)
        for index, matrix in enumerate(matrices):
            try:
                inverses[index] = np.linalg.inv(matrix)
            except np.linalg.LinAlgError:
                inverses[index] = np.eye(3, dtype=float)
        return inverses


def transform_points_homography(points, matrix):
    """Apply one projective transform, marking invalid projections with NaN."""
    values = np.asarray(points, dtype=float).reshape(-1, 2)
    homogeneous = np.column_stack([values, np.ones(len(values), dtype=float)])
    projected = (np.asarray(matrix, dtype=float).reshape(3, 3) @ homogeneous.T).T
    denominator = projected[:, 2]
    valid = np.isfinite(projected).all(axis=1) & (np.abs(denominator) > 1e-9)
    result = np.full_like(values, np.nan)
    result[valid] = projected[valid, :2] / denominator[valid, None]
    return result


def expanded_motion_bounds(inverses, width, height, *, include_reference=True, whole_polygons=False, pad=4):
    """Return padded integer bounds around the inverse-warped video corners."""
    corners = np.array([[0, 0, 1], [width, 0, 1], [width, height, 1], [0, height, 1]], dtype=float)
    projected = (np.asarray(inverses, dtype=float).reshape(-1, 3, 3) @ corners.T).transpose(0, 2, 1)
    denominator = projected[:, :, 2]
    valid = np.isfinite(projected).all(axis=2) & (np.abs(denominator) > 1e-9)
    if whole_polygons:
        valid &= valid.all(axis=1, keepdims=True)
    points = projected[:, :, :2][valid] / denominator[valid, None]
    if include_reference or not len(points):
        points = np.concatenate((points, corners[:, :2]))
    min_x, min_y = points.min(axis=0)
    max_x, max_y = points.max(axis=0)
    return math.floor(min_x) - pad, math.floor(min_y) - pad, math.ceil(max_x) + pad, math.ceil(max_y) + pad
