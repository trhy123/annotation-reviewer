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


HUD_TEMPLATES = dict(frame='Frame {frame}/{total}', time='Time {time}/{duration}',
                     scale='{cm:g} cm', counts='{counts}', events='{events}', camera='Cam')
HUD_TYPES = tuple(HUD_TEMPLATES)
HUD_VARIABLES = ('frame', 'total', 'time', 'duration', 'fps', 'counts', 'events', 'key', 'px_per_cm')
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


def viewport_scale_bar(calibration, bounds, zoom, previous=None, content=None):
    """Find visible endpoints and solve their measured distance in display-picture coordinates."""
    from core.scale_calibration import ruler_axis_positions
    from core.camera_geometry import transform_points_homography
    x0, y0, x1, y1 = bounds
    if min(x1-x0, y1-y0, zoom) <= 0:
        return None
    cal = normalize_calibration(calibration)
    ruler = isinstance(cal, dict) and cal.get('type') == 'ruler_1d'
    low = np.array([x0, y0])
    high = np.array([x1, y1])
    anchor = np.clip([x0+14/zoom, y1-20/zoom], low, high)
    if ruler:
        line = np.asarray(cal['lines'][0]['points'])[[0, -1]]
        if 'input_to_scale_px' in cal:
            line = transform_points_homography(line, np.linalg.inv(cal['input_to_scale_px']))
        if not np.isfinite(line).all():
            return None
        along = line[1]-line[0]
        starts = line[0] + np.linspace(0., 1., 33)[:, None]*along
        directions = [along / np.linalg.norm(along), -along / np.linalg.norm(along)]
    else:
        starts = np.array([[x, y] for y in np.linspace(anchor[1], y0, 5)
                           for x in np.linspace(anchor[0], x1, 5)])
        directions = [np.array([1., 0.])]
    starts = starts[((starts >= low) & (starts <= high)).all(axis=1)]
    polygon = None
    if content is not None:
        import cv2
        polygon = np.asarray(content, dtype=np.float32)
        if not np.isfinite(polygon).all():
            return None
    for index in np.argsort(np.linalg.norm(starts-anchor, axis=1)):
        pt = starts[index]
        for direction in directions:
            offsets = np.linspace(0., 160./zoom, 33)
            sample = pt + offsets[:, None] * direction
            valid = ((sample >= low) & (sample <= high)).all(axis=1)
            if polygon is not None:
                valid &= [cv2.pointPolygonTest(polygon, tuple(v), False) >= 0 for v in sample]
            def distances(points):
                if ruler:
                    positions = ruler_axis_positions(cal, np.vstack([pt, points]))
                    return abs(positions[1:] - positions[0])
                return np.linalg.norm(pixels_to_metric(cal, points, origin_px=tuple(pt)), axis=1)
            d = distances(sample)
            invalid = np.flatnonzero(~valid | ~np.isfinite(d) | np.r_[False, np.diff(d)<=0])
            n = int(invalid[0]) if len(invalid) else len(sample)
            if n < 3 or d[n-1] <= 0:
                continue
            exponent = math.floor(math.log10(d[n-1]))
            choices = np.array([c*10.**k for k in range(exponent-2, exponent+1)
                                for c in (1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8)])
            choices = choices[choices <= d[n-1]]
            if not len(choices):
                continue
            lengths = np.interp(choices, d[:n], offsets[:n])*zoom
            pick = np.argmin(abs(lengths-105))
            if previous in choices:
                old = np.flatnonzero(choices == previous)[0]
                if 80 <= lengths[old] <= 140:
                    pick = old
            if lengths[pick] < 35:
                continue
            cm = choices[pick]
            j = max(1, np.searchsorted(d[:n], cm))
            a,b = offsets[j-1:j+1]
            for _ in range(32):
                mid = (a+b)/2
                if distances((pt+mid*direction)[None])[0] < cm:
                    a = mid
                else:
                    b = mid
            return pt, pt + (a+b)/2 * direction, float(cm)
    return None


def hud_layout(width, height, frame, total, video_info, counts, camera=None,
               *, settings=None, display_scale=1.0):
    from rendering.reviewer_render import frame_marker_labels
    options = dict(settings or {})
    blocks = []
    for name in (*HUD_TYPES, *(k for k in options if k.startswith('custom_'))):
        style = dict(color=(255, 255, 255), outline_color=(0, 0, 0), outline_width=2, enabled=True)
        style.update(HUD_DEFAULTS.get(name, HUD_DEFAULTS['frame']))
        setting = options.get(name, {})
        style.setdefault('text', HUD_TEMPLATES.get(name, ''))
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
    if video_info.get('camera_frame_status') in {'source_fallback', 'unregistered', 'review_unresolved'}:
        from app.i18n import tr
        warning = dict(name='registration', style=dict(color=(255,210,70), outline_color=(0,0,0), outline_width=1,
                       font_size=16, position='L, T, 0', weight=600), texts=[], width=0, height=0)
        blocks.append(warning)
        add_text(warning, tr('Source frame · registration unavailable'))
    fps = safe_float(video_info.get('fps'), 0.)
    variables = dict(frame=frame, total=total, events=', '.join(labels), key=(camera or {}).get('keyframe_label') or '',
                     counts=format_class_counts(counts, options.get('counts')), time='', duration='', fps='',
                     px_per_cm=f'{scale/display_scale:g}' if math.isfinite(scale) else '')
    if math.isfinite(fps) and fps > 0:
        timestamps = video_info.get('frame_pts')
        if timestamps:
            elapsed = timestamps[max(1, min(frame, len(timestamps)))-1] - timestamps[0]
            interval = timestamps[-1] - timestamps[-2] if len(timestamps) > 1 else 0.
            duration = timestamps[-1] - timestamps[0] + (interval if interval > 0 else 1/fps)
        else:
            elapsed, duration = (frame-1)/fps, total/fps
        variables.update(fps=f'{fps:g}', time=format_video_time(elapsed, show_hours=duration >= 3600),
                         duration=format_video_time(duration, show_hours=duration >= 3600))

    def content(block, **extra):
        text = block['style']['text']
        return text.format(**(variables | extra))

    for block in blocks:
        name = block['name']
        if name == 'registration':
            continue
        if name in ('frame', 'time', 'counts', 'events') or name.startswith('custom_'):
            if name == 'time' and not variables['time'] or name == 'events' and not labels:
                continue
            text = content(block)
            if text:
                add_text(block, text)
        elif name == 'scale' and math.isfinite(scale) and scale > 0:
            cal = normalize_calibration(video_info.get('scale_calibration'), scale/display_scale)
            pw, ph = video_info.get('scale_picture_size', (video_info.get('width') or width/display_scale,
                                                         video_info.get('height') or height/display_scale))
            viewport = video_info.get('scale_viewport', (0., 0., pw, ph))
            bounds = (max(0., viewport[0]), max(0., viewport[1]), min(pw, viewport[2]), min(ph, viewport[3]))
            memory = video_info.get('scale_hud_memory', {})
            measured = viewport_scale_bar(cal, bounds, display_scale, memory.get('cm'), video_info.get('scale_content'))
            if measured is None:
                continue
            start, end, cm = measured
            memory['cm'] = cm
            delta = (end-start)*display_scale
            label = content(block, cm=cm)
            if isinstance(cal, dict) and cal['type'] == 'ruler_1d':
                from app.i18n import tr
                label += ' · ' + tr('Along ruler')
            # Sample in the visible image, then draw that vector inside the configured HUD block.
            dx, dy = delta
            bar_width = abs(dx) + 4
            label_x = bar_width + 6
            add_text(block, label, x=label_x)
            if block['width'] > width - 24:
                # On a narrow viewport put the units above the bar.
                block['texts'].clear()
                block['height'] = block['width'] = 0
                add_text(block, label)
                block['width'] = max(block['width'], bar_width)
                block['height'] += abs(dy) + 12
            else:
                block['height'] = max(block['height'], abs(dy) + 12)
            bar_start = QPointF(2 - min(0., dx), block['height'] - 8 - max(0., dy))
            block['bar'] = (bar_start, bar_start + QPointF(*delta))
        elif name == 'camera':
            motion = camera or {}
            label = str(motion.get('keyframe_label', '') or '')
            if label:
                add_text(block, label)
            dx, dy = float(motion.get('dx', 0)), float(motion.get('dy', 0))
            magnitude = math.hypot(dx, dy)
            if motion.get('active') and math.isfinite(magnitude) and magnitude > 0:
                add_text(block, content(block), top=block['height']+4, factor=.4, weight=500)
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
    scale_block = next((block for block in result if block['name'] == 'scale'), None)
    if scale_block is not None:
        occupied = [scale_block['rect'].adjusted(-6, -6, 6, 6)]
        for block in result:
            if block is scale_block:
                continue
            rect = block['rect']
            if any(rect.intersects(area) for area in occupied):
                candidates = [rect.translated(0, y-rect.top()) for area in occupied
                              for y in (area.top()-rect.height()-1, area.bottom()+1)]
                visible = [r for r in candidates if r.top() >= 0 and r.bottom() <= height
                           and not any(r.intersects(area) for area in occupied)]
                if visible:
                    rect = block['rect'] = min(visible, key=lambda r: abs(r.top()-rect.top()))
            occupied.append(rect)
    for block in result:
        position = block['style'].get('export_position')
        if position is not None:
            rect = block['rect']
            rect.moveLeft(min(position[0]*width, max(0., width-rect.width())))
            rect.moveTop(min(position[1]*height, max(0., height-rect.height())))
    return result


def draw_hud(painter, width, height, frame, total, video_info, counts, camera=None,
             *, settings=None, display_scale=1.0):
    blocks = hud_layout(width, height, frame, total, video_info, counts, camera,
                        settings=settings, display_scale=display_scale)
    for block in blocks:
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
    return blocks
