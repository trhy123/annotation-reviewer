"""Output-space grid, crop and HUD shared by export renderers."""
import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF
from PySide6.QtGui import QColor, QPainter, QPen

from core.camera_geometry import transform_points_homography
from core.scale_calibration import nice_tick_step_cm, rebase_calibration
from rendering.qt_export_renderer import image_for_frame
from rendering.metric_grid import MetricGridPathCache, draw_metric_grid, metric_axis_geometry, metric_grid_path
from rendering.gl_overlay_renderer import axis_label_offset
from rendering.hud_renderer import draw_hud, draw_text
from rendering.class_counts import details_class_counts
from rendering.reviewer_render import _camera_motion_matrix


def crop_bounds(rect, width, height):
    if rect is None:
        return (0, 0, int(width), int(height))
    x, y, w, h = map(lambda v: int(round(float(v))), rect)
    if x < 0 or y < 0 or w < 1 or h < 1 or x+w > width or y+h > height:
        raise ValueError('The export picture range must be inside the output canvas and have a positive size.')
    return x, y, w, h


def metric_export_transform(scene, details):
    relative = scene['reference_to_motion']
    return scene['transform'] if relative is None else _camera_motion_matrix(details.get('camera_motion')) @ relative


def draw_export_axes(painter, rect, scene, transform, options):
    style = options.get('axis_settings', {})
    alpha = int(style.get('alpha', 220))
    width = float(style.get('width', 3))
    outline = float(style.get('outline_width', 1))
    size = float(style.get('label_font_size', 11))
    label_outline = float(style.get('label_outline_width', 1))
    tick_len = float(style.get('tick_len', 8))
    tick_min_spacing = float(style.get('tick_min_spacing', 55))
    rgb = (*style.get('color', (255, 255, 255)), alpha)
    label_rgb = (*style.get('label_color', (255, 255, 255)), alpha)
    axes, ticks = metric_axis_geometry(
        scene['calibration'] if width > 0 else None, scene['origin'], transform, rect,
        lambda scale: nice_tick_step_cm(scale, target_px=tick_min_spacing), tick_len,
        scope=scene.get('scope', 'canvas'), axis_rotation=scene.get('axis_rotation'),
    )
    painter.setClipRect(rect)
    if width > 0:
        if outline > 0:
            painter.setPen(QPen(QColor(0, 0, 0, alpha), width + outline * 2))
            for line in axes:
                painter.drawLine(QLineF(*line))
        painter.setPen(QPen(QColor(*rgb), width))
        for line in axes:
            painter.drawLine(QLineF(*line))
    origin = transform_points_homography([scene['origin']], transform)[0]
    if np.isfinite(origin).all():
        draw_text(painter, origin[0] + 6, origin[1] - 6, 'origin (0,0)',
                  size=size, color=label_rgb, outline_width=label_outline, weight=500)
    for line, point, value, horizontal in ticks:
        painter.setPen(QPen(QColor(*rgb), max(.5, width - 1)))
        painter.drawLine(QLineF(*line))
        label = f'{value:g}'
        dx, dy = axis_label_offset(label, size, tick_len, horizontal=horizontal, device=painter.device(),
                                   outline_width=label_outline)
        draw_text(painter, point[0] + dx, point[1] + dy, label, size=size, color=label_rgb,
                  outline=(0, 0, 0, alpha), outline_width=label_outline, weight=500)


def pose_frames(df, ranges, external_path=None):
    """Share the source row references across raster and retained exports."""
    from core.reviewer_core import bool_keep_mask, safe_int
    rows = {}
    if external_path:
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        with closing(sqlite3.connect(Path(external_path).resolve().as_uri()+'?mode=ro', uri=True)) as db:
            for a,b in ranges:
                for f,pose in db.execute('SELECT frame,pose_json FROM reviewed_detections WHERE frame BETWEEN ? AND ?', (a,b)):
                    rows.setdefault(f, []).append((pose, None))
    if 'pose_json' not in df:
        return rows
    keep = bool_keep_mask(df) & df['pose_json'].notna()
    data = df.loc[keep, ['frame', 'pose_json'] + (['pose_review'] if 'pose_review' in df else [])]
    for frame, value, *review in data.itertuples(name=None, index=False):
        f = safe_int(frame, None)
        if f is not None and any(start <= f <= end for start, end in ranges):
            rows.setdefault(f, []).append((value, review[0] if review else None))
    return rows


def draw_export_poses(frame, rows, options, matrix):
    from core.pose import decode
    from rendering.pose_overlay import draw_pose

    def project(x, y):
        if matrix is None:
            return QPointF(x, y)
        xy = transform_points_homography([(x, y)], matrix)[0]
        return QPointF(*xy) if np.isfinite(xy).all() else None

    image = image_for_frame(frame)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for value, flag in rows:
            pose = decode(value)
            if pose:
                draw_pose(painter, pose, flag, project, options)
    finally:
        painter.end()


def finish_export_frame(frame, frame_id, video_info, details, options, bounds, source_to_output):
    x, y, width, height = bounds
    local = options.get('local_view')
    grid = options.get('metric_grid') or {}
    axes = options.get('metric_axes')
    status = (details.get('camera_motion') or {}).get('camera_status')
    fallback = status in ('source_fallback', 'unregistered', 'review_unresolved')
    if (grid or axes) and not fallback:
        image = image_for_frame(frame)
        rect = QRectF(image.rect()) if local is not None else QRectF(x, y, width, height)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if 'transform' in grid:
                cache = grid.get('_cache')
                if cache is None:
                    grid['_cache'] = cache = MetricGridPathCache()
                path = cache.path(grid, rect, metric_export_transform(grid, details))
                draw_metric_grid(painter, path, grid['style'], rect)
            elif grid.get('lines'):
                if '_path' not in grid:
                    grid['_path'] = metric_grid_path(grid['lines'])
                draw_metric_grid(painter, grid['_path'], grid['style'], rect)
            if axes:
                draw_export_axes(painter, rect, axes, metric_export_transform(axes, details), options)
        finally:
            painter.end()
    if options.get('pose') and details.get('pose_rows'):
        draw_export_poses(frame, details['pose_rows'], options['pose'], None if fallback else source_to_output)
    if local is not None:
        frame = local.warp(frame)
    frame = np.ascontiguousarray(frame[y:y+height, x:x+width])
    if options.get('show_hud', True) or fallback:
        image = image_for_frame(frame)
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            video_info = dict(video_info, camera_frame_status=status)
            scale = options.get('metric_scale_bar')
            if fallback:
                video_info.update(scale=None, scale_px_per_cm=None)
                scale = None
            if local is not None and not fallback:
                video_info.update(scale_calibration=local.scale, scale_px_per_cm=local.scale, scale_picture_size=(width, height))
                video_info.pop('scale_content', None)
            elif scale is not None:
                shift = np.array([[1., 0., x], [0., 1., y], [0., 0., 1.]])
                try:
                    calibration = rebase_calibration(scale['calibration'], np.linalg.inv(metric_export_transform(scale, details)) @ shift)
                except np.linalg.LinAlgError:
                    calibration = None
                video_info = dict(video_info, scale_calibration=calibration, scale_picture_size=(width, height))
                if source_to_output is not None:
                    w, h = video_info.get('source_width', video_info.get('width')), video_info.get('source_height',video_info.get('height'))
                    if w and h:
                        video_info['scale_content'] = transform_points_homography([[0,0],[w,0],[w,h],[0,h]],source_to_output)-[x,y]
                if calibration is None:
                    video_info.update(scale=None, scale_px_per_cm=None)
            draw_hud(painter, width, height, frame_id, int(video_info.get('total_frames') or 1),
                     video_info, details_class_counts(details),
                     details.get('camera_motion') if options.get('show_camera_hud', False) else None,
                     settings=options.get('hud'))
        finally:
            painter.end()
    return frame


def deinterlace_source_picture(image, parity):
    """Keep the first field and reconstruct its missing rows before drawing overlays."""
    result = image.copy()
    last = len(image) - 1 - ((len(image) - 1 - parity) % 2)
    missing = np.arange(1 - parity, len(image), 2)
    above = np.clip(missing - 1, parity, last)
    below = np.clip(missing + 1, parity, last)
    result[missing] = (image[above].astype(np.uint16) + image[below] + 1) // 2
    return result
