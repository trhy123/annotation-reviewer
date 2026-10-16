"""Qt raster compositor for retained annotation packets, without an OpenGL context."""
from __future__ import annotations

import cv2
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QTransform, QPolygonF
from rendering.gl_overlay_renderer import build_geometry_instances
from rendering.overlay_data_store import FLAG_MATCHED, FLAG_MERGE_FINAL, FLAG_SELECTED
from rendering.hud_renderer import draw_text


def qt_transform(matrix):
    m = np.asarray(matrix)
    return QTransform(m[0, 0], m[1, 0], m[2, 0], m[0, 1], m[1, 1], m[2, 1],
                      m[0, 2], m[1, 2], m[2, 2])


def image_for_frame(frame):
    return QImage(frame.data, frame.shape[1], frame.shape[0], frame.strides[0], QImage.Format.Format_BGR888)


class OffscreenQtCompositor:
    def __init__(self, output_size):
        self.output_size = output_size
        self._app = QGuiApplication.instance() or QGuiApplication([])

    def close(self):
        pass

    def render_batch(self, requests):
        result = []
        for request in requests:
            matrix = request.source_to_output
            frame = (cv2.warpPerspective(request.frame_bgr, matrix, self.output_size)
                     if matrix is not None else request.frame_bgr.copy())
            image = image_for_frame(frame)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            transform = qt_transform(matrix) if matrix is not None else QTransform()
            packet = request.packet
            try:
                styles = (Qt.PenStyle.SolidLine, Qt.PenStyle.DashLine, Qt.PenStyle.DotLine, Qt.PenStyle.DashDotLine)
                for index, segment in enumerate(packet.trail_segments):
                    screen = len(packet.trail_screen_space) and packet.trail_screen_space[index]
                    painter.setWorldTransform(QTransform() if screen else transform)
                    pen = QPen(QColor(*map(int, packet.trail_colors[index])), float(packet.trail_widths[index]),
                               styles[int(packet.trail_styles[index])])
                    pen.setCosmetic(True)
                    painter.setPen(pen)
                    painter.drawLine(QPointF(*map(float, segment[:2])), QPointF(*map(float, segment[2:])))
                painter.setWorldTransform(transform)
                for item in build_geometry_instances(packet):
                    marker = int(item[18])
                    if not marker:
                        continue
                    rect = QRectF(float(item[0]), float(item[1]), float(item[2]-item[0]), float(item[3]-item[1]))
                    color = QColor.fromRgbF(*map(float, item[4:8]))
                    pen = QPen(color, float(item[16]))
                    pen.setCosmetic(True)
                    painter.setPen(pen if item[16] > 0 else Qt.PenStyle.NoPen)
                    fill = QColor.fromRgbF(*map(float, item[12:16]))
                    flags = int(item[17])
                    if flags & int(FLAG_SELECTED):
                        fill = QColor(color)
                        fill.setAlphaF(float(item[19]))
                    painter.setBrush(fill if fill.alpha() else Qt.BrushStyle.NoBrush)
                    if marker == 1:
                        painter.drawRect(rect)
                    elif marker == 2:
                        painter.drawEllipse(rect)
                    elif marker in (4, 5):
                        arms = ((rect.topLeft(), rect.bottomRight()), (rect.bottomLeft(), rect.topRight())) if marker == 5 else (
                            (QPointF(rect.center().x(), rect.top()), QPointF(rect.center().x(), rect.bottom())),
                            (QPointF(rect.left(), rect.center().y()), QPointF(rect.right(), rect.center().y())))
                        for stroke_color, width in ((QColor(0, 0, 0), 5), (QColor(255, 255, 255), 3), (color, 1.5)):
                            stroke = QPen(stroke_color, width)
                            stroke.setCosmetic(True)
                            painter.setPen(stroke)
                            for a, b in arms:
                                painter.drawLine(a, b)
                    else:
                        pen = QPen(QColor(0, 0, 0), 1.5)
                        pen.setCosmetic(True)
                        painter.setPen(pen)
                        painter.setBrush(color)
                        painter.drawPolygon(QPolygonF([QPointF(rect.center().x(), rect.top()), rect.bottomLeft(), rect.bottomRight()]))
                    if marker in (1, 2) and flags & int(FLAG_MATCHED | FLAG_MERGE_FINAL):
                        pen.setColor(QColor.fromRgbF(*map(float, item[8:12])))
                        painter.setPen(pen)
                        painter.drawLine(rect.topLeft(), rect.bottomRight())
                        painter.drawLine(rect.bottomLeft(), rect.topRight())
                painter.resetTransform()
                for text in packet.text:
                    point = QPointF(text.x, text.y)
                    if not text.screen_space:
                        point = transform.map(point)
                    draw_text(painter, point.x()+text.screen_offset_x, point.y()+text.screen_offset_y,
                              text.text, size=text.size, color=text.rgba, outline=text.outline_rgba,
                              outline_width=text.outline_width, weight=text.weight, italic=text.italic)
            finally:
                painter.end()
            result.append((request.frame_id, frame))
        return result
