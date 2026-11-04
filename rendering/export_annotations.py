"""Output-space grid, crop and HUD shared by export renderers."""
import numpy as np
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from rendering.qt_export_renderer import image_for_frame, qt_transform
from rendering.hud_renderer import draw_hud
from rendering.class_counts import details_class_counts


def crop_bounds(rect, width, height):
    if rect is None:
        return (0, 0, int(width), int(height))
    x, y, w, h = map(lambda v: int(round(float(v))), rect)
    if x < 0 or y < 0 or w < 1 or h < 1 or x+w > width or y+h > height:
        raise ValueError('The export picture range must be inside the output canvas and have a positive size.')
    return x, y, w, h


def finish_export_frame(frame, frame_id, video_info, details, options, bounds, source_to_output):
    grid = options.get('metric_grid') or {}
    if grid.get('lines'):
        image = image_for_frame(frame)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if grid.get('space') == 'camera_canvas':
                matrix = (np.eye(3) if source_to_output is not None else
                          np.linalg.inv(grid.get('matrices', {}).get(frame_id, np.eye(3))))
            else:
                matrix = source_to_output if source_to_output is not None else np.eye(3)
            painter.setWorldTransform(qt_transform(matrix))
            style = grid['style']
            color = QColor(*style['color'])
            color.setAlpha(int(style['alpha']))
            kind = {'dash': Qt.PenStyle.DashLine, 'dot': Qt.PenStyle.DotLine,
                    'dash-dot': Qt.PenStyle.DashDotLine}.get(style['style'], Qt.PenStyle.SolidLine)
            for line in grid['lines']:
                polyline = QPolygonF([QPointF(float(x), float(y)) for x, y in line])
                stroke = float(style['outline_width'])
                if stroke:
                    pen = QPen(QColor(0, 0, 0, color.alpha()), float(style['width'])+2*stroke, kind)
                    pen.setCosmetic(True)
                    painter.setPen(pen)
                    painter.drawPolyline(polyline)
                pen = QPen(color, float(style['width']), kind)
                pen.setCosmetic(True)
                painter.setPen(pen)
                painter.drawPolyline(polyline)
        finally:
            painter.end()
    x, y, width, height = bounds
    frame = np.ascontiguousarray(frame[y:y+height, x:x+width])
    if options.get('show_hud', True):
        image = image_for_frame(frame)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            draw_hud(painter, width, height, frame_id, int(video_info.get('total_frames') or 1),
                     video_info, details_class_counts(details),
                     details.get('camera_motion') if options.get('show_camera_hud', False) else None,
                     settings=options.get('hud'))
        finally:
            painter.end()
    return frame
