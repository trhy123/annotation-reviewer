from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QEvent
from PySide6.QtCore import QObject
from PySide6.QtCore import QPoint
from PySide6.QtCore import QPointF
from PySide6.QtCore import QRectF
from PySide6.QtCore import Qt
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtGui import QCursor
from PySide6.QtGui import QPainterPath
from PySide6.QtGui import QPen
from PySide6.QtGui import QPolygon
from PySide6.QtGui import QPolygonF
from PySide6.QtGui import QTransform
from PySide6.QtWidgets import QApplication, QWidget, QLineEdit, QAbstractSpinBox
from ui.widgets import QComboBox
from rendering.overlay_data_store import FrameOverlayPacket
from rendering.trail_overlay_store import make_entity_style
import copy
import math
import numpy as np
from ui.timeline import TrajectoryTimelineMarker
from tracking.trajectory_edit import smooth_segments


def _screen_points(points, matrix):
    hom = np.column_stack((points, np.ones(len(points)))) @ matrix.T
    return hom[:, :2] / hom[:, 2, None]


def _polygon(points):
    return QPolygonF([QPointF(float(x), float(y)) for x, y in points])


def _trajectory_path(points, matrix, *, pick=False):
    path = QPainterPath()
    picks = []
    for group in np.split(points, np.flatnonzero(np.diff(points[:, 0]) != 1) + 1):
        if not len(group):
            continue
        segments = smooth_segments(group)
        samples = np.vstack((segments[:, 1:3], segments[-1, 4:6])) if len(segments) else group[:, 1:]
        screen = _screen_points(samples, matrix)
        path.addPolygon(_polygon(screen))
        if pick:
            if len(segments):
                picks.append(np.column_stack((segments[:, 0], screen[:-1], segments[:, 3], screen[1:])))
            else:
                picks.append(np.tile(np.column_stack((group[:, 0], screen)), (1, 2)))
    return path, np.concatenate(picks) if picks else np.empty((0, 6))


def _trajectory_arrows(frames, screen):
    arrows = QPainterPath()
    arrows.setFillRule(Qt.FillRule.WindingFill)
    for group in np.split(np.arange(len(screen)), np.flatnonzero(np.diff(frames) != 1) + 1):
        if not len(group):
            continue
        direction = np.diff(screen[group], axis=0, append=screen[group[-1:]])
        valid = np.flatnonzero(np.linalg.norm(direction, axis=1) > 1e-6)
        if len(valid):
            indices = np.minimum(np.searchsorted(valid, np.arange(len(group))), len(valid)-1)
            direction = direction[valid[indices]]
        else:
            direction[:] = (1., 0.)
        direction /= np.linalg.norm(direction, axis=1)[:, None]
        normal = np.column_stack((-direction[:, 1], direction[:, 0]))
        points = screen[group]
        base = points - direction * 3
        triangles = np.stack((points + direction * 5, base + normal * 3.5, base - normal * 3.5), axis=1)
        for triangle in triangles:
            arrows.addPolygon(_polygon(triangle))
            arrows.closeSubpath()
    return arrows


class TrackingCanvasInteraction(QObject):
    """Shared trajectory tools and Track input in source-video coordinates."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.drag = None
        self.curve_drag = None
        self.hover_point = None
        self.preview_hover = None
        self.preview_hover_part = None
        self.pick_key = None
        self.pick_visible_key = self.pick_screen_key = None
        self.pick_visible_points = np.empty((0, 4))
        self.pick_screen_points = np.empty((0, 2))
        self.geometry_key = self.paths_key = None
        self.segment_start = None
        self.draw_stroke = None
        self.pick_resume_timer = QTimer(self)
        self.pick_resume_timer.setSingleShot(True)
        self.pick_resume_timer.setInterval(3000)
        self.pick_resume_timer.timeout.connect(self.resume_trail_pick)
        QApplication.instance().installEventFilter(self)
        window.canvas.tracking_overlay = self.paint

    def source_point(self, pos, *, allow_outside=False):
        if self.window.canvas.picture_size is None:
            return None
        try:
            x, y = self.window.canvas.widget_to_source_float(pos, allow_outside=allow_outside)
        except ValueError:
            return None
        session = self.window.session
        if not math.isfinite(x) or not math.isfinite(y):
            return None
        # Expanded canvas padding is not source video: do not clamp it onto an edge.
        if not allow_outside and not (0 <= x < session.width and 0 <= y < session.height):
            return None
        return float(x), float(y)

    def point(self, x, y):
        canvas = self.window.canvas
        return canvas.video_to_widget_float(*canvas.source_to_display_float(x, y))

    def trail_position(self, frame, x, y):
        motion = self.window.trail_camera_motion()
        if motion is None:
            return x, y
        from core.camera_geometry import transform_points_homography

        reference = motion.to_reference([frame], np.array([[x, y]], dtype=float))
        projected = transform_points_homography(reference, motion.matrix(self.window.current_frame))[0]
        return projected if np.isfinite(projected).all() else (x, y)

    def source_transform(self):
        canvas = self.window.canvas
        canvas._update_rects()
        rect = canvas._draw_rect
        width, height = canvas.picture_size or (1, 1)
        screen = np.array([[rect.width()/width, 0., rect.x()],
                           [0., rect.height()/height, rect.y()], [0., 0., 1.]])
        source = canvas.video_to_display_matrix
        return screen @ (np.eye(3) if source is None else source)

    def trail_points(self):
        window, ctrl = self.window, self.window.tracking_controller
        if ctrl.buffer is None:
            track_id = window.active_track_id
            if track_id is None:
                return np.empty((0, 3))
            rows = window.session.track_rows(track_id)
            return rows[['frame', 'x', 'y']].dropna().drop_duplicates('frame').sort_values('frame').to_numpy(float)
        limit = None if window.before_trail_simple_check.isChecked() else window.trail_frame_limit('before')
        bounds = None if limit is None else (max(1, window.current_frame-limit-2), window.current_frame+2)
        motion = window.trail_camera_motion()
        key = (ctrl.buffer.token, ctrl.buffer.version, bounds, motion.key if motion is not None else None)
        if key != self.geometry_key:
            from tracking.trajectory_edit import smooth_segments
            buffer = ctrl.buffer
            frames = sorted(buffer.original.keys() | buffer.rows.keys()) if bounds is None else range(bounds[0], bounds[1]+1)
            points = []
            for frame in frames:
                if frame in buffer.deleted:
                    continue
                row = buffer.rows.get(frame) or (buffer.original[frame][0] if frame in buffer.original else None)
                if row and math.isfinite(float(row['x'])) and math.isfinite(float(row['y'])):
                    points.append((frame, row['x'], row['y']))
            self.points = np.asarray(window.reference_trail_points(points), dtype=float).reshape(-1, 3)
            self.segments = smooth_segments(self.points)
            self.geometry_key = key
        return self.points

    def hover_colors(self):
        track_id,frame,_,_=self.hover_point
        window=self.window
        track_id,frame=int(track_id),int(frame)
        before=track_id in self.pick_ids('before') and (window.before_trail_simple_check.isChecked() or frame<=window.current_frame)
        mode='before' if before else 'after'
        rgb=window.id_rgb(track_id)
        simple=getattr(window,mode+'_trail_simple_check').isChecked()
        if simple:
            color=window.color_tuple(getattr(window,mode+'_start_color')) if getattr(window,mode+'_apply_color_all_check').isChecked() else rgb
        else:
            distance=window.trail_shared_fade_distance(mode,window.current_frame)
            ratio=np.clip(abs(window.current_frame-frame)/distance,0,1)
            near,far=window.trail_endpoint_rgbs(rgb,mode)
            step=window.trail_color_bucket_spin.value()
            color=tuple(int(np.clip(round((near[i]+ratio*(far[i]-near[i]))/step)*step,0,255)) for i in range(3))
        return QColor(*rgb),QColor(*color)

    def set_hover(self, point, source='trail'):
        if point == self.hover_point and source == getattr(self, 'hover_source', 'trail'):
            return
        self.hover_point=point
        self.hover_source=source
        window=self.window
        if not hasattr(window,'_trajectory_marker'):
            window._trajectory_marker=TrajectoryTimelineMarker(window.slider)
        marker=window._trajectory_marker
        marker.frame=None
        if point is not None:
            track_id,frame,_,_=point
            ctrl=window.tracking_controller
            lab = getattr(getattr(window, 'inference_ui', None), 'lab', None)
            if lab is not None and lab.active():
                from ui.preview_tables import track_rows
                rows = track_rows(lab, getattr(self,'preview_pick_keys',{}).get(int(track_id),lab.focus_key))
                rows = rows[rows.frame == int(frame)]
                row = rows.iloc[0].to_dict() if len(rows) else {}
            elif ctrl.buffer is not None and ctrl.buffer.track_id==int(track_id):
                row=ctrl.buffer.merged_rows().get(int(frame),{})
            else:
                rows=window.session.frame_rows(int(frame))
                rows=rows[rows.track_id==int(track_id)]
                row=rows.iloc[0].to_dict() if len(rows) else {}
            self.hover_label=f"{row.get('class','')} {int(row.get('track_id',track_id))} ({int(frame)})".strip()
            marker.frame=int(frame)
            marker.color=self.hover_colors()[1]
        marker.raise_();marker.update()
        window.canvas.update()

    def preview_hit(self, pos):
        from tracking.trajectory_edit import nearest_frame
        preview=self.window.tracking_controller.curve_preview
        if preview is None:
            return None
        self.update_curve_geometry()
        return nearest_frame(self.curve_screen_points,(pos.x(),pos.y()),np.eye(3)[:2],self.window.current_frame,
                             segments=self.curve_pick_segments)

    def set_preview_hover(self, frame, part=None):
        if (self.preview_hover, self.preview_hover_part) == (frame, part):
            if hasattr(self.window,'_preview_trajectory_marker'):
                self.window._preview_trajectory_marker.raise_()
            return
        self.preview_hover = frame
        self.preview_hover_part = part
        window = self.window
        if not hasattr(window, '_preview_trajectory_marker'):
            window._preview_trajectory_marker = TrajectoryTimelineMarker(window.slider)
            window._preview_trajectory_marker.color = QColor(255,130,40)
        marker = window._preview_trajectory_marker
        marker.frame = frame
        marker.raise_()
        marker.update()
        window.canvas.update()


    def pick_ids(self, mode):
        window,ctrl=self.window,self.window.tracking_controller
        lab = getattr(getattr(window, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            keys = sorted(lab.selected_keys,key=str)
            self.preview_pick_keys = {}
            next_id = max([int(k[-1]) for k in keys]+[0])+1
            for identity in keys:
                track = int(identity[-1])
                if track in self.preview_pick_keys:
                    track,next_id = next_id,next_id+1
                self.preview_pick_keys[track] = identity
            return set(self.preview_pick_keys)
        ids=window.trail_ids_for_mode(mode)
        if mode=='before' and ctrl.camera_anchor is None and ctrl.buffer is not None and ctrl.panel.show_trail.isChecked():
            ids.add(ctrl.buffer.track_id)
        return ids

    def pickable_trail_points(self, *, visible_only=True):
        window, ctrl = self.window, self.window.tracking_controller
        before_ids, after_ids = self.pick_ids('before'), self.pick_ids('after')
        ids = before_ids | after_ids
        motion = window.trail_camera_motion()
        motion_key = motion.key if motion is not None else None
        key = (window._annotation_revision, window.session.navigation_revision, tuple(sorted(ids)),
               (ctrl.buffer.token, ctrl.buffer.version) if ctrl.buffer else None)
        lab = getattr(getattr(window, 'inference_ui', None), 'lab', None)
        preview = lab is not None and lab.active()
        if preview:
            from ui.preview_tables import source, track_rows
            key = ('preview', source(lab), frozenset(lab.selected_keys))
        key += (motion_key,)
        if key != self.pick_key:
            batches = []
            for track_id in sorted(ids):
                if preview:
                    rows = track_rows(lab, self.preview_pick_keys[track_id])
                    values = rows[['frame', 'x', 'y']].dropna().drop_duplicates('frame').to_numpy(float)
                elif ctrl.buffer and track_id == ctrl.buffer.track_id:
                    rows = ctrl.buffer.merged_rows()
                    values = np.asarray([(f, r['x'], r['y']) for f, r in rows.items()], dtype=float).reshape(-1, 3)
                else:
                    rows = window.session.track_rows(track_id)
                    values = rows[['frame', 'x', 'y']].dropna().drop_duplicates('frame').to_numpy(float)
                if len(values):
                    batches.append(np.column_stack((np.full(len(values), track_id), values)))
            self.pick_points = np.concatenate(batches) if batches else np.empty((0, 4))
            xy = self.pick_points[:, 2:4]
            self.pick_reference = xy if motion is None else motion.to_reference(self.pick_points[:, 1], xy)
            order = np.lexsort((self.pick_points[:,1], self.pick_points[:,0]))
            sorted_points = self.pick_points[order]
            connected = ((np.diff(sorted_points[:,0]) == 0) & (np.diff(sorted_points[:,1]) == 1))
            self.pick_connections = np.column_stack((order[:-1][connected], order[1:][connected]))
            self.pick_key = key
        visible_key = (key, visible_only, tuple(sorted(before_ids)), tuple(sorted(after_ids)),
                       window.current_frame, window.trail_before_check.isChecked(),
                       window.trail_after_check.isChecked(), window.before_trail_simple_check.isChecked(),
                       window.after_trail_simple_check.isChecked(), window.pick_all_check.isChecked(),
                       window.pick_before_edit.value(), window.pick_after_edit.value(),
                       window.trail_frame_limit('before'),window.trail_frame_limit('after'),
                       window.trail_allowed_frame_ranges('before'), window.trail_allowed_frame_ranges('after'))
        if visible_key == self.pick_visible_key:
            return self.pick_visible_points
        points = self.pick_points
        if not len(points):
            self.pick_visible_key = visible_key
            self.pick_visible_points = points
            return points
        visible = np.zeros(len(points), dtype=bool)
        finite = np.all(np.isfinite(points[:, 1:]), axis=1)
        for mode, mode_ids in (('before', before_ids), ('after', after_ids)):
            if visible_only and not getattr(window, 'trail_'+mode+'_check').isChecked():
                continue
            part = finite & np.isin(points[:,0], list(mode_ids))
            ranges = window.trail_allowed_frame_ranges(mode) if visible_only else ()
            if ranges:
                allowed = np.zeros(len(points), dtype=bool)
                for first, last in ranges:
                    allowed |= (points[:,1] >= first) & (points[:,1] <= last)
                part &= allowed
            if visible_only and not getattr(window, mode+'_trail_simple_check').isChecked():
                part &= points[:,1] <= window.current_frame if mode == 'before' else points[:,1] >= window.current_frame
                limit = window.trail_frame_limit(mode)
                if limit is not None:
                    part &= (points[:,1] >= window.current_frame-limit if mode == 'before'
                             else points[:,1] <= window.current_frame+limit)
            if visible_only:
                links = self.pick_connections
                connected = part[links[:,0]] & part[links[:,1]]
                drawable = np.zeros(len(points), dtype=bool)
                drawable[links[connected].ravel()] = True
                part &= drawable
            visible |= part
        if not window.pick_all_check.isChecked():
            visible &= points[:, 1] >= window.current_frame-window.pick_before_edit.value()
            visible &= points[:, 1] <= window.current_frame+window.pick_after_edit.value()
        self.pick_visible_key = visible_key
        self.pick_visible_points = points[visible]
        self.pick_visible_xy = self.pick_reference[visible]
        return self.pick_visible_points

    def tracking_input_active(self):
        ctrl = self.window.tracking_controller
        return ctrl.buffer is not None and (ctrl.manual_active or ctrl.running or ctrl.armed or ctrl.held or
                self.window.command_mode_tabs.currentWidget() is ctrl.panel)

    def nearest_trail_point(self, pos, *, modifiers=None, visible_only=False):
        window = self.window
        modifiers = QApplication.keyboardModifiers() if modifiers is None else modifiers
        if (not window.pick_trail_check.isChecked() or window.canvas.picture_size is None
                or modifiers & Qt.KeyboardModifier.ControlModifier or self.pick_resume_timer.isActive()):
            return None
        if self.tracking_input_active() or (window.change_continuous_check.isChecked() and window.apply_change_btn.isChecked()):
            return None
        points = self.pickable_trail_points(visible_only=visible_only)
        if not len(points):
            return None
        matrix = self.source_transform()
        motion = window.trail_camera_motion()
        if motion is not None:
            matrix = matrix @ motion.matrix(window.current_frame)
        screen_key = (self.pick_visible_key, tuple(matrix.ravel()))
        if screen_key != self.pick_screen_key:
            hom = np.column_stack((self.pick_visible_xy, np.ones(len(points)))) @ matrix.T
            self.pick_screen_points = hom[:, :2] / np.where(abs(hom[:, 2,None]) > 1e-9, hom[:, 2,None], np.nan)
            self.pick_screen_key = screen_key
        screen = self.pick_screen_points
        distance = np.sum((screen - (pos.x(), pos.y())) ** 2, axis=1)
        distance[~np.isfinite(distance)] = np.inf
        best = float(np.min(distance))
        if best > 12 ** 2:
            return None
        ties = np.flatnonzero(distance <= 12**2)
        order = np.lexsort((points[ties,0],distance[ties],np.abs(points[ties,1]-window.current_frame)))
        index = ties[order[0]]
        return tuple(points[index])

    def resume_trail_pick(self):
        canvas = self.window.canvas
        pos = canvas.mapFromGlobal(QCursor.pos())
        if (getattr(self, 'hover_source', 'trail') == 'trail' and self.drag is None
                and self.curve_drag is None and self.draw_stroke is None
                and canvas.isVisible() and canvas.rect().contains(pos)):
            self.set_hover(self.nearest_trail_point(pos))

    def progress_hover(self, frame):
        window = self.window
        point = None
        if window.pick_progress_check.isChecked() and window.canvas.picture_size is not None:
            points = self.pickable_trail_points(visible_only=False)
            if len(points):
                distance = abs(points[:, 1]-frame)
                ties = np.flatnonzero(distance == distance.min())
                active = ties[points[ties, 0] == window.active_track_id]
                index = int(active[0] if len(active) else ties[0])
                point = tuple(points[index])
        self.set_hover(point, source='progress')
        preview = window.tracking_controller.curve_preview
        self.set_preview_hover(int(frame) if preview is not None and int(frame) in preview.edit_frames else None)

    def progress_leave(self):
        if getattr(self, 'hover_source', 'trail') == 'progress':
            self.set_hover(None)
        self.set_preview_hover(None)

    def pick_trail(self, pos, *, modifiers=None):
        lab = getattr(getattr(self.window, 'inference_ui', None), 'lab', None)
        point = self.nearest_trail_point(pos, modifiers=modifiers, visible_only=lab is not None and lab.active())
        if point is None:
            return False
        visible = self.pickable_trail_points(visible_only=True)
        if not np.any((visible[:,0] == point[0]) & (visible[:,1] == point[1])):
            return False
        track_id, frame, _, _ = point
        if lab is not None and lab.active():
            from ui.preview_tables import focus_track
            focus_track(lab, self.preview_pick_keys[int(track_id)], int(frame))
            return True
        history = self.window.browse_history
        before = history.capture(selection=True)
        self.window.active_track_id = int(track_id)
        self.window.selected_track_ids.add(int(track_id))
        self.window.seek_frame(int(frame))
        history.selections.record(before, history.capture(selection=True))
        return True

    def paint_trail(self, painter):
        window, canvas = self.window, self.window.canvas
        if not window.trail_before_check.isChecked() or not window.tracking_controller.panel.show_trail.isChecked():
            return
        style = window.display_control_text(window.before_style_edit).lower()
        if 'wav' in style:
            if painter is None:
                return
            for segment in window.tracking_trails():
                color = canvas.tuple_qcolor(segment['color'], segment['alpha'])
                for first, second in zip(segment['points'], segment['points'][1:]):
                    canvas.draw_styled_line(painter, self.point(*first), self.point(*second), color, segment['thickness'], style)
            return
        self.trail_points()
        alpha_step, color_step = window.trail_alpha_bucket_spin.value(), window.trail_color_bucket_spin.value()
        key = (self.geometry_key, window.current_frame, window.vector_trail_style_signature(), alpha_step, color_step)
        if key != self.paths_key:
            self.paths = []
            self.gl_trail_parts = []
            segments = self.segments
            ranges = window.trail_allowed_frame_ranges('before')
            if ranges:
                visible = np.zeros(len(segments), dtype=bool)
                for first, last in ranges:
                    visible |= (segments[:,0] >= first) & (segments[:,3] <= last)
                segments = segments[visible]
            simple = window.before_trail_simple_check.isChecked()
            track_id = window.tracking_controller.buffer.track_id
            if simple:
                ratio = np.zeros(len(segments))
            else:
                current, limit = window.current_frame, window.trail_frame_limit('before')
                near = segments[:, 3]
                segments = segments[(near <= current) & (near >= (current-limit if limit else -np.inf))]
                distance = window.trail_shared_fade_distance('before', current)
                ratio = np.clip((current-segments[:, 3])/distance, 0., 1.) if len(segments) else np.array([])
            if len(segments):
                motion = window.trail_camera_motion()
                if motion is not None:
                    from core.camera_geometry import transform_points_homography

                    segments = segments.copy()
                    xy = transform_points_homography(segments[:, [1, 2, 4, 5]].reshape(-1, 2),
                                                      motion.matrix(window.current_frame)).reshape(-1, 4)
                    segments[:, [1, 2, 4, 5]] = xy
                    valid = np.isfinite(xy).all(axis=1)
                    segments, ratio = segments[valid], ratio[valid]
            if len(segments):
                alpha = window.before_start_alpha_spin.value() + ratio*(window.before_end_alpha_spin.value()-window.before_start_alpha_spin.value())
                width = window.before_start_width_spin.value() + ratio*(window.before_end_width_spin.value()-window.before_start_width_spin.value())
                if simple:
                    rgb = window.color_tuple(window.before_start_color) if window.before_apply_color_all_check.isChecked() else window.id_rgb(track_id)
                    start = end = np.array(rgb)
                else:
                    start, end = map(np.array, window.trail_endpoint_rgbs(window.id_rgb(track_id), 'before'))
                colors = np.clip(np.rint((start + ratio[:, None]*(end-start))/color_step)*color_step, 0, 255).astype(int)
                styles = np.column_stack([np.clip(np.rint(alpha/alpha_step)*alpha_step, 1, 255), np.maximum(1, np.rint(width*4)), colors]).astype(int)
                unique, inverse = np.unique(styles, axis=0, return_inverse=True)
                for index, (a, thickness, r, g, b) in enumerate(unique):
                    chosen = segments[(inverse == index) & (width > 0)]
                    style_code = 3 if 'dashdot' in style or 'dash-dot' in style else 1 if 'dash' in style else 2 if 'dot' in style else 0
                    self.gl_trail_parts.append((chosen[:, [1, 2, 4, 5]], (r, g, b, a), float(thickness)/4, style_code))
            self.paths_key = key
        if painter is None:
            return
        if getattr(self, '_qt_paths_key', None) != key:
            self.paths = []
            for segments, rgba, thickness, style_code in self.gl_trail_parts:
                path = QPainterPath()
                previous = None
                for x1, y1, x2, y2 in segments:
                    if previous != (x1, y1):
                        path.moveTo(float(x1), float(y1))
                    path.lineTo(float(x2), float(y2))
                    previous = (x2, y2)
                pen_style = (Qt.PenStyle.SolidLine, Qt.PenStyle.DashLine, Qt.PenStyle.DotLine, Qt.PenStyle.DashDotLine)[style_code]
                pen = QPen(QColor(*(int(v) for v in rgba)), thickness, pen_style)
                pen.setCosmetic(True)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                self.paths.append((path, pen))
            self._qt_paths_key = key
        matrix = self.source_transform()
        transform = QTransform(*matrix.T.ravel())
        painter.save()
        painter.setTransform(transform, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for path, pen in self.paths:
            painter.setPen(pen)
            painter.drawPath(path)
        painter.restore()

    def track_packet(self):
        ctrl, window = self.window.tracking_controller, self.window
        if ctrl.camera_anchor is not None:
            return None
        shader = window.trail_shader_check.isChecked() and 'wav' not in window.display_control_text(window.before_style_edit).lower()
        batches = ()
        trails = window.trail_before_check.isChecked() and ctrl.panel.show_trail.isChecked()
        config = window.current_trail_render_config() if trails else None
        motion = window.trail_camera_motion()
        if shader and trails:
            from rendering.trail_shader import PendingTrailGeometry
            if not hasattr(self,'pending_trail_geometry'):
                self.pending_trail_geometry=PendingTrailGeometry()
            spec=config.before
            color=spec.automatic_styles.get(ctrl.buffer.track_id) or make_entity_style(window.id_rgb(ctrl.buffer.track_id),
                uniform=window.before_apply_color_all_check.isChecked(),near_rgb=window.color_tuple(window.before_start_color),
                far_rgb=window.color_tuple(window.before_end_color),far_hsv=window.trail_far_hsv_delta('before'))
            snapshot=window.trail_overlay_store.snapshot
            bounds=window.trail_overlay_store.mode_frame_bounds(snapshot,spec) if snapshot is not None else spec.extra_frame_bounds
            batches=self.pending_trail_geometry.batches(ctrl.buffer,spec,color,bounds,camera_motion=motion)
        elif not shader:
            self.paint_trail(None)
        editing = ctrl.armed or ctrl.panel.edit_template.isChecked() or (ctrl.busy and not ctrl.template_ready)
        row = None if editing else ctrl.buffer.rows.get(window.current_frame)
        trails = (window.trail_before_check.isChecked() and ctrl.panel.show_trail.isChecked())
        key = (ctrl.buffer.token, ctrl.buffer.version, window.current_frame, self.paths_key, trails, editing, shader,
               config.cache_key() if config else None, motion.key if motion is not None else None)
        if key == getattr(self, 'gl_packet_key', None):
            return self.gl_packet
        parts = list(getattr(self, 'gl_trail_parts', [])) if trails and not shader else []
        rects = np.empty((0, 4), np.float32)
        if row:
            x, y, w, h = (row[k] for k in ('x', 'y', 'w', 'h'))
            rects = np.array([[x-w/2, y-h/2, x+w/2, y+h/2]], np.float32)
            for indices in ([0,1,2,1], [2,1,2,3], [2,3,0,3], [0,3,0,1]):
                parts.append((rects[:, indices].copy(), (0, 200, 0, 255), 2., 1))
            parts.append((rects.copy(), (0, 200, 0, 255), 2., 0))
            parts.append((rects[:, [0, 3, 2, 1]].copy(), (0, 200, 0, 255), 2., 0))
        n = len(rects)
        xy = np.concatenate([p[0] for p in parts]) if parts else np.empty((0, 4))
        colors = np.concatenate([np.tile(p[1], (len(p[0]), 1)) for p in parts]) if parts else np.empty((0, 4))
        self.gl_packet = FrameOverlayPacket(frame_id=window.current_frame,
            generation=ctrl.buffer.version, revision=hash(key), image_size=(ctrl.session.width, ctrl.session.height),
            rects=rects, centers=(rects[:, :2]+rects[:, 2:])/2,
            colors=np.zeros((n,4), np.uint8),
            diagonal_colors=np.zeros((n,4), np.uint8), widths=np.full(n,2,np.float32),
            flags=np.zeros(n,np.uint16), track_ids=np.full(n,ctrl.buffer.track_id,np.int32),
            class_codes=np.zeros(n,np.uint8), uid_hashes=np.zeros(n,np.uint64), confidences=np.zeros(n,np.float32),
            trail_segments=np.asarray(xy,np.float32), trail_colors=np.asarray(colors,np.uint8),
            trail_widths=np.concatenate([np.full(len(p[0]),p[2],np.float32) for p in parts]) if parts else np.empty(0,np.float32),
            trail_styles=np.concatenate([np.full(len(p[0]),p[3],np.uint8) for p in parts]) if parts else np.empty(0,np.uint8),
            trail_screen_space=np.zeros(len(xy),np.uint8), shader_trails=batches,
            shader_trail_to_source=motion.matrix(window.current_frame) if batches and motion is not None else None)
        self.gl_packet_key = key
        return self.gl_packet

    def update_curve_geometry(self):
        preview=self.window.tracking_controller.curve_preview
        if preview is None:
            return
        matrix=self.source_transform()
        motion = self.window.trail_camera_motion()
        if motion is not None:
            matrix = matrix @ motion.matrix(self.window.current_frame)
        key=(id(preview),preview.revision,preview.mapping,matrix.tobytes(),
             motion.key if motion is not None else None,self.window.session.width,self.window.session.height)
        if getattr(self,'curve_paths_key',None)!=key:
            self.curve_transform = matrix
            self.curve_view_motion = motion
            frames=preview.edit_frames
            self.curve_frame_index={f:i for i,f in enumerate(frames)}
            xy = self.curve_display_positions(frames, preview.edit_positions())
            original_xy = self.curve_display_positions(frames, preview.original[preview.edit_indices])
            original, _ = _trajectory_path(np.column_stack((frames, original_xy)), matrix)
            path, self.curve_pick_segments = _trajectory_path(np.column_stack((frames, xy)), matrix, pick=True)
            self.curve_paths = [original, path]
            screen = _screen_points(xy, matrix)
            self.curve_dots = _polygon(screen)
            self.curve_screen_points=np.column_stack((frames,screen))
            self.curve_arrows = _trajectory_arrows(frames, screen)
            anchors = preview.edit_anchors
            self.curve_control_frames = np.asarray(list(anchors), dtype=int)
            controls = self.curve_display_positions(self.curve_control_frames,
                        np.array([a['point'] for a in anchors.values()]).reshape(-1, 2))
            self.curve_control_points = _screen_points(controls, matrix)
            self.curve_paths_key=key

    def curve_display_positions(self, frames, points):
        preview_motion = self.window.tracking_controller.curve_preview.camera_motion
        view_motion = self.curve_view_motion
        if preview_motion is view_motion:
            return points
        if preview_motion is not None:
            points = preview_motion.from_reference(frames, points)
        return view_motion.to_reference(frames, points) if view_motion is not None else points

    def curve_point(self, point, frame=None):
        frame = self.window.current_frame if frame is None else frame
        points = self.curve_display_positions([frame], [point])
        x, y = _screen_points(points, self.curve_transform)[0]
        return QPointF(float(x), float(y))

    def curve_position(self, source, frame=None):
        preview = self.window.tracking_controller.curve_preview
        if source is None or preview is None:
            return source
        current = self.window.current_frame
        target = current if frame is None else frame
        view_motion = self.window.trail_camera_motion()
        preview_motion = preview.camera_motion
        if view_motion is preview_motion:
            if preview_motion is None:
                return source
            point = preview_motion.to_reference([current], [source])[0]
        else:
            points = [source]
            if view_motion is not None and target != current:
                points = view_motion.from_reference([target], view_motion.to_reference([current], points))
            point = preview_motion.to_reference([target], points)[0] if preview_motion is not None else points[0]
        return tuple(point) if np.isfinite(point).all() else None

    def curve_control_hit(self, pos):
        preview = self.window.tracking_controller.curve_preview
        if preview is None or self.window.trajectory_panel.tool.currentText() != 'Edit':
            return None
        self.update_curve_geometry()
        selected = preview.selected
        anchor = preview.anchors.get(selected)
        if selected in self.curve_frame_index and anchor is not None:
            center = self.curve_point(anchor['point'], selected)
            if max(abs(pos.x()-center.x()), abs(pos.y()-center.y())) <= 5:
                return selected, 'point'
            if preview.mode != 'Polyline':
                handles = [(self.curve_point(anchor[part], selected), part) for part in ('incoming', 'outgoing')]
                distance, part = min((math.hypot(pos.x()-p.x(), pos.y()-p.y()), part) for p, part in handles)
                if distance <= 8:
                    return selected, part
        distance = np.sum((self.curve_control_points - (pos.x(), pos.y())) ** 2, axis=1)
        hits = np.flatnonzero((distance <= 8**2) & (self.curve_control_frames != selected))
        if len(hits):
            index = min(hits, key=lambda i: (distance[i], abs(self.curve_control_frames[i]-self.window.current_frame)))
            return int(self.curve_control_frames[index]), 'point'
        return None

    def paint_range_selection(self, painter):
        window = self.window
        scope = window.local_box_selection_scope()
        if not scope or not scope.get('over_time'):
            if getattr(self, 'range_selection_scope', None) is not None:
                self.range_selection_scope = None
                self.range_selection_points = self.range_selection_paths = {}
            return
        ctrl = window.tracking_controller
        edited_id = ctrl.buffer.track_id if ctrl.curve_preview is not None else None
        if scope['ids'] == {edited_id} and not scope['manual_keys']:
            return
        matrix = self.source_transform()
        transform = matrix.tobytes()
        if getattr(self, 'range_selection_scope', None) is not scope:
            df = window.session.working_df
            indexes = [window.session.uid_index[uid] for uid in scope['uids'] if uid in window.session.uid_index]
            rows = df.loc[indexes, ['track_id', 'frame', 'x', 'y']] if indexes else None
            points = {}
            if rows is not None:
                for tid, group in rows.groupby('track_id', sort=False):
                    points[int(tid)] = group.sort_values(['frame', 'x', 'y']).drop_duplicates('frame')[['frame', 'x', 'y']].to_numpy(float)
            manual = {}
            for key in scope['manual_keys']:
                point = window.manual_point_from_key(key)
                if point is not None:
                    manual.setdefault(key[0], {})[int(key[1])] = (point['x'], point['y'])
            points.update({name: np.array([(f, x, y) for f, (x, y) in sorted(track.items())], float)
                           for name, track in manual.items()})
            self.range_selection_points = points
            self.range_selection_scope = scope
            self.range_selection_transform = None
        if self.range_selection_transform != transform:
            self.range_selection_paths = {}
            for identity, points in self.range_selection_points.items():
                path, _ = _trajectory_path(points, matrix)
                arrows = _trajectory_arrows(points[:, 0], _screen_points(points[:, 1:], matrix))
                self.range_selection_paths[identity] = (path, arrows)
            self.range_selection_transform = transform
        for identity, (path, arrows) in self.range_selection_paths.items():
            if identity == edited_id:
                continue
            rgb = (255, 230, 0) if len(self.range_selection_paths) == 1 else (
                window.manual_name_rgb(identity) if isinstance(identity, str) else window.id_rgb(identity))
            color = QColor(*rgb)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(color, 2))
            painter.drawPath(path)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawPath(arrows)
        painter.setBrush(Qt.BrushStyle.NoBrush)

    def paint_curve(self, painter):
        preview=self.window.tracking_controller.curve_preview
        if preview is None:
            return
        self.update_curve_geometry()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for path,color in zip(self.curve_paths,(QColor(145,145,145,150),QColor(255,130,40))):
            painter.setPen(QPen(color,2));painter.drawPath(path)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255,130,40))
        painter.drawPath(self.curve_arrows)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255,130,40),2))
        if self.window.trajectory_panel.tool.currentText()=='Transform':
            tp=self.window.trajectory_panel
            pivot=self.curve_point((tp.center_x.value(),tp.center_y.value()))
            painter.setPen(QPen(QColor(100,210,255),1.5))
            painter.drawEllipse(pivot,6,6)
            painter.drawLine(pivot+QPoint(-10,0),pivot+QPoint(10,0))
            painter.drawLine(pivot+QPoint(0,-10),pivot+QPoint(0,10))
            return
        if self.draw_stroke:
            painter.setPen(QPen(QColor(100,220,255),2))
            trace = self.curve_display_positions([self.window.current_frame] * len(self.draw_stroke), self.draw_stroke)
            painter.drawPolyline(_polygon(_screen_points(trace, self.curve_transform)))
        if self.window.trajectory_panel.tool.currentText() != 'Edit':
            return
        painter.setBrush(QColor(30, 30, 30))
        for frame, (x, y) in zip(self.curve_control_frames, self.curve_control_points):
            if frame != preview.selected:
                painter.drawRect(QRectF(x-4, y-4, 8, 8))
        if preview.selected in self.curve_frame_index and (anchor := preview.anchors.get(preview.selected)) is not None:
            center = self.curve_point(anchor['point'], preview.selected)
            painter.setPen(QPen(QColor(255, 180, 80), 1))
            for part in (() if preview.mode == 'Polyline' else ('incoming', 'outgoing')):
                handle = self.curve_point(anchor[part], preview.selected)
                painter.drawLine(center, handle)
                painter.drawEllipse(handle, 4, 4)
            painter.setBrush(QColor(255, 130, 40))
            painter.drawRect(QRectF(center.x()-4, center.y()-4, 8, 8))
        painter.setBrush(Qt.BrushStyle.NoBrush)

    def paint_preview_markers(self, painter):
        ctrl=self.window.tracking_controller
        preview=ctrl.curve_preview
        if preview is None:
            return
        self.update_curve_geometry()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255,130,40),1.8))
        current = self.window.current_frame
        markers = [(current, False)]
        if self.preview_hover != current or self.preview_hover_part is not None:
            markers.append((self.preview_hover, True))
        else:
            markers[0] = (current, True)
        for frame, hovered in markers:
            if frame not in self.curve_frame_index:
                continue
            point=self.curve_dots[self.curve_frame_index[frame]]
            if hovered and self.preview_hover_part and frame in preview.anchors:
                point = self.curve_point(preview.anchors[frame][self.preview_hover_part], frame)
            painter.drawEllipse(point,6,6)
            if hovered:
                label=f"{preview.rows[frame].get('class','')} {ctrl.buffer.track_id} ({frame})".strip()
                x=min(point.x()+10,self.window.canvas.width()-painter.fontMetrics().horizontalAdvance(label)-4)
                y=max(painter.fontMetrics().height(),point.y()-9)
                painter.drawText(QPointF(max(2,x),y),label)


    def hit_handle(self, box, pos, source):
        from tracking.tracking_geometry import corners, rotate_offset
        for name, (x, y) in corners(box).items():
            point = self.point(x, y)
            if abs(pos.x() - point.x()) <= 9 and abs(pos.y() - point.y()) <= 9:
                return name
        if source is not None:
            x, y = rotate_offset(source[0] - box["x"], source[1] - box["y"], -box.get("rotation", 0.))
            if abs(x) <= box["w"] / 2 and abs(y) <= box["h"] / 2:
                return "move"
        return None

    def cancel_drag(self):
        if self.curve_drag is not None and self.window.tracking_controller.curve_preview is not None:
            self.window.tracking_controller.curve_preview.end_edit()
        self.curve_drag = None
        if self.drag is None:
            return
        ctrl = self.window.tracking_controller
        if self.drag["kind"] == "template":
            ctrl.template_box = self.drag["box"]
        else:
            ctrl.search_size, ctrl.search_offset, ctrl.fixed_search_center, ctrl._search_placement = self.drag["search_state"]
            ctrl.engine, ctrl.template_box, ctrl.failure = self.drag['template_state']
        self.drag = None
        self.window.canvas.update()

    def eventFilter(self, watched, event):
        if getattr(self.window,'_active_document_load',None) is not None:
            return False
        kind = event.type()
        if (kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape
                and isinstance(watched,QWidget) and watched.window() is self.window
                and self.window.cancel_ids_selection()):
            return True
        lab = getattr(getattr(self.window, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            if watched is self.window.canvas:
                if self.window.canvas.draw_mode:
                    return False
                if kind == QEvent.Type.MouseMove:
                    self.set_hover(self.nearest_trail_point(event.position().toPoint(), visible_only=True))
                elif kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                    return self.pick_trail(event.position().toPoint(), modifiers=event.modifiers())
            return False  # Main canvas handles selection and staged box edits.
        ctrl = getattr(self.window, 'tracking_controller', None)
        if ctrl is None:
            return False
        if kind == QEvent.Type.WindowDeactivate and watched is self.window:
            ctrl.stop_rapid_manual()
        if (kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease) and isinstance(watched, QWidget)
                and watched.window() in (self.window,self.window.canvas)):
            editor_focused = isinstance(QApplication.focusWidget(), (QLineEdit, QAbstractSpinBox, QComboBox))
            if not event.isAutoRepeat() and event.key() in (Qt.Key.Key_Control, Qt.Key.Key_Alt):
                if kind == QEvent.Type.KeyRelease:
                    ctrl.stop_rapid_manual()
                elif not editor_focused:
                    required = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
                    modifiers = event.modifiers() | (Qt.KeyboardModifier.ControlModifier if event.key() == Qt.Key.Key_Control else Qt.KeyboardModifier.AltModifier)
                    if modifiers & required == required and not modifiers & Qt.KeyboardModifier.ShiftModifier:
                        ctrl.start_rapid_manual()
        if (kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape and ctrl.panel.background.isChecked()
                and isinstance(watched,QWidget) and watched.window() is self.window):
            ctrl.panel.background.setChecked(False)
            return True
        if (kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease) and event.key() == Qt.Key.Key_Control
                and not event.isAutoRepeat() and isinstance(watched, QWidget)
                and watched.window() in (self.window, self.window.canvas)):
            if kind == QEvent.Type.KeyPress:
                self.pick_resume_timer.stop()
                if getattr(self, 'hover_source', 'trail') == 'trail':
                    self.set_hover(None)
            else:
                self.pick_resume_timer.start()
            return False
        if ctrl.alt_state is not None:
            if kind == QEvent.Type.KeyRelease and event.key() == Qt.Key.Key_Alt and not event.isAutoRepeat():
                ctrl.end_alt()
                return True
            if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                ctrl.end_alt(cancel=True)
                return True
            if kind == QEvent.Type.WindowDeactivate and watched is self.window:
                ctrl.end_alt(resume=False)
        if watched is not self.window.canvas:
            return False
        if ctrl.panel.background.isChecked() and self.window.canvas.draw_mode:
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.RightButton:
                ctrl.panel.background.setChecked(False)
                return True
            return False
        ctrl = self.window.tracking_controller
        track_page = self.window.command_mode_tabs.currentWidget() is ctrl.panel
        if kind in (QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.WindowDeactivate):
            ctrl.cursor = None
            self.draw_stroke = None
            self.set_hover(None)
            self.set_preview_hover(None)
            self.window.canvas.update()
            self.cancel_drag()
            if ctrl.held:
                ctrl.pause()
                ctrl.status(tr("Guided paused: pointer left the video."))
            return False
        if kind == QEvent.Type.MouseButtonDblClick and ctrl.curve_preview is not None and event.button() == Qt.MouseButton.LeftButton:
            if self.window.trajectory_panel.tool.currentText() != 'Draw':
                pos = event.position().toPoint()
                control = self.curve_control_hit(pos)
                frame = control[0] if control else self.preview_hit(pos)
                if frame is not None:
                    self.window.seek_frame(frame)
            return True
        if kind not in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            return False
        if kind == QEvent.Type.MouseButtonPress:
            ctrl.flush_preview()
        pos = event.position().toPoint()
        allow_outside = (ctrl.curve_preview is not None
                         or (ctrl.camera_anchor is None and self.tracking_input_active()
                             and self.window.canvas.rect().contains(pos)))
        source = self.source_point(pos, allow_outside=allow_outside)
        ctrl.cursor = source
        if ctrl.camera_anchor is not None and self.window.camera_page_active() and not ctrl.manual_active:
            return False
        if kind == QEvent.Type.MouseMove:
            if self.draw_stroke is not None:
                if self.draw_frame != self.window.current_frame:
                    self.draw_stroke = None
                elif pos != self.draw_pos and (point := self.curve_position(source)) is not None:
                    self.draw_stroke.append(point);self.draw_pos=pos
                self.window.canvas.update()
                return True
            if self.curve_drag is not None and ctrl.curve_preview is not None:
                current = self.curve_position(source, self.curve_drag[0])
                if current is not None:
                    if self.curve_drag[1]=='soft':
                        ctrl.curve_preview.move_soft(self.curve_drag[2],current)
                    else:
                        ctrl.curve_preview.move(*self.curve_drag, current)
                    self.window.canvas.update()
                return True
            if self.drag is not None:
                from tracking.tracking_geometry import drag_box
                current = self.source_point(pos, allow_outside=True)
                if current is not None:
                    box = drag_box(self.drag["box"], self.drag["handle"], self.drag["start"], current,
                        "XYWH", ctrl.session.width, ctrl.session.height)
                    if self.drag["kind"] == "template":
                        ctrl.template_box = box
                    else:
                        ctrl.set_search_box(box, template_center=self.drag['template_center'])
                    self.window.canvas.update()
                return True
            if source is None and ctrl.held:
                ctrl.pause()
            hover = self.nearest_trail_point(pos, modifiers=event.modifiers())
            self.set_hover(hover)
            control = self.curve_control_hit(pos)
            if control:
                self.set_preview_hover(*control)
            else:
                self.set_preview_hover(self.preview_hit(pos))
            if ctrl.armed or ctrl.held or ctrl.manual_active:
                self.window.canvas.update()
            return bool(ctrl.held)
        if (event.button() == Qt.MouseButton.RightButton and self.window.change_continuous_check.isChecked()
                and self.window.apply_change_btn.isChecked()):
            return False  # The canvas confirm signal submits Continuous, regardless of visible page.
        if event.button() == Qt.MouseButton.RightButton and ctrl.buffer is not None:
            if kind == QEvent.Type.MouseButtonPress:
                ctrl.finish()
            return True
        if event.button() != Qt.MouseButton.LeftButton or self.window.picking_marker_key:
            return False
        if hasattr(event, 'modifiers') and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            return self.tracking_input_active()
        if self.window.change_continuous_check.isChecked() and self.window.apply_change_btn.isChecked():
            return False
        if ctrl.curve_preview is None and not (ctrl.manual_active or ctrl.running or ctrl.armed or
                ctrl.panel.edit_template.isChecked() or ctrl.panel.edit_search.isChecked() or
                ctrl.panel.mark_offset.isChecked() or event.modifiers() & Qt.KeyboardModifier.AltModifier):
            window,canvas=self.window,self.window.canvas
            # Default trail picking must not take clicks from an explicit native edit tool.
            if (canvas.draw_mode or window.scale_edit_active or window.active_change_keys() or
                    any(getattr(window,name,False) for name in ('picking_avoid_color','setting_camera_motion_anchor','id_pick_mode')) or
                    (window.camera_page_active() and window.selected_camera_anchor_index is not None) or
                    canvas._active_handle or canvas._active_camera_anchor_index is not None or canvas._active_scale_point is not None or
                    canvas.hit_pending_handle(pos) is not None or canvas.hit_camera_anchor_marker(pos) is not None or canvas.hit_scale_point_marker(pos) is not None):
                return False
        if kind == QEvent.Type.MouseButtonRelease:
            if self.draw_stroke is not None:
                stroke,self.draw_stroke=self.draw_stroke,None
                if (point := self.curve_position(source)) is not None:
                    stroke.append(point)
                ctrl.draw_curve(stroke)
                self.window.canvas.update()
                return True
            if self.curve_drag is not None:
                if ctrl.curve_preview is not None:
                    ctrl.curve_preview.end_edit()
                    self.window.update_tracking_controls()
                self.curve_drag = None
                return True
            if ctrl.buffer is None:
                return False
            if self.drag is not None:
                drag, self.drag = self.drag, None
                if drag["kind"] == "template":
                    ctrl.set_keyframe(ctrl.template_box, search_center=drag['search_center'])
                else:
                    ctrl.status(tr("Search region updated."))
                return True
            if ctrl.held and not ctrl.guided_keyboard:
                ctrl.pause()
                ctrl.status(tr("Guided paused. Hold again to continue."))
            return True
        if ctrl.curve_preview is not None:
            preview = ctrl.curve_preview
            tp=self.window.trajectory_panel
            if tp.tool.currentText()=='Draw':
                if (point := self.curve_position(source)) is not None:
                    ctrl.curve_worker.cancel();ctrl.curve_busy=False
                    self.draw_stroke=[point];self.draw_pos=pos;self.draw_frame=self.window.current_frame
                return True
            if tp.tool.currentText()=='Transform':
                if tp.pick_center.isChecked() and (point := self.curve_position(source)) is not None:
                    tp.center_x.setValue(point[0]);tp.center_y.setValue(point[1]);tp.pick_center.setChecked(False)
                return True
            if tp.tool.currentText()!='Edit':
                return True
            control = self.curve_control_hit(pos)
            frame, part = control if control else (self.preview_hit(pos), 'point')
            if frame is None:
                return True
            reference = None
            if part == 'point' and tp.soft_move.isChecked():
                try:
                    reference = preview.soft_reference(frame, tp.soft_radius.value(), self.curve_position(source, frame))
                except ValueError as exc:
                    ctrl.status(str(exc))
                    return True
            self.window._trajectory_smooth_timer.stop()
            ctrl.curve_worker.cancel()
            ctrl.curve_busy = False
            preview.begin_edit()
            if reference is not None:
                self.curve_drag = (frame, 'soft', reference)
                preview.selected = frame
            else:
                if not control:
                    preview.add_anchor(frame)
                self.curve_drag = (frame, part)
                preview.selected = frame
            self.window.update_tracking_controls()
            self.window.canvas.update()
            return True
        modifiers = event.modifiers()
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            return False
        if source is not None and modifiers & Qt.KeyboardModifier.AltModifier:
            if modifiers & Qt.KeyboardModifier.ShiftModifier:
                self.window.select_tracking_template()
                if ctrl.armed:
                    ctrl.set_keyframe(ctrl.box(*source, *ctrl.template_size))
            else:
                if ctrl.camera_anchor is not None:
                    ctrl.pause()
                    ctrl.status(tr("Camera target active: use Correct for this anchor, or Finish/Cancel before Alt+click object tracking."))
                else:
                    self.window.sync_tracking_selection()
                    ctrl.alt_point(*source)
            return True
        if source is not None and ctrl.panel.mark_offset.isChecked():
            ctrl.set_mark_offset(*source)
            return True
        edit_active = ctrl.panel.edit_template.isChecked() or ctrl.panel.edit_search.isChecked()
        if not self.tracking_input_active() and ctrl.panel.pick_trail.isChecked() and (not ctrl.manual_active and not ctrl.running and not ctrl.armed and not edit_active):
            if self.pick_trail(pos, modifiers=modifiers):
                return True
        if ctrl.buffer is None:
            return False
        if not track_page and not ctrl.manual_active:
            return self.tracking_input_active()
        if source is None or ctrl.busy:
            return True
        if ctrl.armed:
            ctrl.set_keyframe(ctrl.box(*source, *ctrl.template_size))
        elif ctrl.manual_active:
            ctrl.manual_point(*source)
        elif ctrl.failure is not None and not edit_active and not ctrl.running:
            ctrl.quick_correct(*source)
        elif ctrl.panel.guided.isChecked() and ctrl.template_ready:
            # Explicit box-adjust mode takes precedence; turn it off to guide.
            if not ctrl.panel.edit_template.isChecked() and not ctrl.panel.edit_search.isChecked():
                if not ctrl.running:
                    ctrl.held = True
                    ctrl.start_auto()
                return True
            self.begin_drag(pos, source)
        elif not ctrl.running:
            self.begin_drag(pos, source)
        return True

    def begin_drag(self, pos, source):
        ctrl = self.window.tracking_controller
        if ctrl.panel.edit_search.isChecked():
            kind = "search"
        elif ctrl.panel.edit_template.isChecked():
            kind = "template"
        else:
            return
        template, search = ctrl.region_boxes()
        box = template if kind == 'template' else search
        if box is None:
            return
        handle = self.hit_handle(box, pos, source)
        if handle is None:
            return
        ctrl.pause()
        self.drag = dict(kind=kind, box=dict(box), start=source, handle=handle,
            search_state=(ctrl.search_size, ctrl.search_offset, ctrl.fixed_search_center, ctrl._search_placement),
            template_center=(template['x'], template['y']),
            search_center=(search['x'], search['y']),
            template_state=(ctrl.engine, ctrl.template_box, copy.deepcopy(ctrl.failure)))
        if kind == 'template':
            ctrl.template_box = dict(box)
        self.window.schedule_tracking_overlay_refresh()

    def paint_box(self, painter, box, *, handles=False):
        from tracking.tracking_geometry import corners
        points = [self.point(x, y) for x, y in corners(box).values()]
        painter.drawPolygon(QPolygon(points))
        if handles:
            for point in points:
                painter.drawRect(point.x() - 4, point.y() - 4, 8, 8)

    def paint(self, painter):
        ctrl = self.window.tracking_controller
        painter.save()
        try:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if (ctrl.background_box and self.window.command_mode_tabs.currentWidget() is ctrl.panel
                    and ctrl.panel.subtabs.currentIndex() == 2):
                painter.setPen(QPen(QColor(190,110,245),1,Qt.PenStyle.DashLine))
                self.paint_box(painter,ctrl.background_box)
            self.paint_range_selection(painter)
            if ctrl.buffer is None:
                return
            canvas = self.window.canvas
            gl_drawn = False
            if ctrl.camera_anchor is None and canvas.gl_overlay_enabled and 'wav' not in self.window.display_control_text(self.window.before_style_edit).lower():
                gl_drawn = canvas.render_gl_overlay(painter, tracking_packet=self.track_packet())
            if not gl_drawn and ctrl.camera_anchor is None:
                self.paint_trail(painter)
            self.paint_curve(painter)
            row = ctrl.buffer.rows.get(self.window.current_frame)
            editing_template = ctrl.armed or ctrl.panel.edit_template.isChecked() or (ctrl.busy and not ctrl.template_ready)
            if row and not editing_template and not gl_drawn:
                painter.setPen(QPen(QColor(0, 200, 0), 2, Qt.PenStyle.DashLine))
                self.paint_box(painter, row)
                painter.setPen(QPen(QColor(0, 200, 0), 2))
                painter.drawLine(self.point(row['x']-row['w']/2, row['y']-row['h']/2),
                                 self.point(row['x']+row['w']/2, row['y']+row['h']/2))
                painter.drawLine(self.point(row['x']-row['w']/2, row['y']+row['h']/2),
                                 self.point(row['x']+row['w']/2, row['y']-row['h']/2))
            if ctrl.manual_active and ctrl.cursor and not editing_template:
                painter.setPen(QPen(QColor(0, 200, 0), 2, Qt.PenStyle.DashLine))
                self.paint_box(painter, ctrl.box(*ctrl.cursor, *ctrl.manual_box_size()))
            failed_pose = ctrl.failure is not None and ctrl.failure['frame']==self.window.current_frame
            pose = (ctrl._preview_pose if ctrl._run_frame is not None and ctrl._preview_pose is not None
                    and ctrl._preview_pose[0] == self.window.current_frame else None)
            current_pose = (failed_pose or pose is not None or ctrl._seed_preview_frame == self.window.current_frame
                            or (ctrl.engine is not None and ctrl.engine.predictor.frame == self.window.current_frame))
            if current_pose or editing_template or ctrl.panel.edit_search.isChecked():
                template, search = pose[1:] if pose is not None else ctrl.region_boxes()
                if template:
                    painter.setPen(QPen(QColor(0, 255, 220), 2))
                    # A coincident mark/template uses one outline.
                    if (not row or editing_template or template.get('rotation')
                            or any(abs(row[k]-template[k]) > .01 for k in ('x', 'y', 'w', 'h'))):
                        self.paint_box(painter, template, handles=ctrl.panel.edit_template.isChecked() and not ctrl.running)
                if search:
                    painter.setPen(QPen(QColor(255, 215, 0), 1, Qt.PenStyle.DashLine))
                    self.paint_box(painter, search, handles=ctrl.panel.edit_search.isChecked() and not ctrl.running)
                if failed_pose and (candidate := ctrl.failure.get('match')) is not None:
                    point = self.point(candidate.x, candidate.y)
                    painter.setPen(QPen(QColor(255, 145, 35), 1.5))
                    painter.drawLine(point + QPoint(-5, 0), point + QPoint(5, 0))
                    painter.drawLine(point + QPoint(0, -5), point + QPoint(0, 5))
        finally:
            if self.hover_point is not None and (self.window.pick_progress_check.isChecked() if getattr(self, 'hover_source', 'trail') == 'progress' else ctrl.panel.pick_trail.isChecked()):
                track_id, frame, x, y = self.hover_point
                ring, text_color = self.hover_colors()
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(ring, 1.5))
                point = self.point(*self.trail_position(frame, x, y))
                painter.drawEllipse(point, 5, 5)
                painter.setPen(text_color)
                label = getattr(self, 'hover_label', f"{int(track_id)} ({int(frame)})")
                x_label = min(point.x()+9, self.window.canvas.width()-painter.fontMetrics().horizontalAdvance(label)-4)
                y_label = max(painter.fontMetrics().height(), point.y()-8)
                painter.drawText(QPoint(max(2,x_label),y_label), label)
                if hasattr(self.window, '_trajectory_marker'):
                    marker = self.window._trajectory_marker
                    if marker.color != text_color:
                        marker.color = text_color
                        marker.update()
            self.paint_preview_markers(painter)
            painter.restore()
