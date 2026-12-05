from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np


CAMERA_MODE_MIN_POINTS = {"translation": 1, "similarity": 2, "affine": 3, "perspective": 4}
CAMERA_ENGINE_V1 = 'reviewer-integer-v1'
CAMERA_ENGINE_V2 = 'reviewer-float-v2'


def interpolate_available_camera_points(frames, keys, points, *, floating=False):
    """Interpolate only within this anchor's observed range."""
    frames = np.asarray(frames, dtype=np.int64)
    positions = interpolate_camera_points(frames, keys, points, floating=floating)
    positions[(frames < keys[0]) | (frames > keys[-1])] = np.nan
    return positions


def interpolate_camera_points(frames, sample_frames, sample_points, *, floating=False):
    """Interpolate image positions and hold each endpoint outside the sampled range."""
    frames = np.asarray(frames, dtype=np.int64)
    keys = np.asarray(sample_frames, dtype=np.int64)
    points = np.asarray(sample_points, dtype=float)
    right = np.searchsorted(keys, frames, side='right')
    left = np.maximum(right - 1, 0)
    right = np.minimum(right, len(keys) - 1)
    ratio = (np.clip(frames, keys[0], keys[-1]) - keys[left]) / np.maximum(keys[right] - keys[left], 1)
    positions = points[left] + (points[right] - points[left]) * ratio[:, None]
    return positions if floating else np.rint(positions)


def translation_matrices(offsets):
    matrices = np.broadcast_to(np.eye(3, dtype=float), (len(offsets), 3, 3)).copy()
    matrices[:, :2, 2] = offsets
    return matrices


def inverse_camera_matrices(matrices, *, strict=False):
    """Invert camera transforms. Strict consumers get NaNs for singular frames."""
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
                inverses[index] = np.nan if strict else np.eye(3, dtype=float)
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


def fit_camera_motion(ref, cur, mode, threshold, *, floating=False):
    """Fit the requested model or the next supported, non-degenerate one."""
    modes = list(CAMERA_MODE_MIN_POINTS)
    maximum = modes.index(mode) if mode in modes else len(modes) - 1
    count = len(ref)
    deltas = cur - ref
    translation_only = (np.allclose(deltas, deltas[0], atol=1e-9, rtol=0.) if floating else np.all(deltas == deltas[0]))
    if translation_only:
        maximum = 0
    for model in reversed(modes[:maximum + 1]):
        if count < CAMERA_MODE_MIN_POINTS[model]:
            continue
        if floating and model in {'perspective', 'affine'}:
            # Relative spread prevents a nearly collinear layout from supporting a plane fit.
            spreads = [np.linalg.svd(points - points.mean(axis=0), compute_uv=False) for points in (ref, cur)]
            if any(s[1] <= 1e-4 * s[0] for s in spreads):
                continue
        matrix = np.eye(3, dtype=float)
        inliers = count
        if model == "perspective":
            found, mask = cv2.findHomography(ref, cur, cv2.RANSAC if count > 4 else 0,
                                             max(1.0, threshold))
            if found is None or abs(found[2, 2]) <= 1e-9:
                continue
            matrix = found / found[2, 2]
            if mask is not None:
                inliers = int(mask.sum())
        elif model == "affine":
            design = np.column_stack((ref, np.ones(count)))
            coefficients, _, rank, _ = np.linalg.lstsq(design, cur, rcond=None)
            if rank < 3:
                continue
            matrix[:2] = coefficients.T
        elif model == "similarity":
            ref_center, cur_center = ref.mean(axis=0), cur.mean(axis=0)
            relative_ref, relative_cur = ref - ref_center, cur - cur_center
            norm_sq = np.square(relative_ref).sum()
            if norm_sq <= 1e-12:
                continue
            a = (relative_ref * relative_cur).sum() / norm_sq
            b = (relative_ref[:, 0] @ relative_cur[:, 1] - relative_ref[:, 1] @ relative_cur[:, 0]) / norm_sq
            matrix[:2, :2] = [[a, -b], [b, a]]
            matrix[:2, 2] = cur_center - matrix[:2, :2] @ ref_center
        else:
            delta = (cur - ref).mean(axis=0)
            matrix[:2, 2] = delta if floating else np.rint(delta)
            return matrix, model, inliers
        if np.isfinite(matrix).all() and abs(np.linalg.det(matrix)) > 1e-9:
            return matrix, model, inliers


def review_camera_models(reference, current, *, roi, mode='auto', observation_sigma_px, max_disagreement_px):
    """Review training evidence and extrapolation separately under the saved model cap."""
    ref, cur, region = (np.asarray(points, dtype=float).reshape(-1, 2) for points in (reference, current, roi))
    if not len(ref) or len(ref) != len(cur) or len(region) < 3 or mode not in (*CAMERA_MODE_MIN_POINTS, 'auto'):
        raise ValueError('Camera model review needs paired anchors, an ROI and a recognized model cap')
    if not (np.isfinite(np.vstack((ref, cur, region))).all() and math.isfinite(observation_sigma_px)
            and math.isfinite(max_disagreement_px) and observation_sigma_px > 0 and max_disagreement_px > 0):
        raise ValueError('Invalid Camera review points or tolerances')
    models = list(CAMERA_MODE_MIN_POINTS)
    models = models if mode == 'auto' else models[:models.index(mode) + 1]
    candidates, projections = {}, []
    for requested in models:
        matrix, fitted, inliers = fit_camera_motion(ref, cur, requested, observation_sigma_px, floating=True)
        if fitted != requested:
            candidates[requested] = dict(status='unsupported_or_degenerate')
            continue
        error = np.linalg.norm(transform_points_homography(ref, matrix) - cur, axis=1)
        domain = bool(projection_domain_mask([matrix], np.vstack((region, ref)))[0])
        compatible = bool(domain and np.isfinite(error).all() and np.max(error) <= 3 * observation_sigma_px)
        candidates[requested] = dict(status='compatible' if compatible else 'invalid_domain' if not domain else 'residual_exceeds_noise',
                                     residuals_px=error.tolist(), inlier_count=inliers,
                                     has_redundant_anchors=len(ref) > CAMERA_MODE_MIN_POINTS[requested])
        if compatible:
            projections.append(transform_points_homography(np.vstack((region, region.mean(axis=0))), matrix))
    disagreement = max((float(np.max(np.linalg.norm(a - b, axis=1)))
                        for i, a in enumerate(projections) for b in projections[:i]), default=0.)
    return dict(candidates=candidates, max_roi_disagreement_px=disagreement,
                status='model_ambiguous' if disagreement > max_disagreement_px
                else 'compatible_with_declared_noise' if projections else 'no_compatible_model')


def camera_motion_from_anchors(
    current_points: list[tuple[int, int]],
    reference_points: list[tuple[int, int]],
    activity_points: list[tuple[int, int]] | None = None,
    *, threshold: float = 1.0, mode: str = "auto", floating=False,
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
    matrix, model, inliers = fit_camera_motion(ref, cur, mode, threshold, floating=floating)
    if absolute_movement == 0.0:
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

def camera_anchor_references(samples, mode="auto", threshold=1.0, *, floating=False, connected_only=False):
    """Bring late-starting anchors into the established reference space when they overlap."""
    references = [None] * len(samples)
    for epoch, start in enumerate(sorted({keys[0] for keys, _ in samples if keys})):
        known, observed = [], []
        for ref, (keys, points) in zip(references, samples):
            if ref is not None and keys[0] <= start <= keys[-1]:
                known.append(ref)
                observed.append(interpolate_camera_points([start], keys, points, floating=floating)[0])
        entering = [slot for slot, (keys, _) in enumerate(samples) if keys and keys[0] == start]
        positions = [samples[slot][1][0] for slot in entering]
        if known:
            transform = camera_motion_from_anchors(observed, known, threshold=threshold, mode=mode,
                                                   floating=floating)["homography"]
            projected = transform_points_homography(positions, np.linalg.inv(transform))
            positions = [tuple(value) if np.isfinite(value).all() else None if connected_only else point
                         for value, point in zip(projected, positions)]
        elif epoch and connected_only:
            continue
        for slot, point in zip(entering, positions):
            references[slot] = point
    return references


def projection_domain_mask(matrices, polygon):
    """Check the denominator on a convex region, including its interior."""
    matrices = np.asarray(matrices, dtype=float).reshape(-1, 3, 3)
    points = np.asarray(polygon, dtype=float).reshape(-1, 2)
    with np.errstate(invalid='ignore', over='ignore'):
        projected = matrices @ np.column_stack((points, np.ones(len(points)))).T
        denominator = projected[:, 2]
        sign = np.sign(denominator[:, :1])
        scale = np.max(np.abs(denominator), axis=1, keepdims=True)
        return (np.isfinite(projected).all(axis=(1, 2)) & (scale[:, 0] > 0)
                & (denominator * sign > 1e-6 * scale).all(axis=1))


def expanded_motion_bounds(inverses, width, height, *, include_reference=True, whole_polygons=False, pad=4,
                           max_pixels=None):
    """Return padded integer bounds around the inverse-warped video corners."""
    corners = np.array([[0, 0, 1], [width, 0, 1], [width, height, 1], [0, height, 1]], dtype=float)
    inverses = np.asarray(inverses, dtype=float).reshape(-1, 3, 3)
    if max_pixels is not None and not projection_domain_mask(inverses, corners[:, :2]).all():
        raise ValueError('Camera warp crosses a projective horizon or has an invalid frame')
    projected = (inverses @ corners.T).transpose(0, 2, 1)
    denominator = projected[:, :, 2]
    valid = np.isfinite(projected).all(axis=2) & (np.abs(denominator) > 1e-9)
    if whole_polygons:
        valid &= valid.all(axis=1, keepdims=True)
    points = projected[:, :, :2][valid] / denominator[valid, None]
    if include_reference or not len(points):
        points = np.concatenate((points, corners[:, :2]))
    min_x, min_y = points.min(axis=0)
    max_x, max_y = points.max(axis=0)
    left, top = math.floor(min_x) - pad, math.floor(min_y) - pad
    right, bottom = math.ceil(max_x) + pad, math.ceil(max_y) + pad
    if max_pixels is not None and ((right - left) * (bottom - top) > max_pixels
                                   or max(right - left, bottom - top) > max(32768, width, height)):
        raise ValueError('Expanded Camera canvas exceeds the pixel budget')
    return left, top, right, bottom


class TrailCameraMotion:
    """Camera transforms shared by trail compilation, picking and rendering."""

    def __init__(self, key, samples, legacy_motion, threshold, mode="auto", bounds=None, *, floating=False):
        self.key = key
        self.samples = tuple((tuple(frames), tuple(points)) for frames, points in samples if frames)
        self.legacy_motion = legacy_motion
        self.threshold = threshold
        self.mode = mode
        self.floating = floating
        references = camera_anchor_references(self.samples, mode, threshold, floating=floating, connected_only=floating)
        self.reference = np.asarray([point if point is not None else (np.nan, np.nan) for point in references])
        self.bounds = bounds or ((
            min(keys[0] for keys, _ in self.samples), max(keys[-1] for keys, _ in self.samples)
        ) if self.samples else None)

    def matrices(self, frames):
        if self.samples:
            if self.bounds is not None:
                frames = np.clip(frames, *self.bounds)
            points = np.stack([interpolate_available_camera_points(frames, keys, values, floating=self.floating)
                               for keys, values in self.samples], axis=1)
            reference = self.reference
            valid = np.isfinite(points).all(axis=2) & np.isfinite(reference).all(axis=1)
            if len(self.samples) == 1 or self.mode == "translation":
                offsets = np.nansum(points - reference, axis=1) / np.maximum(valid.sum(axis=1)[:, None], 1)
                matrices = translation_matrices(offsets if self.floating else np.rint(offsets))
            else:
                matrices = np.asarray([camera_motion_from_anchors(list(current[mask]), list(reference[mask]),
                                       threshold=self.threshold, mode=self.mode, floating=self.floating)['homography']
                                       for current, mask in zip(points, valid)], dtype=float).reshape(-1, 3, 3)
            if self.floating:
                matrices[~valid.any(axis=1)] = np.nan
            return matrices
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
        return np.asarray(result, dtype=float).reshape(-1, 3, 3)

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
        return self.project(frames, points, inverse=True)

    def from_reference(self, frames, points):
        return self.project(frames, points, inverse=False)

    def project(self, frames, points, *, inverse):
        if not len(points):
            return points
        points = np.asarray(points, dtype=float)
        unique, indexes = np.unique(np.asarray(frames, dtype=np.int64), return_inverse=True)
        matrices = self.matrices(unique)
        if inverse:
            matrices = inverse_camera_matrices(matrices, strict=self.floating)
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


def saved_camera_motion(payload, *, engine_version=None):
    """Decode compact Reviewer anchor slots into the shared Camera interpolator.

    Inputs are source pixels and one-based decoded frame numbers. Matrices map
    the established reference pixels to source pixels at the requested frames.
    """
    if engine_version not in (None, CAMERA_ENGINE_V1, CAMERA_ENGINE_V2):
        raise ValueError(f'Unsupported Camera engine {engine_version!r}')
    stored = payload.get('geometry_engine_version', CAMERA_ENGINE_V1)
    if stored not in (CAMERA_ENGINE_V1, CAMERA_ENGINE_V2):
        raise ValueError(f'Unsupported saved Camera engine {stored!r}')
    version = engine_version or stored
    wrapped = 'keyframes' in payload or 'enabled' in payload
    if wrapped and not payload.get('enabled', True):
        return TrailCameraMotion(version, [], {}, 1., floating=version == CAMERA_ENGINE_V2)
    keyframes = payload.get('keyframes', {}) if wrapped else payload
    mode = payload.get('model', 'auto') if wrapped else 'auto'
    threshold = float(payload.get('threshold', 1.)) if wrapped else 1.
    if mode not in (*CAMERA_MODE_MIN_POINTS, 'auto') or not math.isfinite(threshold) or threshold < 0:
        raise ValueError('Invalid saved Camera model or threshold')
    observations = sorted((int(frame), slots) for frame, slots in keyframes.items())
    count = int(payload.get('anchor_count', max((len(slots) for _, slots in observations), default=1)))
    if not 1 <= count <= 8 or any(frame < 1 for frame, _ in observations):
        raise ValueError('Invalid saved Camera frame or anchor count')
    samples = [([], []) for _ in range(count)]
    for frame, slots in observations:
        for (frames, points), point in zip(samples, slots):
            if point is None:
                continue
            xy = np.asarray(point, dtype=float).reshape(2)
            if not np.isfinite(xy).all():
                raise ValueError(f'Invalid Camera anchor at frame {frame}')
            frames.append(frame)
            points.append(tuple(xy if version == CAMERA_ENGINE_V2 else np.rint(xy)))
    if not any(frames for frames, _ in samples) and payload:
        raise ValueError('Camera compensation is enabled without anchor evidence')
    return TrailCameraMotion(version, samples, {}, threshold, mode, floating=version == CAMERA_ENGINE_V2)
