"""Display the same marker symbols and styles in both marker tables."""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

from app.i18n import tr
from core.markers import DEFAULT_TYPES, GEOMETRY_KINDS, analysis_boundary, clean_marker_style
from rendering.marker_symbols import SYMBOLS, marker_path
from ui.tables import ClipNoEllipsisDelegate


_SYMBOL_OUTLINE_COLOR = Qt.ItemDataRole.UserRole + 1


class MarkerStylePreviewDelegate(ClipNoEllipsisDelegate):
    """Paint configured symbol colors, including a coordinate symbol outline."""

    def paint(self, painter, option, index):
        foreground = index.data(Qt.ItemDataRole.ForegroundRole)
        if foreground is None or index.data(Qt.ItemDataRole.CheckStateRole) is not None:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        color = foreground.color()
        outline = index.data(_SYMBOL_OUTLINE_COLOR)

        style = opt.widget.style()
        rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, opt.widget)
        bounds = QStyle.alignedRect(opt.direction, opt.displayAlignment,
                                   opt.fontMetrics.size(Qt.TextFlag.TextSingleLine, opt.text), rect)
        path = QPainterPath()
        center = QPointF(rect.center())
        size = min(12, opt.fontMetrics.height()*.75)
        if opt.text in SYMBOLS.values():
            path = marker_path(opt.text,size).translated(center)
        elif '━' in opt.text:
            left, right = opt.text.split('━',1)
            path.addRect(center.x()-size,center.y()-1,size*2,2)
            for shape,dx in ((left,-size),(right,size)):
                if shape:
                    path = path.united(marker_path(shape,size*.8).translated(center+QPointF(dx,0)))
        else:
            path.addText(QPointF(bounds.left(), bounds.top() + opt.fontMetrics.ascent()), opt.font, opt.text)
        opt.text = ''
        painter.save()
        painter.setRenderHint(painter.RenderHint.Antialiasing)
        painter.setClipRect(option.rect.adjusted(1, 0, -1, 0))
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        painter.setPen(QPen(outline, 0.8) if outline is not None else Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawPath(path)
        painter.restore()


def marker_label(key):
    boundary = analysis_boundary(key)
    if boundary is not None and boundary[1] > 1:
        name, number = boundary
        return tr('Start {v0}' if name == 'start' else 'End {v0}', context='Marker', v0=number)
    return tr(DEFAULT_TYPES.get(key, (key,))[0], context='Marker')


ORIGIN_SYMBOL = '十'


def show_marker_symbol(item, key, kind, style):
    symbol, color, outline = '', None, None
    if kind == 'frame':
        boundary = analysis_boundary(key)
        if boundary:
            side, number = boundary
            suffix = str(number) if number > 1 else ''
            symbol = f'【{suffix}' if side == 'start' else f'{suffix}】'
        elif key == 'capture_frame':
            symbol, color = '↑', QColor(255, 90, 0)
    elif kind == 'coordinate' and key == 'origin':
        font = item.font()
        font.setBold(True)
        item.setFont(font)
        symbol = ORIGIN_SYMBOL
    elif kind == 'coordinate':
        border = (style or {}).get('border')
        if border:
            outline = QColor(border)
        style = clean_marker_style(kind, style or {})
        symbol = SYMBOLS.get(style['symbol'], style['symbol'])
        color = QColor(style['fill'])
    elif kind == 'direction':
        style = clean_marker_style(kind, style or {})
        symbol = {'arrow': '◀', 'circle': '●', 'square': '■', 'none': ''}[style['start']] + '━' + {
            'arrow': '▶', 'circle': '●', 'square': '■', 'none': ''}[style['end']]
        color, outline = QColor(style['fill']), QColor(style['border'])
    elif kind in GEOMETRY_KINDS:
        symbol = tr(GEOMETRY_KINDS[kind])
    elif kind == 'number':
        symbol = (style or {}).get('unit','') or tr('Unit')
    elif kind == 'choice':
        symbol = ' | '.join((style or {}).get('choices',[])) or tr('Choices')
    elif kind == 'timestamp':
        symbol = 'HH:MM:SS'
    elif kind == 'box_id':
        style = clean_marker_style(kind, style or {})
        rgb = style.get('color')
        width = style.get('width')
        if rgb:
            color = QColor(rgb)
        inherit = str(tr('Inherit'))
        if rgb is not None or width is not None:
            symbol = f"{rgb or inherit}, {f'{width:g}' if width is not None else inherit}"
        else:
            symbol = inherit
    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
    item.setText(symbol)
    item.setData(_SYMBOL_OUTLINE_COLOR, outline)
    item.setData(Qt.ItemDataRole.ForegroundRole, QBrush(color) if color is not None else None)
    item.setToolTip(tr('Direction') if kind == 'direction' else item.text())
