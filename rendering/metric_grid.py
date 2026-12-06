from collections import OrderedDict
import math

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen, QTransform

from core.camera_geometry import projection_domain_mask, transform_points_homography
from core.scale_calibration import axis_ticks, calibration_local_scale, calibration_mean_scale, grid_polylines, planar_calibration_matrix


def _rect_corners(rect):
    return [(rect.left(), rect.top()), (rect.right(), rect.top()),
            (rect.right(), rect.bottom()), (rect.left(), rect.bottom())]


def _visible_reference_polygon(canvas_rect, inverse):
    corners = _rect_corners(canvas_rect)
    if canvas_rect.isEmpty() or not projection_domain_mask([inverse], corners)[0]:
        return None
    points = transform_points_homography(corners, inverse)
    return points if np.isfinite(points).all() else None


def _bounding_rect(points):
    left, top = points.min(axis=0)
    right, bottom = points.max(axis=0)
    return QRectF(left, top, right - left, bottom - top)


def _grid_path_for_polygon(grid, polygon):
    width, height = np.ptp(polygon, axis=0)
    return metric_grid_path(grid_polylines(
        grid['calibration'], width, height, origin_px=grid['origin'], grid_cm=grid['spacing'],
        samples=grid['samples'], pixel_corners=polygon,
    ))


class MetricGridPathCache:
    """Keep geometry in calibration coordinates and move it with the camera."""
    def __init__(self):
        self.paths = OrderedDict()

    def path(self, grid, canvas_rect, transform):
        try:
            inverse = np.linalg.inv(transform)
        except np.linalg.LinAlgError:
            return QPainterPath()
        visible = _visible_reference_polygon(canvas_rect, inverse)
        if visible is None:
            return QPainterPath()
        reference = _bounding_rect(visible)
        # Reuse the same grid while the viewport covers nearby reference pixels.
        # Extra rows and columns are clipped during drawing.
        tile = 128
        left = math.floor(reference.left() / tile) * tile
        top = math.floor(reference.top() / tile) * tile
        right = math.ceil(reference.right() / tile) * tile
        bottom = math.ceil(reference.bottom() / tile) * tile
        key = (grid['signature'], left, top, right, bottom)
        corners = np.array([(left, top), (right, top), (right, bottom), (left, bottom)])
        path = None
        if projection_domain_mask([transform], corners)[0]:
            path = self.paths.get(key)
            if path is None:
                path = _grid_path_for_polygon(grid, corners)
                self.paths[key] = path
                if len(self.paths) > 8:
                    self.paths.popitem(last=False)
            else:
                self.paths.move_to_end(key)
        if path is None or path.isEmpty():
            # Cache padding can cross a horizon while the actual viewport stays on one side.
            path = _grid_path_for_polygon(grid, visible)
        if transform[2, :2] @ visible[0] + transform[2, 2] < 0:
            transform = -transform  # Qt clips paths with a negative homogeneous weight.
        return QTransform(*transform.T.ravel()).map(path)


def _clip_axis(line, rect):
    """Return the part of an infinite projective line on the output canvas."""
    a, b, c = line
    points = []
    if abs(b) > 1e-12:
        for x in (rect.left(), rect.right()):
            y = -(a * x + c) / b
            if rect.top() <= y <= rect.bottom():
                points.append((x, y))
    if abs(a) > 1e-12:
        for y in (rect.top(), rect.bottom()):
            x = -(b * y + c) / a
            if rect.left() <= x <= rect.right() and (x, y) not in points:
                points.append((x, y))
    if len(points) < 2:
        return None
    return (*points[0], *points[1])


def metric_axis_geometry(calibration, origin, transform, rect, choose_step, tick_half):
    """Project the axes and their ticks from the same plane as the metric grid."""
    ox, oy = origin
    try:
        inverse = np.linalg.inv(transform)
    except np.linalg.LinAlgError:
        return [], []
    visible = _visible_reference_polygon(rect, inverse)
    if visible is None:
        return [], []
    reference_rect = _bounding_rect(visible)
    axes, ticks = [], []
    step = math.nan
    if calibration is not None and not reference_rect.isEmpty():
        scale = calibration_local_scale(calibration, ox, oy)
        if not math.isfinite(scale) or scale <= 0:
            scale = calibration_mean_scale(calibration)
        if math.isfinite(scale) and scale > 0:
            step = choose_step(scale)
    plane = planar_calibration_matrix(calibration)
    if plane is not None:
        version = calibration.get('geometry_engine_version') if isinstance(calibration, dict) else None
        y_sign = 1 if version in {'restricted-ruler-v2', 'plane-v2'} else -1
        return _planar_axis_geometry(plane, origin, transform, inverse, rect, step, tick_half, y_sign)
    for horizontal, line in ((True, (0., 1., -oy)), (False, (1., 0., -ox))):
        projected_line = inverse.T @ line
        norm = math.hypot(*projected_line[:2])
        if norm <= 1e-12:
            continue
        segment = _clip_axis(projected_line / norm, rect)
        if segment is None:
            continue
        axes.append(segment)
        if not math.isfinite(step) or step <= 0:
            continue
        lo, hi = ((reference_rect.left(), reference_rect.right()) if horizontal
                  else (reference_rect.top(), reference_rect.bottom()))
        axis_origin, fixed = (ox, oy) if horizontal else (oy, ox)
        values = axis_ticks(calibration, axis_origin, fixed, hi, step, horizontal=horizontal, minimum=lo)
        if not values:
            continue
        points = [(pos, oy) if horizontal else (ox, pos) for pos, _ in values]
        projected = transform_points_homography(points, transform)
        dx, dy = projected_line[:2] * (tick_half / norm)
        for (x, y), (_, value) in zip(projected, values):
            if rect.left() <= x <= rect.right() and rect.top() <= y <= rect.bottom():
                ticks.append(((x - dx, y - dy, x + dx, y + dy), (x, y), value, horizontal))
    return axes, ticks


def _planar_axis_geometry(matrix, origin, transform, inverse, rect, step, tick_half, y_sign):
    origin_cm = transform_points_homography([origin], matrix)[0]
    if not np.isfinite(origin_cm).all():
        return [], []
    image_to_cm = (matrix - np.outer([*origin_cm, 0.], matrix[2])) @ inverse
    corners = _rect_corners(rect)
    origin_image = transform_points_homography([origin], transform)[0]
    if not projection_domain_mask([image_to_cm], [*corners, origin_image])[0]:
        return [], []
    cm_to_image = np.linalg.inv(image_to_cm)
    axes, ticks = [], []
    for component in (0, 1):
        line = image_to_cm[1 - component]
        norm = np.linalg.norm(line[:2])
        if norm <= 1e-12:
            continue
        segment = _clip_axis(line / norm, rect)
        if segment is None:
            continue
        axes.append(segment)
        if not math.isfinite(step) or step <= 0:
            continue
        ends = transform_points_homography(np.array(segment).reshape(2, 2), image_to_cm)[:, component]
        lower, upper = np.sort(ends)
        effective_step = step * max(1, math.ceil((upper - lower) / step / 150))
        values = effective_step * np.arange(math.ceil(lower / effective_step), math.floor(upper / effective_step) + 1)
        values = values[values != 0]
        metric_points = np.zeros((len(values), 2))
        metric_points[:, component] = values
        dx, dy = line[:2] * (tick_half / norm)
        for (x, y), value in zip(transform_points_homography(metric_points, cm_to_image), values):
            if math.isfinite(x) and math.isfinite(y):
                label = value if component == 0 else y_sign * value
                ticks.append(((x - dx, y - dy, x + dx, y + dy), (x, y), label, component == 0))
    return axes, ticks


def metric_grid_path(lines):
    path = QPainterPath()
    for line in lines:
        if len(line) >= 2:
            path.moveTo(*line[0])
            for point in line[1:]:
                path.lineTo(*point)
    return path


def draw_metric_grid(painter, path, style, canvas_rect):
    color = QColor(*style['color'])
    color.setAlpha(int(style['alpha']))
    width = float(style['width'])
    outline = float(style['outline_width'])
    line_style = {'dash': Qt.PenStyle.DashLine, 'dot': Qt.PenStyle.DotLine,
                  'dash-dot': Qt.PenStyle.DashDotLine}.get(style['style'], Qt.PenStyle.SolidLine)
    painter.save()
    try:
        painter.setClipRect(canvas_rect, Qt.ClipOperation.IntersectClip)
        if outline > 0:
            painter.strokePath(path, QPen(QColor(0, 0, 0, color.alpha()), width + 2 * outline, line_style))
        painter.strokePath(path, QPen(color, width, line_style))
    finally:
        painter.restore()
