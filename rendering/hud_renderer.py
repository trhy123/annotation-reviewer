"""Shared screen-space HUD used by preview and video export."""
from __future__ import annotations
from core.type_catalog import event_label
from core.reviewer_core import safe_float
from core.scale_calibration import normalize_calibration, pixels_to_metric
from media.video_timeline import format_video_time
from rendering.class_counts import format_class_counts

import math
import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainterPath, QPen


HUD_TYPES = ('frame', 'time', 'scale', 'counts', 'events', 'camera')
HUD_DEFAULTS = {
    'frame': dict(font_size=25, position='L, B, 2', weight=700),
    'time': dict(font_size=25, position='L, B, 3', weight=600, enabled=False),
    'scale': dict(font_size=25, position='L, B, 1', weight=700),
    'counts': dict(font_size=25, position='R, B, 1', weight=700),
    'events': dict(font_size=17, position='L, B, 4', weight=600),
    'camera': dict(font_size=25, position='R, B, 2', weight=700),
}


def parse_hud_position(value):
    parts = str(value).upper().replace(',', ' ').split()
    if len(parts) != 3 or parts[0] not in ('L', 'C', 'R') or parts[1] not in ('T', 'M', 'B'):
        raise ValueError('Use horizontal L/C/R, vertical T/M/B, and an integer priority.')
    return parts[0], parts[1], int(parts[2])


def draw_text(painter, x, y, text, *, size=25, color=(255, 255, 255),
              outline=(0, 0, 0), outline_width=2, weight=700, italic=False):
    font = QFont()
    font.setPointSizeF(float(size))
    font.setWeight(QFont.Weight(int(weight)))
    font.setItalic(bool(italic))
    path = QPainterPath()
    path.addText(QPointF(float(x), float(y)), font, str(text))
    if outline_width > 0:
        painter.setPen(QPen(QColor(*outline), float(outline_width), Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)
    painter.fillPath(path, QColor(*color))
    return path.boundingRect().width()


def positioned_text_runs(painter, instance, point):
    x = point.x() + instance.screen_offset_x
    y = point.y() + instance.screen_offset_y
    runs = instance.runs or ((instance.text, instance.weight, instance.italic),)
    if len(runs) == 1 and not instance.align_x:
        text, weight, italic = runs[0]
        yield QPointF(x, y), text, weight, italic
        return
    advances = []
    for text, weight, italic in runs:
        font = QFont()
        font.setPointSizeF(instance.size)
        font.setWeight(QFont.Weight(weight))
        font.setItalic(italic)
        advances.append(QFontMetricsF(font, painter.device()).horizontalAdvance(text))
    x -= instance.align_x * sum(advances)
    for (text, weight, italic), advance in zip(runs, advances):
        yield QPointF(x, y), text, weight, italic
        x += advance


def draw_text_instance(painter, instance, point):
    for position, text, weight, italic in positioned_text_runs(painter, instance, point):
        draw_text(painter, position.x(), position.y(), text, size=instance.size,
                  color=instance.rgba, outline=instance.outline_rgba,
                  outline_width=instance.outline_width, weight=weight, italic=italic)


def local_hud_scale_bar(calibration, width_px, height_px, display_scale):
    """Measure a horizontal scale bar at the centre of the visible picture."""
    ox, oy = width_px / 2., height_px / 2.
    if not (math.isfinite(ox) and math.isfinite(oy) and ox > 0 and oy > 0):
        return None
    # Invert the measured distance along this horizontal ray. Sampling also
    # rejects an invalid projective branch or a locally non-monotone map.
    dx = np.linspace(0., ox, 65)
    points = np.column_stack((ox + dx, np.full(len(dx), oy)))
    xy_cm = pixels_to_metric(calibration, points, origin_px=(ox, oy))
    distance = np.linalg.norm(xy_cm, axis=1)
    valid = np.flatnonzero(~np.isfinite(distance))
    end = int(valid[0]) if len(valid) else len(distance)
    distance, dx = distance[:end], dx[:end]
    if len(dx) < 2 or not np.all(np.diff(distance) > 0):
        return None
    cm_values = np.asarray([.5, 1, 2, 5, 10, 20, 50, 100])
    cm_values = cm_values[cm_values <= distance[-1]]
    if not len(cm_values):
        return None
    lengths = np.interp(cm_values, distance, dx) * display_scale
    selected = int(np.argmin(np.abs(lengths - 100.)))
    return float(cm_values[selected]), float(lengths[selected])


def hud_layout(width, height, frame, total, video_info, counts, camera=None,
               *, settings=None, display_scale=1.0):
    from rendering.reviewer_render import frame_marker_labels
    options = dict(settings or {})
    blocks = []
    for name in HUD_TYPES:
        style = dict(color=(255, 255, 255), outline_color=(0, 0, 0), outline_width=2, enabled=True)
        style.update(HUD_DEFAULTS[name])
        setting = options.get(name, {})
        style.update(setting if isinstance(setting, dict) else {'enabled': bool(setting)})
        if style['enabled']:
            blocks.append(dict(name=name, style=style, texts=[], width=0, height=0))

    def add_text(block, value, x=0, top=0, *, factor=1, weight=None):
        style = block['style']
        size, stroke = style['font_size']*factor, style['outline_width']*(.25 if factor != 1 else 1)
        weight = weight or style['weight']
        font = QFont()
        font.setPointSizeF(size)
        font.setWeight(QFont.Weight(weight))
        path = QPainterPath()
        path.addText(QPointF(0, 0), font, str(value))
        rect = path.boundingRect()
        baseline = top - rect.top() + stroke
        block['texts'].append((x - rect.left() + stroke, baseline, value, size, weight, stroke))
        block['width'] = max(block['width'], x + rect.width() + 2*stroke)
        block['height'] = max(block['height'], top + rect.height() + 2*stroke)
        return baseline

    labels = frame_marker_labels(frame, video_info)
    for event in video_info.get('info_events', []) or []:
        lo, hi = sorted((int(event['start']), int(event['end'])))
        label = event_label(event,video_info)
        if lo <= frame <= hi and label and label not in labels:
            labels.append(label)
    for label in video_info.get('active_events', []) or []:
        if label and label not in labels:
            labels.append(label)
    scale = video_info.get('scale') or video_info.get('scale_px_per_cm')
    try:
        scale = float(scale) * display_scale
    except (TypeError, ValueError):
        scale = math.nan
    for block in blocks:
        name = block['name']
        if name == 'frame':
            add_text(block, block['style'].get('text','Frame {frame}/{total}').format(frame=frame,total=total))
        elif name == 'time':
            fps = safe_float(video_info.get('fps'), 0.)
            if not fps or fps <= 0 or not math.isfinite(fps):
                continue
            timestamps = video_info.get('frame_pts')
            if timestamps:
                elapsed = timestamps[max(1, min(frame, len(timestamps)))-1] - timestamps[0]
                interval = timestamps[-1] - timestamps[-2] if len(timestamps) > 1 else 0.
                duration = timestamps[-1] - timestamps[0] + (interval if interval > 0 else 1/fps)
            else:
                elapsed, duration = (frame-1)/fps, total/fps
            show_hours = duration >= 3600
            text = block['style'].get('text', 'Time {time}/{total}')
            add_text(block, text.format(time=format_video_time(elapsed, show_hours=show_hours),
                                        total=format_video_time(duration, show_hours=show_hours)))
        elif name == 'counts':
            add_text(block, format_class_counts(counts, block['style']))
        elif name == 'events' and labels:
            add_text(block, ', '.join(labels))
        elif name == 'scale' and math.isfinite(scale) and scale > 0:
            cm = min((.5, 1, 2, 5, 10, 20, 50, 100), key=lambda v: abs(v*scale-100))
            length = max(8, round(cm*scale))
            cal = normalize_calibration(video_info.get('scale_calibration'))
            if isinstance(cal, dict):
                picture_width, picture_height = video_info.get('scale_picture_size', (video_info.get('width'), video_info.get('height')))
                local = local_hud_scale_bar(cal, safe_float(picture_width), safe_float(picture_height), display_scale)
                if local is None:
                    continue
                cm, length = local
            baseline = add_text(block, block['style'].get('text','{cm:g} cm').format(cm=cm), x=length+8)
            block['bar'] = (QPointF(2, baseline-5), QPointF(length+2, baseline-5))
        elif name == 'camera':
            motion = camera or {}
            label = str(motion.get('keyframe_label', '') or '')
            if label:
                add_text(block, label)
            dx, dy = float(motion.get('dx', 0)), float(motion.get('dy', 0))
            magnitude = math.hypot(dx, dy)
            if motion.get('active') and math.isfinite(magnitude) and magnitude > 0:
                add_text(block, block['style'].get('text','Cam'), top=block['height']+4, factor=.4, weight=500)
                length = max(24, min(max(36, width/10), 18+float(motion.get('scale', 3))*magnitude))
                block['width'] = max(block['width'], length+24)
                center = QPointF(block['width']/2, block['height']+12+length/2)
                start = center-QPointF(dx/magnitude, dy/magnitude)*length*.45
                end = center+QPointF(dx/magnitude, dy/magnitude)*length*.55
                angle = math.atan2(dy, dx)
                heads = [end-QPointF(math.cos(angle+delta), math.sin(angle+delta))*11
                         for delta in (-math.radians(28), math.radians(28))]
                block['arrow'] = (start, end, heads)
                block['height'] += length+24

    groups = {}
    for block in blocks:
        if block['height']:
            horizontal, vertical, priority = parse_hud_position(block['style']['position'])
            block['priority'] = priority
            groups.setdefault((horizontal, vertical), []).append(block)
    result = []
    for (horizontal, vertical), group in groups.items():
        offset, upper, lower = 0, height/2, height/2
        for index, block in enumerate(sorted(group, key=lambda b: b['priority'])):
            w, h = block['width'], block['height']
            x = {'L': 12, 'C': (width-w)/2, 'R': width-12-w}[horizontal]
            if vertical == 'M':
                if index == 0:
                    y = height/2-h/2
                elif lower-height/2 <= height/2-upper:
                    y = lower+6
                else:
                    y = upper-6-h
                upper, lower = min(upper, y), max(lower, y+h)
            else:
                y = 12+offset if vertical == 'T' else height-12-offset-h
            block['rect'] = QRectF(x, y, w, h)
            offset += h+6
            result.append(block)
    return result


def draw_hud(painter, width, height, frame, total, video_info, counts, camera=None,
             *, settings=None, display_scale=1.0):
    for block in hud_layout(width, height, frame, total, video_info, counts, camera,
                            settings=settings, display_scale=display_scale):
        style, rect = block['style'], block['rect']
        color, outline, stroke = style['color'], style['outline_color'], style['outline_width']
        for x, y, value, size, weight, text_stroke in block['texts']:
            draw_text(painter, rect.x()+x, rect.y()+y, value, size=size, weight=weight,
                      color=color, outline=outline, outline_width=text_stroke)
        origin = rect.topLeft()
        for layer, (rgb, pen_width) in enumerate(((outline, 2+2*stroke), (color, 2))):
            if layer == 0 and stroke <= 0:
                continue
            if 'bar' in block:
                # Text paths have half of their outline pen outside the fill.
                painter.setPen(QPen(QColor(*rgb), 2+stroke if layer == 0 else 2, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                painter.drawLine(block['bar'][0]+origin, block['bar'][1]+origin)
            if 'arrow' in block:
                painter.setPen(QPen(QColor(*rgb), pen_width, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
                start, end, heads = block['arrow']
                painter.drawLine(start+origin, end+origin)
                for head in heads:
                    painter.drawLine(end+origin, head+origin)
