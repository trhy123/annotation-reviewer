"""Display-only transforms. Stored observations always use source pixels."""
from dataclasses import dataclass

import cv2
import numpy as np

from core.camera_geometry import transform_points_homography
from core.scale_calibration import (FIXED_LOCAL_FIELD, calibration_mean_scale,
                                    pixels_to_metric, planar_calibration_matrix)


def can_rectify(cal):
    if isinstance(cal, dict):
        if cal.get('type') in {'ruler_1d', 'scale_evidence'}:
            return False
        if cal.get('type') == 'local_field':
            return (cal.get('geometry_engine_version') == FIXED_LOCAL_FIELD
                    and cal.get('field_domain_review') == 'sampled_no_fold')
    return cal is not None and planar_calibration_matrix(cal) is not None


def plane_matrix(cal):
    """Map pixels to isotropic display pixels without mirroring the image."""
    matrix = planar_calibration_matrix(cal)
    scale = calibration_mean_scale(cal)
    sign = np.sign(np.linalg.det(matrix) * matrix[2, 2])
    return np.diag([scale, scale * sign, 1.]) @ matrix


@dataclass
class LocalView:
    cal: dict
    to_native: np.ndarray
    to_view: np.ndarray
    scale: float
    lookup: np.ndarray
    _source_rect: tuple | None = None
    _source_lookup: np.ndarray | None = None

    def forward(self, x, y):
        xy = transform_points_homography([[x, y]], self.to_native)
        metric = pixels_to_metric(self.cal, xy, origin_px=self.cal['field_anchor_px'])
        if not np.isfinite(metric).all():
            return -1.e6, -1.e6
        return tuple(transform_points_homography(metric, self.to_view)[0])

    def inverse(self, x, y):
        h, w = self.lookup.shape[:2]
        if not (0 <= x < w and 0 <= y < h):
            raise ValueError('Outside rectified view')
        i, j = int(x), int(y)
        block = self.lookup[j:j+2, i:i+2]
        if not np.isfinite(block).all():
            raise ValueError('Outside Local field')
        return tuple(cv2.remap(block, np.array([[[x-i, y-j]]], np.float32), None,
                               cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)[0, 0])

    def bounds(self, start, end):
        # The corners of a viewport can be in the black margin even when
        # most of the field is visible. Use the covered inverse samples.
        h, w = self.lookup.shape[:2]
        x, y = np.maximum(np.floor(start).astype(int), 0)
        right, bottom = np.clip(np.ceil(end).astype(int), 0, (w, h))
        block = self.lookup[y:bottom, x:right]
        if not np.isfinite(block).any():
            raise ValueError('Outside Local field')
        return np.nanmin(block, axis=(0, 1)), np.nanmax(block, axis=(0, 1))

    def warp(self, image, source_rect=None):
        lookup = self.lookup
        if source_rect is not None:
            # Raster playback reuses the same pre-warp surface until resize.
            if self._source_rect != source_rect:
                x, y, w, h = source_rect
                self._source_lookup = cv2.transform(lookup, np.float32([
                    [w/lookup.shape[1], 0., x], [0., h/lookup.shape[0], y]]))
                self._source_rect = source_rect
            lookup = self._source_lookup
        return cv2.remap(image, lookup, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)


def local_view(cal, native_to_canvas, size, angle):
    """Invert the saved nonlinear field once on a sampled, non-folding mesh."""
    from scipy.interpolate import LinearNDInterpolator

    w, h = size
    x0, y0, x1, y1 = cal['field_domain_px']
    nx, ny = (min(161, max(41, int(np.ceil(length/12))+1)) for length in (x1-x0, y1-y0))
    native = np.stack(np.meshgrid(np.linspace(x0, x1, nx), np.linspace(y0, y1, ny)), -1).reshape(-1, 2)
    metric = pixels_to_metric(cal, native, origin_px=cal['field_anchor_px'])
    good = np.isfinite(metric).all(axis=1)
    native, metric = native[good], metric[good]
    if len(metric) < 3:
        raise ValueError('No invertible Local field samples')
    c, s = np.cos(np.radians(angle)), np.sin(np.radians(angle))
    rotation = np.array([[c, -s], [s, c]])
    rotated = metric @ rotation.T
    span = np.ptp(rotated, axis=0)
    scale = min((w-1)/span[0], (h-1)/span[1])
    center = np.array([w-1, h-1])/2 - scale*(rotated.min(axis=0)+span/2)
    to_view = np.eye(3)
    to_view[:2, :2], to_view[:2, 2] = scale*rotation, center
    target = rotated*scale + center
    inverse = LinearNDInterpolator(target, native)
    # A convex hull can bridge a curved boundary. Exclude triangles spanning
    # more than two mesh intervals instead of extrapolating across the gap.
    cells = inverse.tri.simplices
    step = np.array([(x1-x0)/(nx-1), (y1-y0)/(ny-1)])
    long_edge = (np.ptp(native[cells], axis=1) > 2.01*step).any(axis=1)
    lookup = np.empty((h, w, 2), np.float32)
    for y in range(0, h, 128):
        grid = np.stack(np.meshgrid(np.arange(w), np.arange(y, min(h, y+128))), -1)
        points = inverse(grid)
        if long_edge.any():
            points[long_edge[inverse.tri.find_simplex(grid)]] = np.nan
        lookup[y:y+len(grid)] = transform_points_homography(
            points.reshape(-1, 2), native_to_canvas).reshape(grid.shape)
    return LocalView(cal, np.linalg.inv(native_to_canvas), to_view, scale, lookup)
