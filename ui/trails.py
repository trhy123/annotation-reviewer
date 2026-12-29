from __future__ import annotations
from app.i18n import tr
from rendering.trail_styles import segment_offsets, shared_frame_bounds, trail_fade_distance
from PySide6.QtGui import QColor
from bisect import bisect_left
from bisect import bisect_right
from collections import deque
from core.reviewer_core import parse_frame_ranges
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from rendering.reviewer_render import track_color
from dataclasses import replace
from rendering.trail_overlay_store import TrailOverlayStore, patch_entity_positions
from typing import Any
import math
import numpy as np
import pandas as pd
import time


class TrailsMixin:
    def trail_camera_motion(self, *, include_inactive=False):
        review = getattr(self, '_display_geometry_review', None)
        if review is not None and review.get('motion') is not None:
            return review['motion'] if self.camera_enabled_for_display() else None
        if (not hasattr(self, 'camera_motion_enable_check') or not (include_inactive or self.camera_motion_enable_check.isChecked())
                or not (self.camera_motion_keyframes or self.camera_motion_by_frame)):
            return None
        from core.camera_geometry import FLOAT_CAMERA, TrailCameraMotion

        key = self.camera_interpolator_signature()
        if not self.camera_motion_keyframes:
            key += (id(self.camera_motion_by_frame), len(self.camera_motion_by_frame))
        cached = getattr(self, '_trail_camera_motion', None)
        if cached is None or cached.key != key:
            if self.camera_motion_keyframes:
                self.compile_camera_motion_interpolator()
            self._trail_camera_motion = cached = TrailCameraMotion(
                key, self._camera_anchor_samples_cache if self.camera_motion_keyframes else (),
                self.camera_motion_by_frame if not self.camera_motion_keyframes else {},
                self.camera_motion_threshold(), self.camera_motion_model_name(),
                getattr(self, "_camera_fit_bounds", None), floating=self.camera_geometry_version() == FLOAT_CAMERA,
                review=self.camera_review_options(), reference_frame=self.camera_geometry_reference_frame())
        return cached

    def reference_trail_points(self, points):
        motion = self.trail_camera_motion()
        return points if motion is None else motion.reference_points(points)

    def trail_updates_in_reference(self, updates):
        points = [(frame, *pos) for frame, pos in updates.items() if pos is not None]
        return dict.fromkeys(updates) | {frame: (x, y) for frame, x, y in self.reference_trail_points(points)}

    def trails_in_current_frame(self, trails, frame_id):
        motion = self.trail_camera_motion()
        if not trails or motion is None:
            return trails
        from core.camera_geometry import transform_trail_polylines

        return transform_trail_polylines(trails, motion.matrix(frame_id))

    def update_continuous_trails(self, before, after, *, manual_frames=()):
        """Patch staged centers in retained and raster trails without a global rebuild."""
        key = (id(self.session), self._annotation_revision)
        if getattr(self, '_continuous_trail_key', None) != key:
            self._continuous_trail_key = key
            self._continuous_trail_updates = {'auto': {}, 'manual': {}}
        changes = {'auto': {}, 'manual': {}}
        def centers(rows):
            rows = self.pose_trail_rows(rows)
            return {(int(r['track_id']), int(r['frame'])): (float(r['x']),float(r['y']))
                    for r in rows.to_dict('records') if safe_int(r.get('analysis_keep'),1) == 1}
        old, new = centers(before['rows']), centers(after['rows'])
        for (track,frame) in old.keys() | new.keys():
            if old.get((track,frame)) != new.get((track,frame)):
                changes['auto'].setdefault(track,{})[frame] = new.get((track,frame))
        names = self._continuous_change_manual_names if before['manual'] or after['manual'] else ()
        for frame in manual_frames:
            for point in self.manual_points_by_frame.get(int(frame), ()):
                name = str(point.get('manual_track_name',point.get('name','')))
                if name in names:
                    changes['manual'].setdefault(name,{})[int(frame)] = (float(point['x']),float(point['y']))
        if not any(changes.values()):
            return
        for kind in changes:
            for entity, points in changes[kind].items():
                self._continuous_trail_updates[kind].setdefault(entity,{}).update(points)
        snapshot = self.trail_overlay_store.snapshot
        if snapshot is not None:
            self.trail_overlay_store.install_snapshot(self.patch_continuous_trail_snapshot(snapshot,changes))
        self.cancel_vector_trail_prefetch()
        self.patch_continuous_vector_trails(changes)
        self._vector_trails_frame_cache_key = self._preview_trail_layer_cache_key = None
        self._vector_trails_lru_cache.clear()
        self.cancel_idle_layer_cache(clear_memory=True)
        self.overlay_data_store.invalidate('trail')
        self.overlay_packet_generation = self.overlay_scheduler.next_generation(discard_pending=True)
        self.tracking_input.pick_key = None
        self.tracking_input.set_hover(None)
        self.canvas.update()

    def pose_trail_rows(self, rows):
        reference = getattr(getattr(self,'pose_panel',None),'reference',None)
        if not reference or 'pose_json' not in rows:
            return rows
        from core.pose import decode, point
        poses = [decode(value) for value in rows.pose_json]
        if not any(poses):
            return rows
        result = rows.copy()
        result[['x','y']] = [point(p,reference) or (float('nan'),float('nan')) for p in poses]
        return result.dropna(subset=['x','y'])

    def continuous_trail_points(self, kind, entity):
        if kind == 'auto':
            rows = self.pose_trail_rows(self.session.track_rows(int(entity),kept_only=True))
            points = rows[['frame', 'x', 'y']].dropna().to_numpy(float)
            gap = 1
        else:
            rows = self.manual_track_rows(str(entity))
            points = rows[['manual_frame_aligned', 'x', 'y']].dropna().to_numpy(float)
            gap = self.inferred_trail_gap([tuple(p) for p in points])
        return np.asarray(self.reference_trail_points(points), dtype=float).reshape(-1, 3), gap

    def patch_continuous_trail_snapshot(self, snapshot, changes=None):
        if changes is None:
            if getattr(self,'_continuous_trail_key',None) != (id(self.session),self._annotation_revision):
                return snapshot
            changes = self._continuous_trail_updates
        motion = self.trail_camera_motion()
        if snapshot.camera_key != (motion.key if motion is not None else None):
            return snapshot
        maps = dict(auto=dict(snapshot.automatic),manual=dict(snapshot.manual))
        for kind in changes:
            for key, updates in changes[kind].items():
                updates = self.trail_updates_in_reference(updates)
                entity = maps[kind].get(key)
                patched = patch_entity_positions(entity,updates) if entity is not None else None
                if patched is None:
                    points,gap = self.continuous_trail_points(kind,key)
                    patched = (TrailOverlayStore._compile_entity(key,points[:,0],points[:,1],points[:,2],max_gap_frames=gap)
                               if len(points) else None)
                if patched is not None:
                    maps[kind][key] = patched
                else:
                    maps[kind].pop(key,None)
        return replace(snapshot,automatic=maps['auto'],manual=maps['manual'],
                       cache_bytes=sum(e.cache_bytes for values in maps.values() for e in values.values()))

    def patch_continuous_vector_trails(self, changes):
        cache = self._vector_trail_points_cache
        motion = self.trail_camera_motion()
        if (not cache or self._vector_trail_points_cache_key is None
                or self._vector_trail_points_cache_key[-1] != (motion.key if motion is not None else None)):
            return
        for kind in changes:
            for key, updates in changes[kind].items():
                updates = self.trail_updates_in_reference(updates)
                points = cache[kind+'_points'].get(key)
                if points is None:
                    continue
                structural = any(value is None or (index := bisect_left(points,(frame,))) == len(points)
                                 or points[index][0] != frame for frame,value in updates.items())
                if structural:
                    values,gap = self.continuous_trail_points(kind,key)
                    points = sorted(tuple(p) for p in values)
                    groups,smooth,frames = self.smoothed_trail_group_cache(points,max_gap_frames=gap)
                    if kind == 'manual': cache['manual_gaps'][key] = gap
                    cache[kind+'_points'][key] = points
                    for name,value in (('groups',groups),('smoothed_groups',smooth),('smoothed_frames',frames)):
                        cache[kind+'_'+name][key] = value
                    cache[kind+'_segment_tables'][key] = self.trail_segment_table_from_smoothed_groups(smooth)
                    continue
                for frame,xy in updates.items():
                    points[bisect_left(points,(frame,))] = (frame,*xy)
                groups = cache[kind+'_groups'][key]
                smooth_groups = cache[kind+'_smoothed_groups'][key]
                smooth_index = 0
                table = cache[kind+'_segment_tables'][key]
                for group in groups:
                    if len(group) < 2:
                        for frame,xy in updates.items():
                            if group and frame == group[0][0]: group[0] = (frame,*xy)
                        continue
                    smooth = smooth_groups[smooth_index]
                    smooth_index += 1
                    affected = set()
                    for frame,xy in updates.items():
                        index = bisect_left(group,(frame,))
                        if index < len(group) and group[index][0] == frame:
                            group[index] = (frame,*xy)
                            affected.update(range(max(0,index-2),min(len(group)-1,index+2)))
                    indexes = sorted(affected)
                    for part in np.split(indexes,np.flatnonzero(np.diff(indexes)!=1)+1) if indexes else ():
                        first,last = int(part[0]),int(part[-1])+1
                        local = self.smooth_trail_points(group[max(0,first-1):min(len(group),last+2)])
                        start,end = group[first][0],group[last][0]
                        a,b = bisect_left(local,(start,)),bisect_left(local,(end,))
                        values = local[a:b+1]
                        a,b = bisect_left(smooth,(start,)),bisect_left(smooth,(end,))
                        smooth[a:b+1] = values
                        a,b = np.searchsorted(table['f1'],(start,end))
                        for field,array in (('x1',[p[1] for p in values[:-1]]),('y1',[p[2] for p in values[:-1]]),
                                            ('x2',[p[1] for p in values[1:]]),('y2',[p[2] for p in values[1:]])):
                            table[field][a:b] = array
                table['offsets'] = segment_offsets(np.column_stack(tuple(table[k] for k in ('x1','y1','x2','y2'))))
        new_key = self.vector_trail_points_key()
        if self._vector_trail_points_cache_key[:2] == new_key[:2]:
            self._vector_trail_points_cache_key = new_key

    def color_tuple(self, color: QColor) -> tuple[int, int, int]:
        return int(color.red()), int(color.green()), int(color.blue())

    def trail_far_hsv_delta(self, mode: str) -> tuple[int, int]:
        if mode == "before":
            s_text = self.before_far_hsv_s_edit.text() if hasattr(self, "before_far_hsv_s_edit") else ""
            v_text = self.before_far_hsv_v_edit.text() if hasattr(self, "before_far_hsv_v_edit") else ""
        else:
            s_text = self.after_far_hsv_s_edit.text() if hasattr(self, "after_far_hsv_s_edit") else ""
            v_text = self.after_far_hsv_v_edit.text() if hasattr(self, "after_far_hsv_v_edit") else ""
        return int(safe_int(s_text, 0) or 0), int(safe_int(v_text, 0) or 0)

    def rgb_with_hsv_offset(self, rgb: tuple[int, int, int], sat_delta: int, val_delta: int) -> tuple[int, int, int]:
        color = QColor(int(rgb[0]), int(rgb[1]), int(rgb[2]))
        h, s, v, _a = color.getHsv()
        if h < 0:
            h = 0
        s = max(0, min(255, int(s) + int(sat_delta)))
        v = max(0, min(255, int(v) + int(val_delta)))
        out = QColor.fromHsv(int(h), int(s), int(v))
        return int(out.red()), int(out.green()), int(out.blue())

    def trail_endpoint_rgbs(self, base_rgb: tuple[int, int, int], mode: str) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
        apply_all = self.before_apply_color_all_check.isChecked() if mode == "before" else self.after_apply_color_all_check.isChecked()
        if apply_all:
            near = self.color_tuple(self.before_start_color if mode == "before" else self.after_start_color)
            far = self.color_tuple(self.before_end_color if mode == "before" else self.after_end_color)
            return near, far
        sat_delta, val_delta = self.trail_far_hsv_delta(mode)
        near = tuple(int(v) for v in base_rgb)
        far = self.rgb_with_hsv_offset(near, sat_delta, val_delta)
        return near, far

    def trail_ids_for_mode(self, mode: str) -> set[int]:
        pinned = self.persistent_before_trail_ids if mode == "before" else self.persistent_after_trail_ids
        ids = {int(tid) for tid in (set(self.selected_track_ids) | set(pinned))}
        ctrl = getattr(self, "tracking_controller", None)
        if mode == "before" and ctrl is not None and ctrl.buffer is not None:
            # The transient Track preview combines original and pending points.
            # Suppress the old retained trail for this ID to avoid double drawing.
            ids.discard(ctrl.buffer.track_id)
        return ids

    def trail_manual_names_for_mode(self, mode: str) -> set[str]:
        pinned = self.persistent_before_trail_manual_names if mode == "before" else self.persistent_after_trail_manual_names
        return {str(name) for name in (set(self.selected_manual_names()) | set(pinned)) if str(name).strip()}

    def trail_span_frames(self, trail_ids: set[int]) -> tuple[int, int]:
        frames: list[int] = []
        for tid in trail_ids:
            frames.extend(self.session.track_frames(tid, kept_only=True))
        if not frames:
            return int(self.current_frame), int(self.current_frame)
        return int(min(frames)), int(max(frames))

    def id_rgb(self, tid: int) -> tuple[int, int, int]:
        if int(tid) in self.id_color_overrides:
            return self.id_color_overrides[int(tid)]
        bgr = track_color(tid)
        return int(bgr[2]), int(bgr[1]), int(bgr[0])

    def manual_name_rgb(self, name: str) -> tuple[int, int, int]:
        key = str(name).strip()
        if key in self.manual_id_color_overrides:
            return self.manual_id_color_overrides[key]
        return self.generated_manual_id_color(key, [])

    def all_manual_id_colors(self) -> dict[str, tuple[int, int, int]]:
        names = set(self.manual_track_name_set())
        names.update(str(name) for name in self.manual_id_color_overrides)
        return {str(name): self.manual_name_rgb(str(name)) for name in sorted(names) if str(name).strip()}

    def trail_frame_limit(self, mode: str) -> int | None:
        all_check = self.before_trail_frames_all_check if mode == "before" else self.after_trail_frames_all_check
        if all_check.isChecked():
            return None
        spin = self.before_trail_frames_spin if mode == "before" else self.after_trail_frames_spin
        return max(1, int(spin.value()))

    def trail_far_at(self, mode: str) -> int | None:
        edit = getattr(self, mode+'_trail_far_at_edit', None)
        value = safe_int(edit.text(), None) if edit is not None else None
        return value if value is not None and value > 0 else None

    def pending_trail_frame_bounds(self):
        ctrl = getattr(self, 'tracking_controller', None)
        if ctrl is None or ctrl.buffer is None or not ctrl.panel.show_trail.isChecked():
            return None
        ranges = self.trail_ranges_intersection('before', list(ctrl.buffer.visible_intervals.ranges))
        ranges = [(a,b) for a,b in ranges if a < b]
        return (min(a for a,b in ranges), max(b for a,b in ranges)) if ranges else None

    def trail_shared_fade_distance(self, mode, frame_id):
        spec = getattr(self.current_trail_render_config(), mode)
        snapshot = self.trail_overlay_store.snapshot
        bounds = (TrailOverlayStore.mode_frame_bounds(snapshot, spec) if snapshot is not None else
                  self.vector_trail_frame_bounds(mode, self.vector_trail_points_cache(), self.selected_binding_trail_scope()))
        return trail_fade_distance(frame_id, mode, bounds, spec.frame_limit, spec.far_at)

    def vector_trail_frame_bounds(self, mode, point_cache, binding_scope):
        sources = []
        pending = self.pending_trail_frame_bounds() if mode == 'before' else None
        if pending is not None:
            sources.append(([pending[0]], [pending[1]], None))
        for tables, keys, kind in ((point_cache.get('auto_segment_tables', {}), self.trail_ids_for_mode(mode), 'auto_ids'),
                                   (point_cache.get('manual_segment_tables', {}), self.trail_manual_names_for_mode(mode), 'manual_names')):
            for key in keys:
                table = tables.get(key)
                if not table:
                    continue
                ranges = list(binding_scope['ranges']) if binding_scope and key in binding_scope[kind] else None
                ranges = self.trail_ranges_intersection(mode, ranges)
                sources.append((table['f1'], table['f2'], ranges))
        return shared_frame_bounds(sources)

    def trail_allowed_frame_ranges(self, mode: str) -> tuple[tuple[int, int], ...]:
        edit = getattr(self, mode+'_trail_range_edit', None)
        text = edit.text().strip() if edit is not None else ''
        cache = getattr(self, '_trail_range_cache', {})
        if mode in cache and cache[mode][0] == text:
            return cache[mode][1]
        try:
            ranges = tuple(parse_frame_ranges(text, min_frame=1, max_frame=2**31-1)) if text else ()
        except ValueError:
            ranges = ((0, 0),)  # An incomplete range must never expose the whole trail.
        cache[mode] = (text, ranges)
        self._trail_range_cache = cache
        return ranges

    def trail_ranges_intersection(self, mode, binding_ranges):
        ranges = self.trail_allowed_frame_ranges(mode)
        if not ranges:
            return binding_ranges
        if binding_ranges is None:
            return list(ranges)
        return [(max(a,c), min(b,d)) for a,b in ranges for c,d in binding_ranges if max(a,c) <= min(b,d)]

    def active_trail_ids(self) -> set[int]:
        return self.trail_ids_for_mode("before") | self.trail_ids_for_mode("after")

    def smooth_trail_points(self, points: list[tuple[int, float, float]]) -> list[tuple[float, float, float]]:
        points = sorted(points, key=lambda item: item[0])
        if len(points) < 3:
            return [(float(f), float(x), float(y)) for f, x, y in points]
        smoothed: list[tuple[float, float, float]] = []
        for idx in range(len(points) - 1):
            p0 = points[max(0, idx - 1)]
            p1 = points[idx]
            p2 = points[idx + 1]
            p3 = points[min(len(points) - 1, idx + 2)]
            steps = max(3, min(10, int(abs(p2[0] - p1[0]))))
            for step in range(steps):
                t = step / float(steps)
                t2 = t * t
                t3 = t2 * t
                f = float(p1[0]) + (float(p2[0]) - float(p1[0])) * t
                x = 0.5 * (
                    2 * p1[1]
                    + (-p0[1] + p2[1]) * t
                    + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                    + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3
                )
                y = 0.5 * (
                    2 * p1[2]
                    + (-p0[2] + p2[2]) * t
                    + (2 * p0[2] - 5 * p1[2] + 4 * p2[2] - p3[2]) * t2
                    + (-p0[2] + 3 * p1[2] - 3 * p2[2] + p3[2]) * t3
                )
                smoothed.append((f, x, y))
        smoothed.append((float(points[-1][0]), float(points[-1][1]), float(points[-1][2])))
        return smoothed

    def smoothed_trail_group_cache(
        self,
        points: list[tuple[int, float, float]],
        *,
        max_gap_frames: int = 1,
    ) -> tuple[list[list[tuple[int, float, float]]], list[list[tuple[float, float, float]]], list[list[float]]]:
        raw_groups = self.contiguous_trail_groups(points, max_gap_frames=max_gap_frames)
        smoothed_groups: list[list[tuple[float, float, float]]] = []
        frame_groups: list[list[float]] = []
        for group in raw_groups:
            if len(group) < 2:
                continue
            smoothed = self.smooth_trail_points(group)
            if len(smoothed) < 2:
                continue
            smoothed_groups.append(smoothed)
            frame_groups.append([float(point[0]) for point in smoothed])
        return raw_groups, smoothed_groups, frame_groups

    def trail_segment_table_from_smoothed_groups(
        self,
        smoothed_groups: list[list[tuple[float, float, float]]],
    ) -> dict[str, np.ndarray]:
        """Flatten smoothed trail groups into arrays for fast per-frame slicing."""
        f1: list[float] = []
        f2: list[float] = []
        x1: list[float] = []
        y1: list[float] = []
        x2: list[float] = []
        y2: list[float] = []
        for group in smoothed_groups:
            if len(group) < 2:
                continue
            for left, right in zip(group[:-1], group[1:]):
                f1.append(float(left[0]))
                x1.append(float(left[1]))
                y1.append(float(left[2]))
                f2.append(float(right[0]))
                x2.append(float(right[1]))
                y2.append(float(right[2]))
        f1_array = np.asarray(f1, dtype=np.float32)
        f2_array = np.asarray(f2, dtype=np.float32)
        return {
            "f1": f1_array,
            "f2": f2_array,
            "x1": np.asarray(x1, dtype=np.float32),
            "y1": np.asarray(y1, dtype=np.float32),
            "x2": np.asarray(x2, dtype=np.float32),
            "y2": np.asarray(y2, dtype=np.float32),
            "near_before": np.maximum(f1_array, f2_array),
            "near_after": np.minimum(f1_array, f2_array),
            "segment_min": np.minimum(f1_array, f2_array),
            "segment_max": np.maximum(f1_array, f2_array),
            "offsets": segment_offsets(np.column_stack((x1,y1,x2,y2))),
        }

    def append_dynamic_trails_from_segment_table(
        self,
        trails: list[dict[str, Any]],
        table: dict[str, np.ndarray] | None,
        *,
        entity_key: Any,
        frame_id: int,
        mode: str,
        frame_limit: int | None,
        first_frame: int | None,
        last_frame: int | None,
        start_alpha: float,
        end_alpha: float,
        start_width: float,
        end_width: float,
        style: str,
        colors: tuple[tuple[int, int, int], tuple[int, int, int]],
        allowed_ranges: list[tuple[int, int]] | None = None,
        far_at: int | None = None,
    ) -> None:
        if not table or not len(table.get("f1", ())):
            return
        from types import SimpleNamespace
        from rendering.trail_shader import TrailShaderBatch
        from rendering.trail_ribbon import ribbons_from_shader_batches

        current = float(frame_id)
        f1, f2 = table["f1"], table["f2"]
        # Select only the visible temporal span before evaluating endpoints.
        lo, hi = (-np.inf, current) if mode == "before" else (current, np.inf)
        if frame_limit is not None and frame_limit > 0:
            if mode == "before": lo = current - frame_limit
            else: hi = current + frame_limit
        left = int(np.searchsorted(f2, lo, side="left"))
        right = int(np.searchsorted(f1, hi, side="right"))
        indexes = np.arange(left, right, dtype=np.intp)
        if allowed_ranges:
            keep = np.zeros(len(indexes), dtype=bool)
            for start, end in allowed_ranges:
                start, end = sorted((start, end))
                keep |= (np.minimum(f1[indexes], f2[indexes]) >= start) & (np.maximum(f1[indexes], f2[indexes]) <= end)
            indexes = indexes[keep]
        if not len(indexes):
            return
        data = np.column_stack(tuple(table[key][indexes] for key in ("x1", "y1", "x2", "y2", "f1", "f2", "offsets")))
        spec = SimpleNamespace(simple=False, frame_limit=frame_limit, far_at=far_at,
            near_alpha=start_alpha, far_alpha=end_alpha, near_width=start_width,
            far_width=end_width, line_style=style)
        color = SimpleNamespace(near_rgb=colors[0], far_rgb=colors[1])
        batch = TrailShaderBatch((entity_key, mode), data, spec, color,
            frame_id if first_frame is None else first_frame,
            frame_id if last_frame is None else last_frame, mode, (entity_key, mode))
        for ribbon in ribbons_from_shader_batches((batch,), frame_id):
            for xy, c0, c1, widths, ages, offset, phase_length in zip(ribbon.segments, ribbon.rgba0,
                    ribbon.rgba1, ribbon.widths, ribbon.ages, ribbon.offsets, ribbon.phase_lengths):
                trails.append({"track_id": entity_key, "trail_mode": mode,
                    "points": [tuple(map(float, xy[:2])), tuple(map(float, xy[2:]))],
                    "dotted": mode == "after", "style": style, "offset": float(offset),
                    "phase_lengths": (float(phase_length),),
                    "alpha": float(c0[3]) * 255., "alpha_end": float(c1[3]) * 255.,
                    "thickness": float(widths[0]), "thickness_end": float(widths[1]),
                    "color": tuple(map(float, c0[:3] * 255.)),
                    "color_end": tuple(map(float, c1[:3] * 255.)),
                    "ages": tuple(map(float, ages))})

    def selected_binding_trail_scope(self) -> dict[str, Any] | None:
        """Return the Binding-row-owned trail range without affecting other selection sources."""
        if not hasattr(self, "manual_binding_table") or not self.manual_binding_table.selectionModel().selectedRows():
            return None
        segments = self.selected_binding_segments()
        if not segments:
            return None
        auto_ids = {
            int(auto_id)
            for auto_id in (safe_int(segment.get("matched_auto_id"), None) for segment in segments)
            if auto_id is not None
        }
        manual_names = {
            str(segment.get("manual_track_name", "")).strip()
            for segment in segments
            if str(segment.get("manual_track_name", "")).strip()
        }
        text = self.match_bind_range_edit.text().strip() if hasattr(self, "match_bind_range_edit") else ""
        try:
            ranges = parse_frame_ranges(
                text,
                min_frame=int(self.session.min_frame or 1),
                max_frame=int(self.session.max_frame or max(1, self.current_frame)),
                default_start=int(self.current_frame),
                default_end=int(self.current_frame),
            )
        except ValueError:
            ranges = [(int(self.current_frame), int(self.current_frame))]
        normalized = [tuple(sorted((int(start), int(end)))) for start, end in ranges]
        return {
            "auto_ids": auto_ids,
            "manual_names": manual_names,
            "ranges": normalized,
            "signature": (
                tuple(sorted(auto_ids)),
                tuple(sorted(manual_names)),
                tuple(normalized),
            ),
        }

    @staticmethod
    def trail_group_slices_for_ranges(
        group: list[tuple[int | float, float, float]],
        allowed_ranges: list[tuple[int, int]] | None,
    ) -> list[list[tuple[int | float, float, float]]]:
        if allowed_ranges is None:
            return [group]
        slices: list[list[tuple[int | float, float, float]]] = []
        for start, end in allowed_ranges:
            start_i, end_i = sorted((int(start), int(end)))
            clipped = [point for point in group if start_i <= float(point[0]) <= end_i]
            if len(clipped) >= 2:
                slices.append(clipped)
        return slices

    def slice_smoothed_trail_group(
        self,
        smoothed: list[tuple[float, float, float]],
        frames: list[float],
        frame_id: int,
        mode: str,
        frame_limit: int | None,
    ) -> list[tuple[float, float, float]]:
        if len(smoothed) < 2:
            return []
        current = float(frame_id)
        if mode == "before":
            left_value = -math.inf if frame_limit is None else current - float(frame_limit)
            start = 0 if not math.isfinite(left_value) else bisect_left(frames, left_value)
            stop = bisect_right(frames, current)
        else:
            right_value = math.inf if frame_limit is None else current + float(frame_limit)
            start = bisect_left(frames, current)
            stop = len(frames) if not math.isfinite(right_value) else bisect_right(frames, right_value)
        if stop - start < 2:
            return []
        return smoothed[start:stop]

    def inferred_trail_gap(self, points: list[tuple[int, float, float]]) -> int:
        frames = sorted({safe_int(point[0], None) for point in points})
        frames = [int(frame) for frame in frames if frame is not None]
        if len(frames) < 2:
            return 1
        diffs = [right - left for left, right in zip(frames[:-1], frames[1:]) if right > left]
        if not diffs:
            return 1
        normal_gap = float(np.median(np.asarray(diffs, dtype=np.float32)))
        if not math.isfinite(normal_gap) or normal_gap <= 1:
            return 1
        return max(1, int(math.ceil(normal_gap * 1.75)))

    def contiguous_trail_groups(self, points: list[tuple[int, float, float]], *, max_gap_frames: int = 1) -> list[list[tuple[int, float, float]]]:
        out: list[list[tuple[int, float, float]]] = []
        current: list[tuple[int, float, float]] = []
        last_frame: int | None = None
        for frame, x, y in sorted(points, key=lambda item: item[0]):
            if last_frame is not None and int(frame) - int(last_frame) > max(1, int(max_gap_frames)) and current:
                out.append(current)
                current = []
            current.append((int(frame), float(x), float(y)))
            last_frame = int(frame)
        if current:
            out.append(current)
        return out

    def manual_trail_points_for_name(self, name: str) -> list[tuple[int, float, float]]:
        rows = self.manual_track_rows(str(name))
        if rows.empty:
            return []
        frames = pd.to_numeric(rows.get("manual_frame_aligned"), errors="coerce")
        xs = pd.to_numeric(rows.get("x"), errors="coerce")
        ys = pd.to_numeric(rows.get("y"), errors="coerce")
        return [
            (int(round(f)), float(x), float(y))
            for f, x, y in zip(frames.tolist(), xs.tolist(), ys.tolist())
            if math.isfinite(safe_float(f)) and math.isfinite(safe_float(x)) and math.isfinite(safe_float(y))
        ]

    def vector_trail_points_key(self):
        all_ids = self.trail_ids_for_mode("before") | self.trail_ids_for_mode("after")
        all_manual_names = self.trail_manual_names_for_mode("before") | self.trail_manual_names_for_mode("after")
        alignment = self.current_manual_alignment()
        motion = self.trail_camera_motion()
        return (
            tuple(sorted(int(tid) for tid in all_ids)),
            tuple(sorted(str(name) for name in all_manual_names)),
            getattr(getattr(self,'pose_panel',None),'reference',None),
            id(self.session.working_df),
            int(len(self.session.working_df)),
            int(len(getattr(self.session, "commands", []))),
            int(len(getattr(self.session, "redo_commands", []))),
            id(self.manual_bundle),
            int(alignment.frame_shift),
            round(float(alignment.dx_px), 3),
            round(float(alignment.dy_px), 3),
            int(len(self.manual_undo_stack)),
            int(len(self.manual_redo_stack)),
            motion.key if motion is not None else None,
        )

    def vector_trail_points_cache(self) -> dict[str, Any]:
        all_ids = self.trail_ids_for_mode('before') | self.trail_ids_for_mode('after')
        all_manual_names = self.trail_manual_names_for_mode('before') | self.trail_manual_names_for_mode('after')
        key = self.vector_trail_points_key()
        if self._vector_trail_points_cache_key == key:
            return self._vector_trail_points_cache
        auto_points: dict[int, list[tuple[int, float, float]]] = {}
        auto_groups: dict[int, list[list[tuple[int, float, float]]]] = {}
        auto_smoothed_groups: dict[int, list[list[tuple[float, float, float]]]] = {}
        auto_smoothed_frames: dict[int, list[list[float]]] = {}
        auto_segment_tables: dict[int, dict[str, np.ndarray]] = {}
        for tid in sorted(all_ids):
            rows = self.pose_trail_rows(self.session.track_rows(tid, kept_only=True))
            if rows.empty:
                auto_points[int(tid)] = []
                auto_groups[int(tid)] = []
                auto_smoothed_groups[int(tid)] = []
                auto_smoothed_frames[int(tid)] = []
                auto_segment_tables[int(tid)] = self.trail_segment_table_from_smoothed_groups([])
                continue
            frames = pd.to_numeric(rows.get("frame"), errors="coerce")
            xs = pd.to_numeric(rows.get("x"), errors="coerce")
            ys = pd.to_numeric(rows.get("y"), errors="coerce")
            points = [
                (int(round(f)), float(x), float(y))
                for f, x, y in zip(frames.tolist(), xs.tolist(), ys.tolist())
                if math.isfinite(safe_float(f)) and math.isfinite(safe_float(x)) and math.isfinite(safe_float(y))
            ]
            auto_points[int(tid)] = sorted(self.reference_trail_points(points), key=lambda item: item[0])
            groups, smoothed_groups, smoothed_frames = self.smoothed_trail_group_cache(auto_points[int(tid)])
            auto_groups[int(tid)] = groups
            auto_smoothed_groups[int(tid)] = smoothed_groups
            auto_smoothed_frames[int(tid)] = smoothed_frames
            auto_segment_tables[int(tid)] = self.trail_segment_table_from_smoothed_groups(smoothed_groups)
        manual_points: dict[str, list[tuple[int, float, float]]] = {}
        manual_gaps: dict[str, int] = {}
        manual_groups: dict[str, list[list[tuple[int, float, float]]]] = {}
        manual_smoothed_groups: dict[str, list[list[tuple[float, float, float]]]] = {}
        manual_smoothed_frames: dict[str, list[list[float]]] = {}
        manual_segment_tables: dict[str, dict[str, np.ndarray]] = {}
        if all_manual_names:
            manual_rows_all = self.manual_track_rows()
            for name in sorted(str(value) for value in all_manual_names):
                rows = manual_rows_all
                if not rows.empty and "manual_track_name" in rows.columns:
                    rows = rows[rows["manual_track_name"].astype(str).eq(str(name))]
                if rows.empty:
                    manual_points[str(name)] = []
                    manual_gaps[str(name)] = 1
                    manual_groups[str(name)] = []
                    manual_smoothed_groups[str(name)] = []
                    manual_smoothed_frames[str(name)] = []
                    manual_segment_tables[str(name)] = self.trail_segment_table_from_smoothed_groups([])
                    continue
                frames = pd.to_numeric(rows.get("manual_frame_aligned"), errors="coerce")
                xs = pd.to_numeric(rows.get("x"), errors="coerce")
                ys = pd.to_numeric(rows.get("y"), errors="coerce")
                points = [
                    (int(round(f)), float(x), float(y))
                    for f, x, y in zip(frames.tolist(), xs.tolist(), ys.tolist())
                    if math.isfinite(safe_float(f)) and math.isfinite(safe_float(x)) and math.isfinite(safe_float(y))
                ]
                points = sorted(self.reference_trail_points(points), key=lambda item: item[0])
                manual_points[str(name)] = points
                manual_gaps[str(name)] = self.inferred_trail_gap(points)
                groups, smoothed_groups, smoothed_frames = self.smoothed_trail_group_cache(
                    points,
                    max_gap_frames=manual_gaps[str(name)],
                )
                manual_groups[str(name)] = groups
                manual_smoothed_groups[str(name)] = smoothed_groups
                manual_smoothed_frames[str(name)] = smoothed_frames
                manual_segment_tables[str(name)] = self.trail_segment_table_from_smoothed_groups(smoothed_groups)
        self._vector_trail_points_cache_key = key
        self._vector_trail_points_cache = {
            "auto_points": auto_points,
            "auto_groups": auto_groups,
            "auto_smoothed_groups": auto_smoothed_groups,
            "auto_smoothed_frames": auto_smoothed_frames,
            "auto_segment_tables": auto_segment_tables,
            "manual_points": manual_points,
            "manual_gaps": manual_gaps,
            "manual_groups": manual_groups,
            "manual_smoothed_groups": manual_smoothed_groups,
            "manual_smoothed_frames": manual_smoothed_frames,
            "manual_segment_tables": manual_segment_tables,
        }
        if hasattr(self, "_vector_trails_lru_cache"):
            if hasattr(self, "cancel_vector_trail_prefetch"):
                self.cancel_vector_trail_prefetch()
            self._vector_trails_lru_cache.clear()
        return self._vector_trail_points_cache

    def vector_trail_style_signature(self) -> tuple[Any, ...]:
        return (
            int(self.trail_before_check.isChecked()),
            int(self.trail_after_check.isChecked()),
            int(self.before_trail_simple_check.isChecked()),
            int(self.after_trail_simple_check.isChecked()),
            int(self.before_trail_frames_all_check.isChecked()),
            int(self.after_trail_frames_all_check.isChecked()),
            self.before_trail_frames_spin.value(),
            self.after_trail_frames_spin.value(),
            self.trail_far_at('before'),
            self.trail_far_at('after'),
            self.before_start_alpha_spin.value(),
            self.before_end_alpha_spin.value(),
            self.after_start_alpha_spin.value(),
            self.after_end_alpha_spin.value(),
            self.before_start_width_spin.value(),
            self.before_end_width_spin.value(),
            self.after_start_width_spin.value(),
            self.after_end_width_spin.value(),
            self.display_control_text(self.before_style_edit).strip().lower(),
            self.display_control_text(self.after_style_edit).strip().lower(),
            int(self.before_apply_color_all_check.isChecked()),
            int(self.after_apply_color_all_check.isChecked()),
            self.color_tuple(self.before_start_color),
            self.color_tuple(self.before_end_color),
            self.color_tuple(self.after_start_color),
            self.color_tuple(self.after_end_color),
            self.trail_allowed_frame_ranges('before'),
            self.trail_allowed_frame_ranges('after'),
            self.trail_far_hsv_delta("before"),
            self.trail_far_hsv_delta("after"),
            tuple(sorted((int(k), tuple(v)) for k, v in self.id_color_overrides.items())),
            tuple(sorted((str(k), tuple(v)) for k, v in self.manual_id_color_overrides.items())),
        )

    def cancel_vector_trail_prefetch(self) -> None:
        self._vector_trail_prefetch_generation += 1
        self._vector_trail_prefetch_queue.clear()
        if hasattr(self, "trail_prefetch_timer"):
            self.trail_prefetch_timer.stop()

    def schedule_vector_trail_prefetch(self, frame_id: int) -> None:
        if not hasattr(self, "trail_prefetch_timer"):
            return
        if not (hasattr(self, "overlay_prefetch_frames_spin") and (self.trail_before_check.isChecked() or self.trail_after_check.isChecked())):
            self.cancel_vector_trail_prefetch()
            return
        prefetch_count = max(0, min(512, int(self.overlay_prefetch_frames_spin.value())))
        if prefetch_count <= 0:
            self.cancel_vector_trail_prefetch()
            return
        if self.session.max_frame <= 1:
            self.cancel_vector_trail_prefetch()
            return
        reverse = bool(self.reverse_playback_active()) if hasattr(self, "reverse_playback_active") else False
        step = -1 if reverse else 1
        start = int(frame_id) + step
        frames: list[int] = []
        for offset in range(prefetch_count):
            candidate = start + offset * step
            if candidate < 1 or candidate > int(self.session.max_frame):
                break
            frames.append(int(candidate))
        if not frames:
            self.cancel_vector_trail_prefetch()
            return
        self._vector_trail_prefetch_generation += 1
        self._vector_trail_prefetch_queue = deque(frames)
        self.trail_prefetch_timer.start()

    def process_vector_trail_prefetch(self) -> None:
        if not self._vector_trail_prefetch_queue:
            self.trail_prefetch_timer.stop()
            return
        generation = int(self._vector_trail_prefetch_generation)
        batch_budget = max(1, min(32, int(self.overlay_preview_batch_spin.value()) if hasattr(self, "overlay_preview_batch_spin") else 1))
        time_budget_s = 0.008 if self.timer.isActive() else 0.020
        started = time.perf_counter()
        processed = 0
        while self._vector_trail_prefetch_queue and processed < batch_budget and (time.perf_counter() - started) < time_budget_s:
            if generation != int(self._vector_trail_prefetch_generation):
                return
            frame_id = int(self._vector_trail_prefetch_queue.popleft())
            try:
                self.build_reference_vector_trails(frame_id)
            except Exception as exc:
                self._vector_trail_prefetch_queue.clear()
                self.trail_prefetch_timer.stop()
                self.statusBar().showMessage(tr('Trail prefetch stopped: {v0}', v0=(exc)), 6000)
                return
            processed += 1
        if not self._vector_trail_prefetch_queue:
            self.trail_prefetch_timer.stop()

    def build_vector_trails(self, frame_id: int) -> list[dict[str, Any]]:
        return self.trails_in_current_frame(self.build_reference_vector_trails(frame_id), frame_id)

    def build_reference_vector_trails(self, frame_id: int) -> list[dict[str, Any]]:
        if not (self.trail_before_check.isChecked() or self.trail_after_check.isChecked()):
            self._vector_trails_frame_cache_key = None
            self._vector_trails_frame_cache = []
            return []
        point_cache = self.vector_trail_points_cache()
        active_simple_flags: list[bool] = []
        if self.trail_before_check.isChecked() and (self.trail_ids_for_mode("before") or self.trail_manual_names_for_mode("before")):
            active_simple_flags.append(bool(self.before_trail_simple_check.isChecked()))
        if self.trail_after_check.isChecked() and (self.trail_ids_for_mode("after") or self.trail_manual_names_for_mode("after")):
            active_simple_flags.append(bool(self.after_trail_simple_check.isChecked()))
        frame_cache_id = "simple-static" if active_simple_flags and all(active_simple_flags) else int(frame_id)
        binding_scope = self.selected_binding_trail_scope()
        cache_key = (
            frame_cache_id,
            self._vector_trail_points_cache_key,
            self.vector_trail_style_signature(),
            binding_scope.get("signature") if binding_scope else None,
        )
        if self._vector_trails_frame_cache_key == cache_key:
            return self._vector_trails_frame_cache
        if hasattr(self, "_vector_trails_lru_cache") and cache_key in self._vector_trails_lru_cache:
            cached = self._vector_trails_lru_cache.pop(cache_key)
            self._vector_trails_lru_cache[cache_key] = cached
            self._vector_trails_frame_cache_key = cache_key
            self._vector_trails_frame_cache = cached
            return cached
        trails: list[dict[str, Any]] = []
        auto_points_by_id = point_cache.get("auto_points", {})
        auto_groups_by_id = point_cache.get("auto_groups", {})
        auto_smoothed_groups_by_id = point_cache.get("auto_smoothed_groups", {})
        auto_smoothed_frames_by_id = point_cache.get("auto_smoothed_frames", {})
        auto_segment_tables_by_id = point_cache.get("auto_segment_tables", {})
        manual_points_by_name = point_cache.get("manual_points", {})
        manual_gap_by_name = point_cache.get("manual_gaps", {})
        manual_groups_by_name = point_cache.get("manual_groups", {})
        manual_smoothed_groups_by_name = point_cache.get("manual_smoothed_groups", {})
        manual_smoothed_frames_by_name = point_cache.get("manual_smoothed_frames", {})
        manual_segment_tables_by_name = point_cache.get("manual_segment_tables", {})
        for mode, enabled in [("before", self.trail_before_check.isChecked()), ("after", self.trail_after_check.isChecked())]:
            if not enabled:
                continue
            trail_ids = self.trail_ids_for_mode(mode)
            manual_names = self.trail_manual_names_for_mode(mode)
            bounds = self.vector_trail_frame_bounds(mode, point_cache, binding_scope) or (frame_id, frame_id)
            start_alpha = self.before_start_alpha_spin.value() if mode == "before" else self.after_start_alpha_spin.value()
            end_alpha = self.before_end_alpha_spin.value() if mode == "before" else self.after_end_alpha_spin.value()
            start_width = self.before_start_width_spin.value() if mode == "before" else self.after_start_width_spin.value()
            end_width = self.before_end_width_spin.value() if mode == "before" else self.after_end_width_spin.value()
            style = self.display_control_text(self.before_style_edit if mode == "before" else self.after_style_edit).strip().lower()
            frame_limit = self.trail_frame_limit(mode)
            simple = self.before_trail_simple_check.isChecked() if mode == "before" else self.after_trail_simple_check.isChecked()
            for tid in sorted(trail_ids):
                points = list(auto_points_by_id.get(int(tid), []))
                if len(points) < 2:
                    continue
                allowed_ranges = (
                    list(binding_scope["ranges"])
                    if binding_scope and int(tid) in binding_scope["auto_ids"]
                    else None
                )
                allowed_ranges = self.trail_ranges_intersection(mode, allowed_ranges)
                if allowed_ranges == []:
                    continue
                if simple:
                    color = self.color_tuple(self.before_start_color if mode == "before" else self.after_start_color) if (
                        self.before_apply_color_all_check.isChecked() if mode == "before" else self.after_apply_color_all_check.isChecked()
                    ) else self.id_rgb(int(tid))
                    for group in auto_groups_by_id.get(int(tid), []):
                        for clipped_group in self.trail_group_slices_for_ranges(group, allowed_ranges):
                            if len(clipped_group) >= 2 and float(start_width) > 0:
                                trails.append(
                                    {
                                        "track_id": tid,
                                        "points": [(x, y) for _f, x, y in clipped_group],
                                        "trail_mode": mode,
                                        "point_frames": [f for f, _x, _y in clipped_group],
                                        "current_frame": clipped_group[-1][0],
                                        "dotted": mode == "after",
                                        "style": style,
                                        "alpha": int(start_alpha),
                                        "thickness": float(start_width),
                                        "color": color,
                                    }
                                )
                    continue
                self.append_dynamic_trails_from_segment_table(
                    trails,
                    auto_segment_tables_by_id.get(int(tid)),
                    entity_key=tid,
                    frame_id=frame_id,
                    mode=mode,
                    frame_limit=frame_limit,
                    first_frame=bounds[0],
                    last_frame=bounds[1],
                    far_at=self.trail_far_at(mode),
                    start_alpha=float(start_alpha),
                    end_alpha=float(end_alpha),
                    start_width=float(start_width),
                    end_width=float(end_width),
                    style=style,
                    colors=self.trail_endpoint_rgbs(self.id_rgb(tid), mode),
                    allowed_ranges=allowed_ranges,
                )
            for name in sorted(manual_names):
                points = list(manual_points_by_name.get(str(name), []))
                if len(points) < 2:
                    continue
                manual_gap = int(manual_gap_by_name.get(str(name), 1) or 1)
                allowed_ranges = (
                    list(binding_scope["ranges"])
                    if binding_scope and str(name) in binding_scope["manual_names"]
                    else None
                )
                allowed_ranges = self.trail_ranges_intersection(mode, allowed_ranges)
                if allowed_ranges == []:
                    continue
                if simple:
                    color = self.color_tuple(self.before_start_color if mode == "before" else self.after_start_color) if (
                        self.before_apply_color_all_check.isChecked() if mode == "before" else self.after_apply_color_all_check.isChecked()
                    ) else self.manual_name_rgb(name)
                    for group in manual_groups_by_name.get(str(name), []):
                        for clipped_group in self.trail_group_slices_for_ranges(group, allowed_ranges):
                            if len(clipped_group) >= 2 and float(start_width) > 0:
                                trails.append(
                                    {
                                        "track_id": str(name),
                                        "points": [(x, y) for _f, x, y in clipped_group],
                                        "trail_mode": mode,
                                        "point_frames": [f for f, _x, _y in clipped_group],
                                        "current_frame": clipped_group[-1][0],
                                        "dotted": mode == "after",
                                        "style": style,
                                        "alpha": int(start_alpha),
                                        "thickness": float(start_width),
                                        "color": color,
                                    }
                                )
                    continue
                self.append_dynamic_trails_from_segment_table(
                    trails,
                    manual_segment_tables_by_name.get(str(name)),
                    entity_key=str(name),
                    frame_id=frame_id,
                    mode=mode,
                    frame_limit=frame_limit,
                    first_frame=bounds[0],
                    last_frame=bounds[1],
                    far_at=self.trail_far_at(mode),
                    start_alpha=float(start_alpha),
                    end_alpha=float(end_alpha),
                    start_width=float(start_width),
                    end_width=float(end_width),
                    style=style,
                    colors=self.trail_endpoint_rgbs(self.manual_name_rgb(name), mode),
                    allowed_ranges=allowed_ranges,
                )
        self._vector_trails_frame_cache_key = cache_key
        self._vector_trails_frame_cache = trails
        if hasattr(self, "_vector_trails_lru_cache"):
            self._vector_trails_lru_cache[cache_key] = trails
            cache_limit = max(
                8,
                min(
                    256,
                    int(self.overlay_prefetch_frames_spin.value()) if hasattr(self, "overlay_prefetch_frames_spin") else 0,
                ),
            )
            while len(self._vector_trails_lru_cache) > cache_limit:
                self._vector_trails_lru_cache.popitem(last=False)
        return trails

    def export_trail_options(self) -> dict[str, Any] | None:
        self.persistent_trail_ids = set(self.persistent_before_trail_ids) | set(self.persistent_after_trail_ids)
        before_ids = self.trail_ids_for_mode("before") if self.trail_before_check.isChecked() else set()
        after_ids = self.trail_ids_for_mode("after") if self.trail_after_check.isChecked() else set()
        before_manual_names = self.trail_manual_names_for_mode("before") if self.trail_before_check.isChecked() else set()
        after_manual_names = self.trail_manual_names_for_mode("after") if self.trail_after_check.isChecked() else set()
        active_trail_ids = set(before_ids) | set(after_ids)
        active_manual_names = set(before_manual_names) | set(after_manual_names)
        trails_enabled = bool((active_trail_ids or active_manual_names) and (self.trail_before_check.isChecked() or self.trail_after_check.isChecked()))
        if not trails_enabled and not self.id_color_overrides:
            return None
        gpu_overlay = self.gpu_overlay_enabled_strict(prompt=True)
        if gpu_overlay:
            dynamic_modes = []
            if self.trail_before_check.isChecked() and not self.before_trail_simple_check.isChecked():
                dynamic_modes.append("Trail before")
            if self.trail_after_check.isChecked() and not self.after_trail_simple_check.isChecked():
                dynamic_modes.append("Trail after")
            if dynamic_modes:
                raster_mode = "CUDA trail rasterization" if (
                    hasattr(self, "gpu_trail_raster_check") and self.gpu_trail_raster_check.isChecked()
                ) else "CPU trail rasterization plus GPU blending"
                self.statusBar().showMessage(
                    tr('GPU overlay export uses {v0} for ', v0=(raster_mode)) + tr(", ".join(dynamic_modes)) + tr("."),
                    7000,
                )
        return {
            "track_ids": set(int(tid) for tid in active_trail_ids),
            "camera_motion": self.trail_camera_motion() if trails_enabled else None,
            "show_before": trails_enabled and self.trail_before_check.isChecked(),
            "show_after": trails_enabled and self.trail_after_check.isChecked(),
            "before_ids": set(int(tid) for tid in before_ids),
            "after_ids": set(int(tid) for tid in after_ids),
            "manual_before_names": set(str(name) for name in before_manual_names),
            "manual_after_names": set(str(name) for name in after_manual_names),
            "manual_trail_points": {
                str(name): self.manual_trail_points_for_name(str(name))
                for name in sorted(active_manual_names)
            },
            "manual_colors": {
                str(name): self.manual_name_rgb(str(name))
                for name in sorted(active_manual_names)
            },
            "before": {
                "far_at": self.trail_far_at('before'),
                "frame_ranges": self.trail_allowed_frame_ranges('before'),
                "style": self.display_control_text(self.before_style_edit).strip().lower(),
                "simple": self.before_trail_simple_check.isChecked(),
                "gradient_colors": True,
                "uniform_colors": self.before_apply_color_all_check.isChecked(),
                "start_color": self.color_tuple(self.before_start_color),
                "end_color": self.color_tuple(self.before_end_color),
                "start_alpha": self.before_start_alpha_spin.value(),
                "end_alpha": self.before_end_alpha_spin.value(),
                "start_width": self.before_start_width_spin.value(),
                "end_width": self.before_end_width_spin.value(),
                "far_hsv_s": self.trail_far_hsv_delta("before")[0],
                "far_hsv_v": self.trail_far_hsv_delta("before")[1],
                "max_frame_distance": None if self.before_trail_frames_all_check.isChecked() else self.before_trail_frames_spin.value(),
            },
            "after": {
                "far_at": self.trail_far_at('after'),
                "frame_ranges": self.trail_allowed_frame_ranges('after'),
                "style": self.display_control_text(self.after_style_edit).strip().lower(),
                "simple": self.after_trail_simple_check.isChecked(),
                "gradient_colors": True,
                "uniform_colors": self.after_apply_color_all_check.isChecked(),
                "start_color": self.color_tuple(self.after_start_color),
                "end_color": self.color_tuple(self.after_end_color),
                "start_alpha": self.after_start_alpha_spin.value(),
                "end_alpha": self.after_end_alpha_spin.value(),
                "start_width": self.after_start_width_spin.value(),
                "end_width": self.after_end_width_spin.value(),
                "far_hsv_s": self.trail_far_hsv_delta("after")[0],
                "far_hsv_v": self.trail_far_hsv_delta("after")[1],
                "max_frame_distance": None if self.after_trail_frames_all_check.isChecked() else self.after_trail_frames_spin.value(),
            },
            "id_colors": dict(self.id_color_overrides),
            "manual_id_colors": self.all_manual_id_colors(),
            "gpu_overlay": gpu_overlay,
            "gpu_rasterize": bool(gpu_overlay and hasattr(self, "gpu_trail_raster_check") and self.gpu_trail_raster_check.isChecked()),
            "alpha_bucket_step": int(self.trail_alpha_bucket_spin.value()) if hasattr(self, "trail_alpha_bucket_spin") else 16,
            "color_bucket_step": int(self.trail_color_bucket_spin.value()) if hasattr(self, "trail_color_bucket_spin") else 16,
            "overlay_export_batch": int(self.overlay_export_batch_spin.value()) if hasattr(self, "overlay_export_batch_spin") else 24,
            "overlay_export_decode_queue": int(self.overlay_export_decode_queue_spin.value()) if hasattr(self, "overlay_export_decode_queue_spin") else 2,
            "overlay_packet_workers": int(self.overlay_packet_workers_spin.value()) if hasattr(self, "overlay_packet_workers_spin") else 0,
            "overlay_preview_batch": int(self.overlay_preview_batch_spin.value()) if hasattr(self, "overlay_preview_batch_spin") else 1,
            "overlay_prefetch_frames": int(self.overlay_prefetch_frames_spin.value()) if hasattr(self, "overlay_prefetch_frames_spin") else 0,
        }

    def export_axis_settings(self):
        return {
            "width": self.axis_width_spin.value(),
            "color": self.color_tuple(self.axis_color),
            "alpha": self.axis_alpha_spin.value(),
            "outline_width": self.axis_outline_width_spin.value(),
            "tick_len": self.axis_tick_len_spin.value(),
            "tick_min_spacing": self.axis_tick_min_spacing_spin.value(),
            "label_font_size": self.axis_label_font_spin.value(),
            "label_color": self.color_tuple(self.axis_label_color),
            "label_outline_width": self.axis_label_outline_spin.value(),
        }

    def export_display_options(self) -> dict[str, Any]:
        reference = self.marker_reference_point('origin')
        origin = reference[:2] if reference is not None else None
        origin_is_hive = reference is not None and reference == self.marker_reference_point('hive')
        scale_for_export = self.rectified_scale() or self.scale_with_annotation_area(self.current_committed_scale_calibration())
        metric_grid = self.export_metric_grid()
        metric_axes = None
        if self.axis_check.isChecked() and origin is not None:
            metric_axes = metric_grid or self.metric_overlay_scene(scale_for_export)
        backend = self.preview_overlay_backend()
        gpu_overlay = bool(backend != 'cpu' and hasattr(self, 'gpu_overlay_check') and self.gpu_overlay_check.isChecked())
        gpu_primitives = bool(
            gpu_overlay
            and hasattr(self, "gpu_geometry_check")
            and self.gpu_geometry_check.isChecked()
        )
        gpu_canvas_warp = bool(
            gpu_overlay
            and hasattr(self, "gpu_canvas_warp_check")
            and self.gpu_canvas_warp_check.isChecked()
        )
        return {
            "pose": self.pose_panel.export_options(),
            "roi_preview": self.region_panel.export_options() if getattr(self,"region_panel",None) else None,
            "metric_scale_bar": ((metric_grid or metric_axes or self.metric_overlay_scene(scale_for_export))
                                 if scale_for_export is not None else None),
            "show_ids": self.ids_check.isChecked(),
            "show_track_ends": self.track_ends_check.isChecked(),
            "show_confidence": self.confidence_check.isChecked(),
            "box_thickness": self.box_thickness_spin.value(),
            "marker_box_styles": self.marker_box_styles(),
            "class_colors": dict(self.class_colors),
            "marker_mode": "point" if self.point_shape_check.isChecked() else ("box" if self.box_shape_check.isChecked() else "none"),
            "point_size": self.point_size_spin.value(),
            "point_fill": self.point_fill_check.isChecked(),
            "point_fill_use_id": self.point_fill_use_id_check.isChecked(),
            "point_fill_color": self.color_tuple(self.point_fill_color),
            "point_fill_alpha": self.point_fill_alpha_spin.value(),
            "id_font_size": self.id_font_size_spin.value(),
            "id_font_weight": self.id_font_weight_spin.value(),
            "id_outline_width": self.id_outline_width_spin.value(),
            "id_outline_color": self.color_tuple(self.id_outline_color),
            "id_colors": dict(self.id_color_overrides),
            "manual_id_colors": self.all_manual_id_colors(),
            "show_axes": self.axis_check.isChecked(),
            "axis_origin": origin,
            "axis_origin_is_hive": origin_is_hive,
            "axis_settings": self.export_axis_settings(),
            "manual_points_by_frame": self.manual_points_by_frame,
            "camera_motion_by_frame": {
                int(frame): self.camera_motion_for_frame(int(frame))
                for frame in range(1, int(self.session.max_frame or 0) + 1)
            },
            "camera_markers_by_frame": {
                int(frame): self.camera_marker_for_frame(int(frame))
                for frame in (range(1, int(self.session.max_frame or 0) + 1) if self.camera_motion_keyframes else [])
            },
            "show_camera_hud": bool(hasattr(self, "camera_motion_enable_check") and self.camera_motion_enable_check.isChecked() and self.camera_motion_hud_check.isChecked()),
            "show_camera_markers": bool(hasattr(self, "camera_motion_enable_check") and self.camera_motion_enable_check.isChecked() and self.camera_motion_marker_check.isChecked()),
            "expanded_camera_canvas": self.camera_expanded_canvas_enabled(),
            "expanded_canvas_geometry": self.camera_canvas_geometry() if self.camera_expanded_canvas_enabled() else None,
            "overlay_export_backend": {'cpu': 'Qt raster', 'opengl': 'OpenGL'}.get(backend, 'Auto'),
            "hud": self.hud_settings(export=True),
            "metric_grid": metric_grid,
            "metric_axes": metric_axes,
            "frame_rect": self.export_selection.get('frame_rect'),
            "_retained_overlay_style": self.current_overlay_style(playing=False),
            "_retained_trail_config": self.current_trail_render_config(),
            "_retained_match_colors": self.packet_match_colors(),
            "gpu_overlay": gpu_overlay,
            "gpu_primitives": gpu_primitives,
            "gpu_canvas_warp": gpu_canvas_warp,
            "overlay_export_batch": int(self.overlay_export_batch_spin.value()) if hasattr(self, "overlay_export_batch_spin") else 24,
            "overlay_export_decode_queue": int(self.overlay_export_decode_queue_spin.value()) if hasattr(self, "overlay_export_decode_queue_spin") else 2,
            "overlay_preview_batch": int(self.overlay_preview_batch_spin.value()) if hasattr(self, "overlay_preview_batch_spin") else 1,
            "overlay_prefetch_frames": int(self.overlay_prefetch_frames_spin.value()) if hasattr(self, "overlay_prefetch_frames_spin") else 0,
            "info_events": self.compact_session_events(),
            "show_hud": True,
        }

    def export_metric_grid(self):
        calibration = self.rectified_scale() or self.scale_with_annotation_area(self.current_committed_scale_calibration())
        if calibration is None or not self.metric_grid_check.isChecked():
            return None
        return dict(self.metric_overlay_scene(calibration), style=self.metric_grid_style())
