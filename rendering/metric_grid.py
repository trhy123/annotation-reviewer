from collections import OrderedDict
import math

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainterPath, QPen, QTransform

from core.camera_geometry import projection_domain_mask, transform_points_homography
from core.scale_calibration import axis_ticks, calibration_local_scale, calibration_mean_scale, grid_polylines, planar_calibration_matrix


def _visible_reference_rect(canvas_rect, inverse):
    corners = [(canvas_rect.left(), canvas_rect.top()), (canvas_rect.right(), canvas_rect.top()),
               (canvas_rect.right(), canvas_rect.bottom()), (canvas_rect.left(), canvas_rect.bottom())]
    points = transform_points_homography(corners, inverse)
    if not np.isfinite(points).all():
        return QRectF()
    left, top = points.min(axis=0)
    right, bottom = points.max(axis=0)
    return QRectF(left, top, right - left, bottom - top)


class MetricGridPathCache:
    """Keep geometry in calibration coordinates and move it with the camera."""
    def __init__(self):
        self.paths = OrderedDict()

    def path(self, grid, canvas_rect, transform):
        try:
            inverse = np.linalg.inv(transform)
        except np.linalg.LinAlgError:
            return QPainterPath()
        reference = _visible_reference_rect(canvas_rect, inverse)
        if reference.isEmpty():
            return QPainterPath()
        # Reuse the same grid while the viewport covers nearby reference pixels.
        # Extra rows and columns are clipped during drawing.
        tile = 128
        left = math.floor(reference.left() / tile) * tile
        top = math.floor(reference.top() / tile) * tile
        right = math.ceil(reference.right() / tile) * tile
        bottom = math.ceil(reference.bottom() / tile) * tile
        key = (grid['signature'], left, top, right, bottom)
        path = self.paths.get(key)
        if path is None:
            corners = np.array([(left, top), (right, top), (right, bottom), (left, bottom)])
            path = metric_grid_path(grid_polylines(
                grid['calibration'], right - left, bottom - top, origin_px=grid['origin'],
                grid_cm=grid['spacing'], samples=grid['samples'], pixel_corners=corners,
            ))
            self.paths[key] = path
            if len(self.paths) > 8:
                self.paths.popitem(last=False)
        else:
            self.paths.move_to_end(key)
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
    reference_rect = _visible_reference_rect(rect, inverse)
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
        return _planar_axis_geometry(plane, origin, transform, inverse, rect, step, tick_half)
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


def _planar_axis_geometry(matrix, origin, transform, inverse, rect, step, tick_half):
    origin_cm = transform_points_homography([origin], matrix)[0]
    if not np.isfinite(origin_cm).all():
        return [], []
    image_to_cm = (matrix - np.outer([*origin_cm, 0.], matrix[2])) @ inverse
    corners = [[rect.left(), rect.top()], [rect.right(), rect.top()],
               [rect.right(), rect.bottom()], [rect.left(), rect.bottom()]]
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
        metric_points = np.zeros((len(values), 2))
        metric_points[:, component] = values
        dx, dy = line[:2] * (tick_half / norm)
        for (x, y), value in zip(transform_points_homography(metric_points, cm_to_image), values):
            if math.isfinite(x) and math.isfinite(y):
                ticks.append(((x - dx, y - dy, x + dx, y + dy), (x, y), value, component == 0))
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
