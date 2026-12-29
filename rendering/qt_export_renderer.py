"""Qt raster compositor for retained annotation packets, without an OpenGL context."""
from __future__ import annotations

import cv2
import math
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPainter, QPen, QTransform, QPolygonF
from rendering.gl_overlay_renderer import build_geometry_instances
from rendering.overlay_data_store import FLAG_MATCHED, FLAG_MERGE_FINAL, FLAG_SELECTED, FLAG_INTERPOLATED, corner_segments
from rendering.hud_renderer import draw_text_instance
from rendering.trail_styles import segment_offsets, wave_points
from rendering.trail_ribbon import ribbons_from_packet
from rendering.qt_trail_raster import rasterize_ribbons_roi, composite_bgr_inplace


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
            packet = request.packet
            ribbons = ribbons_from_packet(packet)
            if ribbons:
                layer = rasterize_ribbons_roi(ribbons, (frame.shape[1], frame.shape[0]),
                                              transform=matrix, width_scale=1.)
                composite_bgr_inplace(frame, layer)
            image = image_for_frame(frame)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            transform = qt_transform(matrix) if matrix is not None else QTransform()
            try:
                styles = (Qt.PenStyle.SolidLine, Qt.PenStyle.DashLine, Qt.PenStyle.DotLine, Qt.PenStyle.DashDotLine)
                offsets = packet.trail_offsets if len(packet.trail_offsets) == len(packet.trail_segments) else segment_offsets(packet.trail_segments)
                for index, segment in enumerate(packet.trail_segments):
                    # Trajectories live in ribbon_batches; these legacy strokes
                    # are axes/boxes. Zero never means a one-pixel cosmetic pen.
                    if float(packet.trail_widths[index]) <= 0:
                        continue
                    screen = len(packet.trail_screen_space) and packet.trail_screen_space[index]
                    painter.setWorldTransform(QTransform() if screen else transform)
                    style = int(packet.trail_styles[index])
                    pen = QPen(QColor(*map(int, packet.trail_colors[index])), float(packet.trail_widths[index]),
                               Qt.PenStyle.SolidLine if style == 4 else styles[style])
                    pen.setCosmetic(True)
                    left,right = QPointF(*map(float, segment[:2])),QPointF(*map(float, segment[2:]))
                    source_length = math.hypot(right.x()-left.x(),right.y()-left.y())
                    mapped_left,mapped_right = (left,right) if screen else (transform.map(left),transform.map(right))
                    scale = math.hypot(mapped_right.x()-mapped_left.x(),mapped_right.y()-mapped_left.y())/source_length if source_length else 1.
                    pen.setDashOffset(float(offsets[index])*scale/max(pen.widthF(),.001))
                    painter.setPen(pen)
                    if style == 4:
                        painter.setWorldTransform(QTransform())
                        points = wave_points((mapped_left.x(),mapped_left.y()),(mapped_right.x(),mapped_right.y()),
                                             pen.widthF(),float(offsets[index])*scale)
                        painter.drawPolyline(QPolygonF([QPointF(float(x),float(y)) for x,y in points]))
                    else:painter.drawLine(left,right)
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
                        if flags & int(FLAG_INTERPOLATED) and item[16]>0:
                            pen.setColor(QColor(70,130,255,color.alpha()))
                            painter.setPen(pen)
                            for a,b in corner_segments((rect.topLeft(),rect.topRight(),rect.bottomRight(),rect.bottomLeft())):
                                painter.drawLine(a,b)
                    elif marker == 2:
                        painter.drawEllipse(rect)
                        if flags & int(FLAG_INTERPOLATED) and item[16]>0:
                            pen.setColor(QColor(70,130,255,color.alpha()))
                            pen.setCapStyle(Qt.FlatCap)
                            painter.setPen(pen)
                            for angle in (0,180):
                                painter.drawArc(rect,angle*16,90*16)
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
                    draw_text_instance(painter, text, point)
            finally:
                painter.end()
            result.append((request.frame_id, frame))
        return result
