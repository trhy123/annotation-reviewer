"""Paths for recognized marker symbols and text labels."""

from functools import lru_cache
import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainterPath, QPen, QPolygonF


SYMBOLS = {
    '^': '▲', 'v': '▼', '<': '◀', '>': '▶', 'o': '●', 's': '■', 'D': '◆',
}


@lru_cache(maxsize=128)
def marker_path(symbol, size):
    symbol = SYMBOLS.get(symbol, symbol)
    half = size / 2
    path = QPainterPath()
    if symbol in ('●', '○'):
        path.addEllipse(QPointF(), half, half)
    elif symbol in ('■', '□'):
        path.addRect(QRectF(-half, -half, size, size))
    else:
        vertices = {
            '▲': ((0, -1), (1, 1), (-1, 1)),
            '▼': ((0, 1), (1, -1), (-1, -1)),
            '◀': ((-1, 0), (1, -1), (1, 1)),
            '▶': ((1, 0), (-1, -1), (-1, 1)),
            '◆': ((0, -1), (1, 0), (0, 1), (-1, 0)),
            '◇': ((0, -1), (1, 0), (0, 1), (-1, 0)),
        }.get(symbol)
        if vertices:
            path.addPolygon(QPolygonF([QPointF(x * half, y * half) for x, y in vertices]))
            path.closeSubpath()
        else:
            font = QFont()
            font.setPixelSize(round(size))
            path.addText(QPointF(), font, symbol)
            path.translate(-path.boundingRect().center())
    return path


def draw_coordinate_marker(painter, position, style):
    path = marker_path(style['symbol'], style['size']).translated(position)
    if style['outline']:
        pen = QPen(QColor(style['border']), style['outline'])
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(Qt.BrushStyle.NoBrush if style['symbol'] in ('○', '□', '◇') else QColor(style['fill']))
    painter.drawPath(path)


def draw_direction_marker(painter, start, end, style):
    d = end-start
    unit = d / max(1., math.hypot(d.x(), d.y()))
    normal = QPointF(-unit.y(), unit.x())
    size, outline = style['size'], style['outline']
    painter.save()
    strokes = [(style['border'], outline)] if outline else []
    for color, extra in strokes + [(style['fill'], 0.)]:
        painter.setPen(QPen(QColor(color), max(1., size/7.) + 2*extra))
        painter.setBrush(QColor(color))
        painter.drawLine(start, end)
        painter.setPen(QPen(QColor(color), 2*extra) if extra else Qt.PenStyle.NoPen)
        for shape, tip, sign in ((style['start'], start, -1), (style['end'], end, 1)):
            radius = size * .36
            if shape == 'arrow':
                base = tip - unit * (sign*size)
                painter.drawPolygon(QPolygonF([tip, base + normal * radius, base - normal * radius]))
            elif shape == 'circle':
                painter.drawEllipse(tip, radius, radius)
            elif shape == 'square':
                painter.drawRect(QRectF(tip.x()-radius, tip.y()-radius, 2*radius, 2*radius))
    painter.restore()
