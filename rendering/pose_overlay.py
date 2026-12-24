"""Keypoint graphics shared by the interactive canvas and video export."""
from functools import lru_cache
import json
import math
from urllib.parse import quote
from zlib import crc32

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPen

from core.pose import encode, node_roles, point
from rendering.hud_renderer import draw_text
from rendering.marker_symbols import draw_coordinate_marker, draw_direction_marker


def default_style(name):
    color = QColor.fromHsv(crc32(name.encode('utf8')) % 360, 190, 255)
    return dict(symbol='●', fill=color.name(), size=8, border='#15191F', outline=1)


def labels(pose, profiles, field='labels'):
    names = list(pose['nodes'])
    profile = profiles.get(encode(names)) if profiles else None
    return dict(zip(names, profile[field] if profile else names))


def default_links(pose, profiles):
    roles = node_roles(pose, profiles)
    axis = [roles['thorax'], roles['head']] if {'thorax','head'} <= roles.keys() else []
    edges = pose['edges'] or [[roles[a], roles[b]] for a,b in [('head','thorax'), ('thorax','abdomen')]
                              if a in roles and b in roles]
    return edges, axis


@lru_cache(maxsize=128)
def _layout_key(names, roles):
    # Identical numeric keys can represent different body parts.
    layout = names if names == roles else (names, roles)
    return 'pose_display/links/' + quote(json.dumps(layout, ensure_ascii=False), safe='')


def layout_key(pose, profiles):
    return _layout_key(tuple(pose['nodes']), tuple(labels(pose, profiles, 'roles').values()))


def read_links(key, value):
    from urllib.parse import unquote
    try:
        layout = json.loads(unquote(key.rsplit('/', 1)[1]))
        names = layout[0] if isinstance(layout[0], list) else layout
        decoded = json.loads(value)
        edges, arrow = decoded['edges'], decoded['arrow']
        if isinstance(edges, list) and isinstance(arrow, list) and all(
                isinstance(pair, list) and len(pair) == 2 and pair[0] != pair[1] and
                all(name in names for name in pair) for pair in edges + ([arrow] if arrow else [])):
            return edges, arrow
    except (ValueError, KeyError, IndexError, TypeError):
        pass
    return None


def _place_label(metrics, caption, center, radius, bounds, occupied):
    ink = metrics.tightBoundingRect(caption)
    gap = radius + 5
    directions = ((1, -1), (-1, -1), (1, 1), (-1, 1), (0, -1), (0, 1), (1, 0), (-1, 0))
    choices = []
    for dx, dy in directions:
        rect = ink.adjusted(-2, -2, 2, 2)
        rect.moveCenter(center + QPointF(dx * (gap + rect.width()/2), dy * (gap + rect.height()/2)))
        overlaps = sum(rect.intersects(area) for area in occupied)
        if bounds.contains(rect) and not overlaps:
            break
        choices.append((overlaps + 2 * int(not bounds.contains(rect)), rect))
    else:
        rect = min(choices, key=lambda choice: choice[0])[1]
    occupied.append(rect)
    return rect.center() - ink.center()


def draw_pose(painter, pose, flag, project, options):
    """Project source coordinates once. Point sizes and outlines use output pixels."""
    points = {}
    for name in pose['nodes']:
        xy = point(pose, name)
        if xy and (pos := project(*xy)) is not None:
            points[name] = pos
    profiles = options['profiles']
    defaults = default_links(pose, profiles)
    edges, axis = options['layouts'].get(layout_key(pose, profiles)) or defaults
    if options['edges']:
        painter.setPen(QPen(QColor('#ecf1f8'), 2))
        for a, b in edges:
            if a in points and b in points:
                painter.drawLine(points[a], points[b])
    unreliable = 'short_axis' in str(flag).split(',') and set(axis) == set(defaults[1])
    occupied = []
    if options['arrow'] and axis and all(k in points for k in axis) and not unreliable:
        start, tip = (points[key] for key in axis)
        v = tip - start
        length = math.hypot(v.x(), v.y())
        if length > 1:
            unit = v / length
            style = options['arrow_style']
            if style['start'] != 'none':
                start = start - unit * style['size']
            if style['end'] != 'none':
                tip = tip + unit * style['size']
            draw_direction_marker(painter, start, tip, style)
            occupied.append(QRectF(start, tip).normalized().adjusted(-4, -4, 4, 4))
    roles = labels(pose, profiles, 'roles')
    names = labels(pose, profiles) if options['names'] else {}
    styles = {k: options['styles'].get(roles[k]) or default_style(roles[k]) for k in points}
    if options['names'] or options['scores']:
        font = QFont()
        font.setPointSizeF(11)
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetricsF(font, painter.device())
        for key, pos in points.items():
            r = styles[key]['size']/2 + 3
            occupied.append(QRectF(pos.x()-r, pos.y()-r, 2*r, 2*r))
    for name, pos in points.items():
        data = pose['nodes'][name]
        style = styles[name]
        if options['points']:
            draw_coordinate_marker(painter, pos, style)
            if data['origin'] in ('manual','interpolated'):
                line = Qt.SolidLine if data['origin'] == 'manual' else Qt.DashLine
                painter.setPen(QPen(Qt.white, 1, line))
                painter.setBrush(Qt.NoBrush)
                radius = (style['size'] + style['outline']) / 2 + 2
                painter.drawEllipse(pos, radius, radius)
        caption = names.get(name, '')
        if options['scores'] and data['score'] is not None:
            caption += f" {data['score']:.2%}"
        if caption:
            color = QColor(style['fill'])
            outline = (20, 24, 30) if color.lightness() >= 102 else (255, 255, 255)
            origin = _place_label(metrics, caption, pos, style['size']/2, QRectF(painter.window()), occupied)
            draw_text(painter, origin.x(), origin.y(), caption, size=11,
                      color=color.getRgb(), outline=outline, outline_width=2, weight=600)
