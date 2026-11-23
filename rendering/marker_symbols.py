
"""Paths for recognized marker symbols and text labels."""

from functools import lru_cache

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
