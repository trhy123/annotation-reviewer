from __future__ import annotations

import math
from typing import Any

import cv2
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


def transform_trail_polylines(trails, matrix):
    if not trails or matrix is None or np.array_equal(matrix, np.eye(3)):
        return trails
    ends = np.cumsum([len(trail['points']) for trail in trails])
    points = transform_points_homography([point for trail in trails for point in trail['points']], matrix)
    if not np.isfinite(points).all():
        return [dict(trail, points=part.tolist()) for trail, part in zip(trails, np.split(points, ends[:-1]))
                if np.isfinite(part).all()]
    coordinates = points.tolist()
    return [dict(trail, points=coordinates[start:end])
            for trail, start, end in zip(trails, [0, *ends[:-1]], ends)]


def camera_motion_from_anchors(
    current_points: list[tuple[int, int]],
    reference_points: list[tuple[int, int]],
    activity_points: list[tuple[int, int]] | None = None,
    *, threshold: float = 1.0,
) -> dict[str, Any]:
    if not current_points or not reference_points:
        return {"active": False, "dx": 0, "dy": 0, "model": "none", "homography": np.eye(3, dtype=float).tolist()}
    count = min(len(current_points), len(reference_points))
    cur = np.array(current_points[:count], dtype=np.float64)
    ref = np.array(reference_points[:count], dtype=np.float64)
    absolute_deltas = cur - ref
    activity_base = ref
    if activity_points:
        activity_count = min(count, len(activity_points))
        if activity_count > 0:
            activity_base = np.array(activity_points[:activity_count], dtype=np.float64)
            cur_for_activity = cur[:activity_count]
        else:
            cur_for_activity = cur
    else:
        cur_for_activity = cur
    movement_deltas = cur_for_activity - activity_base
    movement = float(np.max(np.linalg.norm(movement_deltas, axis=1))) if len(movement_deltas) else 0.0
    absolute_movement = float(np.max(np.linalg.norm(absolute_deltas, axis=1))) if len(absolute_deltas) else 0.0
    active = bool(movement > 0.0 and movement >= threshold)
    centroid_delta = np.mean(movement_deltas, axis=0) if len(movement_deltas) else np.array([0.0, 0.0])
    dx = int(round(float(centroid_delta[0]))) if active else 0
    dy = int(round(float(centroid_delta[1]))) if active else 0
    matrix = np.eye(3, dtype=float)
    model = "translation"
    inliers = int(count)
    if absolute_movement > 0.0:
        if count == 1 or np.all(absolute_deltas == absolute_deltas[0]):
            matrix[:2, 2] = np.rint(absolute_deltas[0])
            model = "translation"
        elif count == 2:
            ref_vec = ref[1] - ref[0]
            cur_vec = cur[1] - cur[0]
            ref_len = float(np.linalg.norm(ref_vec))
            cur_len = float(np.linalg.norm(cur_vec))
            if ref_len > 1.0e-6 and cur_len > 1.0e-6:
                scale = cur_len / ref_len
                ref_angle = math.atan2(float(ref_vec[1]), float(ref_vec[0]))
                cur_angle = math.atan2(float(cur_vec[1]), float(cur_vec[0]))
                theta = cur_angle - ref_angle
                cos_t = math.cos(theta)
                sin_t = math.sin(theta)
                a = scale * cos_t
                b = scale * sin_t
                ref_center = np.mean(ref, axis=0)
                cur_center = np.mean(cur, axis=0)
                tx = float(cur_center[0] - (a * ref_center[0] - b * ref_center[1]))
                ty = float(cur_center[1] - (b * ref_center[0] + a * ref_center[1]))
                matrix = np.array([[a, -b, tx], [b, a, ty], [0.0, 0.0, 1.0]], dtype=float)
                model = "similarity"
            else:
                matrix = np.array([[1.0, 0.0, float(dx)], [0.0, 1.0, float(dy)], [0.0, 0.0, 1.0]], dtype=float)
                model = "translation"
        elif count == 3:
            affine = cv2.getAffineTransform(ref[:3].astype(np.float32), cur[:3].astype(np.float32))
            if affine is not None and np.isfinite(affine).all():
                matrix = np.vstack([affine.astype(float), [0.0, 0.0, 1.0]])
                model = "affine"
            else:
                matrix = np.array([[1.0, 0.0, float(dx)], [0.0, 1.0, float(dy)], [0.0, 0.0, 1.0]], dtype=float)
                model = "translation"
        else:
            method = cv2.RANSAC if count > 4 else 0
            found, mask = cv2.findHomography(ref, cur, method, max(1.0, threshold))
            if found is not None and np.isfinite(found).all() and abs(float(found[2, 2])) > 1.0e-9:
                matrix = found / float(found[2, 2])
                model = "perspective"
                if mask is not None:
                    inliers = int(np.asarray(mask).astype(bool).sum())
            else:
                affine, mask = cv2.estimateAffine2D(ref, cur, method=cv2.RANSAC, ransacReprojThreshold=max(1.0, threshold))
                if affine is not None and np.isfinite(affine).all():
                    matrix = np.vstack([affine.astype(float), [0.0, 0.0, 1.0]])
                    model = "affine"
                    if mask is not None:
                        inliers = int(np.asarray(mask).astype(bool).sum())
                else:
                    matrix = np.array([[1.0, 0.0, float(dx)], [0.0, 1.0, float(dy)], [0.0, 0.0, 1.0]], dtype=float)
                    model = "translation"
    else:
        model = "none"
    return {
        "active": active,
        "dx": dx,
        "dy": dy,
        "source": "keyframe",
        "model": model,
        "anchor_count": int(count),
        "inlier_count": int(inliers),
        "homography": matrix.tolist(),
    }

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


class TrailCameraMotion:
    """Camera transforms shared by trail compilation, picking and rendering."""

    def __init__(self, key, samples, legacy_motion, threshold):
        self.key = key
        self.samples = tuple((tuple(frames), tuple(points)) for frames, points in samples if frames)
        self.legacy_motion = legacy_motion
        self.threshold = threshold

    def matrices(self, frames):
        if self.samples:
            points = [interpolate_camera_points(frames, keys, values) for keys, values in self.samples]
            reference = [values[0] for _, values in self.samples]
            if len(points) == 1:
                return translation_matrices(points[0] - reference[0])
            return np.asarray([camera_motion_from_anchors(list(current), reference, list(current),
                                                            threshold=self.threshold)['homography']
                               for current in zip(*points)], dtype=float)
        result = []
        for frame in frames:
            motion = self.legacy_motion.get(int(frame), {})
            matrix = np.eye(3)
            raw = motion.get('homography')
            if raw is not None:
                shape = np.asarray(raw, dtype=float).reshape(3, 3)
                if np.isfinite(shape).all() and abs(shape[2, 2]) > 1e-9:
                    result.append(shape / shape[2, 2])
                    continue
            dx, dy = float(motion.get('dx', 0)), float(motion.get('dy', 0))
            if motion.get('active') and math.hypot(dx, dy) >= self.threshold:
                matrix[:2, 2] = (round(dx), round(dy))
            result.append(matrix)
        return np.asarray(result, dtype=float)

    def matrix(self, frame):
        return self.matrices([int(frame)])[0]

    def reference_points(self, points):
        if not len(points):
            return points
        values = np.asarray(points, dtype=float)
        xy = self.to_reference(values[:, 0], values[:, 1:3])
        return [(int(frame), float(x), float(y)) for frame, (x, y) in zip(values[:, 0], xy)
                if math.isfinite(x) and math.isfinite(y)]

    def to_reference(self, frames, points):
        if not len(points):
            return points
        unique, indexes = np.unique(np.asarray(frames, dtype=np.int64), return_inverse=True)
        matrices = inverse_camera_matrices(self.matrices(unique))
        if np.all(matrices[:, :, :2] == np.eye(3)[:, :2]) and np.all(matrices[:, 2, 2] == 1):
            return points + matrices[indexes, :2, 2]
        result = np.empty((len(points), 2), dtype=float)
        for start in range(0, len(points), 65536):
            end = min(start + 65536, len(points))
            selected = matrices[indexes[start:end]]
            projected = np.einsum('nij,nj->ni', selected[:, :, :2], points[start:end]) + selected[:, :, 2]
            scale = projected[:, 2]
            result[start:end] = projected[:, :2] / np.where(abs(scale) > 1e-9, scale, np.nan)[:, None]
        return result
