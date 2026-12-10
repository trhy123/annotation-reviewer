from __future__ import annotations

import colorsys
import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from typing import Any, Hashable, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd
from rendering.trail_styles import segment_offsets


STYLE_SOLID = np.uint8(0)
STYLE_DASH = np.uint8(1)
STYLE_DOT = np.uint8(2)
STYLE_DASH_DOT = np.uint8(3)
STYLE_WAVE = np.uint8(4)


def _empty_f32(columns: int = 1) -> np.ndarray:
    shape = (0, columns) if columns > 1 else (0,)
    return np.empty(shape, dtype=np.float32)


def _empty_u8(columns: int = 1) -> np.ndarray:
    shape = (0, columns) if columns > 1 else (0,)
    return np.empty(shape, dtype=np.uint8)


def _style_code(value: str) -> np.uint8:
    normalized = str(value or "").strip().lower().replace("_", "-")
    if normalized in {"dash", "dashed"}:
        return STYLE_DASH
    if normalized in {"dot", "dotted"}:
        return STYLE_DOT
    if normalized in {"dash-dot", "dashdot", "dot-dash"}:
        return STYLE_DASH_DOT
    if normalized in {"wave", "wavy"}:
        return STYLE_WAVE
    return STYLE_SOLID


def _hsv_offset(
    rgb: tuple[int, int, int],
    saturation_delta: int,
    value_delta: int,
) -> tuple[int, int, int]:
    red, green, blue = (max(0, min(255, int(value))) / 255.0 for value in rgb)
    hue, saturation, value = colorsys.rgb_to_hsv(red, green, blue)
    saturation = max(0.0, min(1.0, saturation + int(saturation_delta) / 255.0))
    value = max(0.0, min(1.0, value + int(value_delta) / 255.0))
    out = colorsys.hsv_to_rgb(hue, saturation, value)
    return tuple(int(round(component * 255.0)) for component in out)


def _manual_point_value(point: Mapping[str, Any], *keys: str, default: Any = None) -> Any:
    for key in keys:
        value = point.get(key)
        if value is not None:
            return value
    return default


def _finite_float(value: Any) -> float | None:
    try:
        result = float(value)
    except Exception:
        return None
    return result if math.isfinite(result) else None


def _finite_int(value: Any) -> int | None:
    numeric = _finite_float(value)
    return None if numeric is None else int(round(numeric))


def _contiguous_groups(
    frames: np.ndarray,
    xs: np.ndarray,
    ys: np.ndarray,
    *,
    max_gap_frames: int,
) -> list[np.ndarray]:
    if frames.size == 0:
        return []
    order = np.argsort(frames, kind="stable")
    points = np.column_stack((frames[order], xs[order], ys[order])).astype(np.float32, copy=False)
    if len(points) <= 1:
        return [np.ascontiguousarray(points)]
    split_at = np.flatnonzero(np.diff(points[:, 0]) > max(1, int(max_gap_frames))) + 1
    return [
        np.ascontiguousarray(group, dtype=np.float32)
        for group in np.split(points, split_at)
        if len(group)
    ]


def _catmull_rom(group: np.ndarray) -> np.ndarray:
    if len(group) < 3:
        return np.ascontiguousarray(group, dtype=np.float32)
    chunks: list[np.ndarray] = []
    # Batch segments while bounding temporary arrays for very long tracks.
    for start in range(0, len(group) - 1, 16384):
        indexes = np.arange(start, min(start + 16384, len(group) - 1))
        p0 = group[np.maximum(0, indexes - 1)]
        p1 = group[indexes]
        p2 = group[indexes + 1]
        p3 = group[np.minimum(len(group) - 1, indexes + 2)]
        steps = np.clip(np.abs(p2[:, 0] - p1[:, 0]), 3, 10).astype(int)
        sample = np.arange(int(steps.max()), dtype=np.float32)[None, :]
        t = sample / steps[:, None].astype(np.float32)
        t2 = t * t
        t3 = t2 * t
        p0, p1, p2, p3 = (p[:, None, :] for p in (p0, p1, p2, p3))
        frame = p1[:, :, 0] + (p2[:, :, 0] - p1[:, :, 0]) * t
        x = 0.5 * (
            2.0 * p1[:, :, 1]
            + (-p0[:, :, 1] + p2[:, :, 1]) * t
            + (2.0 * p0[:, :, 1] - 5.0 * p1[:, :, 1] + 4.0 * p2[:, :, 1] - p3[:, :, 1]) * t2
            + (-p0[:, :, 1] + 3.0 * p1[:, :, 1] - 3.0 * p2[:, :, 1] + p3[:, :, 1]) * t3
        )
        y = 0.5 * (
            2.0 * p1[:, :, 2]
            + (-p0[:, :, 2] + p2[:, :, 2]) * t
            + (2.0 * p0[:, :, 2] - 5.0 * p1[:, :, 2] + 4.0 * p2[:, :, 2] - p3[:, :, 2]) * t2
            + (-p0[:, :, 2] + 3.0 * p1[:, :, 2] - 3.0 * p2[:, :, 2] + p3[:, :, 2]) * t3
        )
        chunks.append(np.stack((frame, x, y), axis=2)[sample < steps[:, None]])
    chunks.append(np.asarray(group[-1:], dtype=np.float32))
    return np.ascontiguousarray(np.concatenate(chunks, axis=0), dtype=np.float32)


def _segments_from_groups(groups: Sequence[np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    segment_chunks: list[np.ndarray] = []
    frame_chunks: list[np.ndarray] = []
    group_chunks: list[np.ndarray] = []
    for group_index, group in enumerate(groups):
        if len(group) < 2:
            continue
        segment_chunks.append(
            np.column_stack((group[:-1, 1], group[:-1, 2], group[1:, 1], group[1:, 2]))
        )
        frame_chunks.append(np.column_stack((group[:-1, 0], group[1:, 0])))
        group_chunks.append(np.full(len(group) - 1, group_index, dtype=np.int32))
    if not segment_chunks:
        return _empty_f32(4), _empty_f32(2), np.empty((0,), dtype=np.int32)
    return (
        np.ascontiguousarray(np.concatenate(segment_chunks, axis=0), dtype=np.float32),
        np.ascontiguousarray(np.concatenate(frame_chunks, axis=0), dtype=np.float32),
        np.ascontiguousarray(np.concatenate(group_chunks, axis=0), dtype=np.int32),
    )


def _manual_gap(frames: np.ndarray) -> int:
    unique = np.unique(frames.astype(np.int64, copy=False))
    if len(unique) < 2:
        return 1
    diffs = np.diff(unique)
    diffs = diffs[diffs > 0]
    if len(diffs) == 0:
        return 1
    normal = float(np.median(diffs.astype(np.float32)))
    return max(1, int(math.ceil(normal * 1.75))) if normal > 1.0 else 1


@dataclass(frozen=True, slots=True)
class TrailEntity:
    key: Hashable
    first_frame: int
    last_frame: int
    raw_segments: np.ndarray
    raw_segment_frames: np.ndarray
    raw_group_ids: np.ndarray
    raw_offsets: np.ndarray
    smooth_segments: np.ndarray
    smooth_segment_frames: np.ndarray
    smooth_group_ids: np.ndarray
    smooth_offsets: np.ndarray
    geometry_token: object = field(default_factory=object, repr=False, compare=False)

    @property
    def cache_bytes(self) -> int:
        return int(
            self.raw_segments.nbytes
            + self.raw_segment_frames.nbytes
            + self.raw_group_ids.nbytes
            + self.raw_offsets.nbytes
            + self.smooth_segments.nbytes
            + self.smooth_segment_frames.nbytes
            + self.smooth_group_ids.nbytes
            + self.smooth_offsets.nbytes
        )


@dataclass(frozen=True, slots=True)
class TrailSnapshot:
    revision: int
    automatic: Mapping[int, TrailEntity]
    manual: Mapping[str, TrailEntity]
    cache_bytes: int = 0
    camera_key: tuple | None = None


def patch_entity_positions(entity: TrailEntity, updates: Mapping[int, tuple[float, float] | None]) -> TrailEntity | None:
    """Replace existing centers and resample only their Catmull-Rom neighbours.

    None requests a rebuild of this entity when point membership has changed.
    Coordinate arrays are copied so an in-flight renderer keeps a stable snapshot.
    """
    raw = entity.raw_segments.copy()
    times = entity.raw_segment_frames
    touched = set()
    if any(point is None for point in updates.values()):
        return None
    frames = np.asarray(list(updates),dtype=np.float32)
    points = np.asarray(list(updates.values()),dtype=np.float32).reshape(-1,2)
    found = np.zeros(len(frames),bool)
    for column,offset in ((0,0),(1,2)):
        indexes = np.searchsorted(times[:,column],frames)
        candidates = np.flatnonzero(indexes < len(times))
        candidates = candidates[times[indexes[candidates],column] == frames[candidates]]
        found[candidates] = True
        changed = candidates[np.any(raw[indexes[candidates],offset:offset+2] != points[candidates],axis=1)]
        raw[indexes[changed],offset:offset+2] = points[changed]
        touched.update(indexes[changed].tolist())
    if not found.all():
        return None
    if not touched:
        return entity
    affected = set(touched)
    for index in touched:
        for neighbour in (index-1,index+1):
            if 0 <= neighbour < len(raw) and entity.raw_group_ids[neighbour] == entity.raw_group_ids[index]:
                affected.add(neighbour)
    smooth = entity.smooth_segments.copy()
    indexes = sorted(affected)
    cuts = np.flatnonzero((np.diff(indexes) != 1) | (np.diff(entity.raw_group_ids[indexes]) != 0))+1
    for part in np.split(indexes,cuts):
        first,last = int(part[0]),int(part[-1])
        lo = first-1 if first and entity.raw_group_ids[first-1] == entity.raw_group_ids[first] else first
        hi = last+1 if last+1 < len(raw) and entity.raw_group_ids[last+1] == entity.raw_group_ids[last] else last
        points = np.vstack((np.column_stack((times[lo:hi+1,0],raw[lo:hi+1,:2])),
                            np.r_[times[hi,1],raw[hi,2:]]))
        samples = _catmull_rom(points)
        start,end = float(times[first,0]),float(times[last,1])
        a,b = np.searchsorted(samples[:,0],(start,end))
        samples = samples[a:b+1]
        a,b = np.searchsorted(entity.smooth_segment_frames[:,0],(start,end))
        smooth[a:b] = np.column_stack((samples[:-1,1:],samples[1:,1:]))
    return replace(entity,raw_segments=raw,smooth_segments=smooth,raw_offsets=segment_offsets(raw),
                   smooth_offsets=segment_offsets(smooth),geometry_token=object())


@dataclass(frozen=True, slots=True)
class TrailEntityStyle:
    near_rgb: tuple[int, int, int]
    far_rgb: tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class TrailModeSpec:
    enabled: bool = False
    simple: bool = False
    frame_limit: int | None = None
    far_at: int | None = None
    extra_frame_bounds: tuple[int, int] | None = None
    automatic_ids: tuple[int, ...] = ()
    manual_names: tuple[str, ...] = ()
    automatic_styles: Mapping[int, TrailEntityStyle] = field(default_factory=dict)
    manual_styles: Mapping[str, TrailEntityStyle] = field(default_factory=dict)
    near_alpha: float = 180.0
    far_alpha: float = 60.0
    near_width: float = 2.0
    far_width: float = 1.0
    line_style: str = "solid"
    allowed_ranges: tuple[tuple[int, int], ...] = ()
    frame_ranges: tuple[tuple[int, int], ...] = ()
    range_automatic_ids: tuple[int, ...] = ()
    range_manual_names: tuple[str, ...] = ()

    def cache_key(self) -> tuple[Any, ...]:
        return (
            bool(self.enabled),
            bool(self.simple),
            self.frame_limit,
            self.far_at,
            self.extra_frame_bounds,
            tuple(self.automatic_ids),
            tuple(self.manual_names),
            tuple(
                sorted(
                    (int(key), tuple(value.near_rgb), tuple(value.far_rgb))
                    for key, value in self.automatic_styles.items()
                )
            ),
            tuple(
                sorted(
                    (str(key), tuple(value.near_rgb), tuple(value.far_rgb))
                    for key, value in self.manual_styles.items()
                )
            ),
            round(float(self.near_alpha), 3),
            round(float(self.far_alpha), 3),
            round(float(self.near_width), 3),
            round(float(self.far_width), 3),
            str(self.line_style),
            tuple(self.allowed_ranges),
            tuple(self.frame_ranges),
            tuple(self.range_automatic_ids),
            tuple(self.range_manual_names),
        )


@dataclass(frozen=True, slots=True)
class TrailRenderConfig:
    before: TrailModeSpec = field(default_factory=TrailModeSpec)
    after: TrailModeSpec = field(default_factory=lambda: TrailModeSpec(line_style="dot"))
    shader: bool = False

    @property
    def enabled(self) -> bool:
        return bool(self.before.enabled or self.after.enabled)

    def cache_key(self) -> tuple[Any, ...]:
        return self.before.cache_key(), self.after.cache_key(), self.shader


@dataclass(frozen=True, slots=True)
class TrailGeometry:
    segments: np.ndarray = field(default_factory=lambda: _empty_f32(4))
    colors: np.ndarray = field(default_factory=lambda: _empty_u8(4))
    widths: np.ndarray = field(default_factory=lambda: _empty_f32())
    styles: np.ndarray = field(default_factory=lambda: _empty_u8())
    offsets: np.ndarray = field(default_factory=lambda: _empty_f32())
    cache_bytes: int = 0
    shader_batches: tuple = ()
    shader_to_source: np.ndarray | None = None
    ribbon_batches: tuple = ()

    @property
    def empty(self) -> bool:
        return self.segments.size == 0 and not self.shader_batches and not self.ribbon_batches


class TrailGeometryCache:
    def __init__(self, max_bytes: int = 192 * 1024 * 1024):
        self.max_bytes = max(0, int(max_bytes))
        self._bytes = 0
        self._items: OrderedDict[tuple[Any, ...], TrailGeometry] = OrderedDict()
        self._lock = threading.RLock()
        self._hits = 0
        self._misses = 0
        self._puts = 0
        self._evictions = 0
        self._invalidations = 0

    def set_limit(self, max_bytes: int) -> None:
        with self._lock:
            self.max_bytes = max(0, int(max_bytes))
            self._trim()

    def clear(self) -> None:
        with self._lock:
            self._invalidations += len(self._items)
            self._items.clear()
            self._bytes = 0

    def get(self, key: tuple[Any, ...]) -> TrailGeometry | None:
        with self._lock:
            value = self._items.pop(key, None)
            if value is not None:
                self._items[key] = value
                self._hits += 1
            else:
                self._misses += 1
            return value

    def put(self, key: tuple[Any, ...], value: TrailGeometry) -> None:
        if self.max_bytes <= 0:
            return
        with self._lock:
            self._puts += 1
            previous = self._items.pop(key, None)
            if previous is not None:
                self._bytes -= int(previous.cache_bytes)
            self._items[key] = value
            self._bytes += int(value.cache_bytes)
            self._trim()

    def stats(self, *, reset: bool = False) -> dict[str, int]:
        with self._lock:
            result = {
                "entries": int(len(self._items)),
                "bytes": int(self._bytes),
                "limit_bytes": int(self.max_bytes),
                "hits": int(self._hits),
                "misses": int(self._misses),
                "puts": int(self._puts),
                "evictions": int(self._evictions),
                "invalidations": int(self._invalidations),
            }
            if reset:
                self._hits = 0
                self._misses = 0
                self._puts = 0
                self._evictions = 0
                self._invalidations = 0
            return result

    def _trim(self) -> None:
        while self._items and self._bytes > self.max_bytes:
            _, value = self._items.popitem(last=False)
            self._bytes -= int(value.cache_bytes)
            self._evictions += 1


class TrailOverlayStore:
    """Precompiled automatic/manual trajectories with vectorized frame slicing."""

    def __init__(self, *, cache_bytes: int = 192 * 1024 * 1024):
        self._snapshot: TrailSnapshot | None = None
        self._lock = threading.RLock()
        self.geometry_cache = TrailGeometryCache(cache_bytes)

    @property
    def snapshot(self) -> TrailSnapshot | None:
        with self._lock:
            return self._snapshot

    def snapshot_revision(self) -> int:
        with self._lock:
            return int(self._snapshot.revision) if self._snapshot is not None else -1

    def install_snapshot(self, snapshot: TrailSnapshot) -> None:
        with self._lock:
            self._snapshot = snapshot
            self.geometry_cache.clear()

    def promote_snapshot_revision(self, revision: int) -> bool:
        """Advance an unchanged trail snapshot without rebuilding geometry."""
        with self._lock:
            if self._snapshot is None:
                return False
            if int(self._snapshot.revision) != int(revision):
                self._snapshot = replace(self._snapshot, revision=int(revision))
            return True

    def clear(self) -> None:
        """Drop all precompiled trail geometry belonging to the current bout."""
        with self._lock:
            self._snapshot = None
            self.geometry_cache.clear()

    @staticmethod
    def compile_sources(
        automatic_frame: pd.DataFrame,
        manual_points_by_frame: Mapping[int, Sequence[Mapping[str, Any]]] | None,
        *,
        revision: int,
        cancelled=None,
        camera_motion=None,
    ) -> TrailSnapshot:
        if cancelled is not None and cancelled():
            raise InterruptedError()
        automatic: dict[int, TrailEntity] = {}
        if automatic_frame is not None and not automatic_frame.empty:
            keep = np.ones(len(automatic_frame), dtype=bool)
            if "analysis_keep" in automatic_frame.columns:
                keep = (
                    pd.to_numeric(automatic_frame["analysis_keep"], errors="coerce")
                    .fillna(1)
                    .astype(int)
                    .eq(1)
                    .to_numpy()
                )
            columns = [name for name in ("track_id", "frame", "x", "y") if name in automatic_frame.columns]
            data = automatic_frame.loc[keep, columns].copy()
            if all(name in data.columns for name in ("track_id", "frame", "x", "y")):
                for column in ("track_id", "frame", "x", "y"):
                    data[column] = pd.to_numeric(data[column], errors="coerce")
                data = data.dropna(subset=["track_id", "frame", "x", "y"])
                frames = data['frame'].to_numpy(dtype=np.float32)
                xs = data['x'].to_numpy(dtype=np.float32)
                ys = data['y'].to_numpy(dtype=np.float32)
                if camera_motion is not None:
                    xs, ys = camera_motion.to_reference(frames, np.column_stack((xs, ys))).T
                tracks = data['track_id']
                for raw_key, indexes in tracks.groupby(tracks, sort=False).indices.items():
                    if cancelled is not None and cancelled():
                        raise InterruptedError()
                    key = int(round(float(raw_key)))
                    entity = TrailOverlayStore._compile_entity(key, frames[indexes], xs[indexes], ys[indexes], max_gap_frames=1)
                    if entity is not None:
                        automatic[key] = entity

        manual_values: dict[str, list[tuple[int, float, float]]] = {}
        for raw_frame, points in dict(manual_points_by_frame or {}).items():
            fallback_frame = _finite_int(raw_frame)
            for point in points or ():
                name = str(
                    _manual_point_value(
                        point,
                        "manual_track_name",
                        "name",
                        "track_name",
                        default="",
                    )
                    or ""
                ).strip()
                if not name:
                    continue
                frame = _finite_int(
                    _manual_point_value(
                        point,
                        "manual_frame_aligned",
                        "frame",
                        default=fallback_frame,
                    )
                )
                x = _finite_float(_manual_point_value(point, "x", "x_px"))
                y = _finite_float(_manual_point_value(point, "y", "y_px"))
                if frame is None or x is None or y is None:
                    continue
                manual_values.setdefault(name, []).append((frame, x, y))
        manual: dict[str, TrailEntity] = {}
        for name, values in manual_values.items():
            if cancelled is not None and cancelled():
                raise InterruptedError()
            array = np.asarray(values, dtype=np.float32)
            gap = _manual_gap(array[:, 0])
            if camera_motion is not None:
                array[:, 1:] = camera_motion.to_reference(array[:, 0], array[:, 1:])
            entity = TrailOverlayStore._compile_entity(
                str(name),
                array[:, 0],
                array[:, 1],
                array[:, 2],
                max_gap_frames=gap,
            )
            if entity is not None:
                manual[str(name)] = entity
        cache_bytes = sum(entity.cache_bytes for entity in automatic.values()) + sum(
            entity.cache_bytes for entity in manual.values()
        )
        return TrailSnapshot(
            revision=int(revision),
            automatic=automatic,
            manual=manual,
            cache_bytes=int(cache_bytes),
            camera_key=camera_motion.key if camera_motion is not None else None,
        )

    @staticmethod
    def _compile_entity(
        key: Hashable,
        frames: np.ndarray,
        xs: np.ndarray,
        ys: np.ndarray,
        *,
        max_gap_frames: int,
    ) -> TrailEntity | None:
        finite = np.isfinite(frames) & np.isfinite(xs) & np.isfinite(ys)
        if not np.any(finite):
            return None
        frames = np.asarray(frames[finite], dtype=np.float32)
        xs = np.asarray(xs[finite], dtype=np.float32)
        ys = np.asarray(ys[finite], dtype=np.float32)
        order = np.argsort(frames, kind="stable")
        frames = frames[order]
        xs = xs[order]
        ys = ys[order]
        if len(frames) > 1:
            # One position per frame is sufficient for a rendered trajectory.
            _, unique_indexes = np.unique(frames, return_index=True)
            unique_indexes.sort()
            frames = frames[unique_indexes]
            xs = xs[unique_indexes]
            ys = ys[unique_indexes]
        groups = _contiguous_groups(
            frames,
            xs,
            ys,
            max_gap_frames=max_gap_frames,
        )
        raw_segments, raw_frames, raw_groups = _segments_from_groups(groups)
        smoothed_groups = [_catmull_rom(group) for group in groups if len(group) >= 2]
        smooth_segments, smooth_frames, smooth_groups = _segments_from_groups(smoothed_groups)
        return TrailEntity(
            key=key,
            first_frame=int(round(float(frames[0]))),
            last_frame=int(round(float(frames[-1]))),
            raw_segments=raw_segments,
            raw_segment_frames=raw_frames,
            raw_group_ids=raw_groups,
            raw_offsets=segment_offsets(raw_segments),
            smooth_segments=smooth_segments,
            smooth_segment_frames=smooth_frames,
            smooth_group_ids=smooth_groups,
            smooth_offsets=segment_offsets(smooth_segments),
        )

    def build_geometry(self, frame_id: int, config: TrailRenderConfig, camera_motion=None) -> TrailGeometry:
        with self._lock:
            snapshot = self._snapshot
        key = camera_motion.key if camera_motion is not None else None
        if snapshot is None or snapshot.camera_key != key or not config.enabled:
            return TrailGeometry()
        geometry = self._reference_geometry(snapshot, frame_id, config)
        if camera_motion is None or geometry.empty:
            return geometry
        matrix = camera_motion.matrix(frame_id)
        if np.array_equal(matrix, np.eye(3)):
            return geometry
        if geometry.shader_batches:
            return replace(geometry, shader_to_source=matrix)
        from core.camera_geometry import transform_points_homography

        segments = transform_points_homography(geometry.segments.reshape(-1, 2), matrix).reshape(-1, 4)
        valid = np.isfinite(segments).all(axis=1)
        from rendering.trail_ribbon import transform_ribbons
        return replace(geometry, segments=np.ascontiguousarray(segments[valid], dtype=np.float32),
                       colors=geometry.colors[valid], widths=geometry.widths[valid],
                       styles=geometry.styles[valid], offsets=geometry.offsets[valid],
                       ribbon_batches=transform_ribbons(geometry.ribbon_batches, matrix))

    def preview_ribbons(self, frame_id: int, config: TrailRenderConfig, camera_motion=None):
        """Evaluate retained trail arrays in reference coordinates for Qt preview."""
        from rendering.trail_ribbon import ribbons_from_shader_batches

        with self._lock:
            snapshot = self._snapshot
        key = camera_motion.key if camera_motion is not None else None
        if snapshot is None or snapshot.camera_key != key or not config.enabled:
            return ()
        return ribbons_from_shader_batches(self._shader_geometry(snapshot, config).shader_batches, frame_id)

    def _reference_geometry(self, snapshot, frame_id, config):
        if config.shader:
            return self._shader_geometry(snapshot, config)
        frame_key: int | str = int(frame_id)
        active_specs = [spec for spec in (config.before, config.after) if spec.enabled]
        if active_specs and all(spec.simple for spec in active_specs):
            frame_key = "simple-static"
        cache_key = (int(snapshot.revision), snapshot.camera_key, frame_key, config.cache_key())
        cached = self.geometry_cache.get(cache_key)
        if cached is not None:
            return cached

        segment_parts: list[np.ndarray] = []
        color_parts: list[np.ndarray] = []
        width_parts: list[np.ndarray] = []
        style_parts: list[np.ndarray] = []
        offset_parts: list[np.ndarray] = []
        self._append_mode(
            snapshot,
            config.before,
            frame_id=int(frame_id),
            mode="before",
            segment_parts=segment_parts,
            color_parts=color_parts,
            width_parts=width_parts,
            style_parts=style_parts,
            offset_parts=offset_parts,
        )
        self._append_mode(
            snapshot,
            config.after,
            frame_id=int(frame_id),
            mode="after",
            segment_parts=segment_parts,
            color_parts=color_parts,
            width_parts=width_parts,
            style_parts=style_parts,
            offset_parts=offset_parts,
        )
        if segment_parts:
            segments = np.ascontiguousarray(np.concatenate(segment_parts, axis=0), dtype=np.float32)
            colors = np.ascontiguousarray(np.concatenate(color_parts, axis=0), dtype=np.uint8)
            widths = np.ascontiguousarray(np.concatenate(width_parts, axis=0), dtype=np.float32)
            styles = np.ascontiguousarray(np.concatenate(style_parts, axis=0), dtype=np.uint8)
            offsets = np.ascontiguousarray(np.concatenate(offset_parts), dtype=np.float32)
        else:
            segments = _empty_f32(4)
            colors = _empty_u8(4)
            widths = _empty_f32()
            styles = _empty_u8()
            offsets = _empty_f32()
        cache_bytes = int(segments.nbytes + colors.nbytes + widths.nbytes + styles.nbytes + offsets.nbytes)
        from rendering.trail_ribbon import ribbons_from_shader_batches
        # Keep legacy arrays available to non-rendering callers. The packet
        # compositor draws only these continuous endpoint-attribute batches.
        ribbons = ribbons_from_shader_batches(self._shader_geometry(snapshot, config).shader_batches, frame_id)
        geometry = TrailGeometry(
            segments=segments,
            colors=colors,
            widths=widths,
            styles=styles,
            offsets=offsets,
            cache_bytes=cache_bytes + sum(batch.cache_bytes for batch in ribbons),
            ribbon_batches=ribbons,
        )
        self.geometry_cache.put(cache_key, geometry)
        return geometry

    def _shader_geometry(self, snapshot, config):
        from rendering.trail_shader import TrailShaderBatch
        key = (int(snapshot.revision), snapshot.camera_key, 'shader-static', config.cache_key())
        cached = self.geometry_cache.get(key)
        if cached is not None:
            return cached
        batches = []
        for mode,spec in (('before',config.before),('after',config.after)):
            if not spec.enabled:
                continue
            bounds = self.mode_frame_bounds(snapshot, spec) or (0, 0)
            entities = [(snapshot.automatic.get(tid),spec.automatic_styles.get(tid),tid in spec.range_automatic_ids)
                        for tid in spec.automatic_ids]
            entities += [(snapshot.manual.get(name),spec.manual_styles.get(name),name in spec.range_manual_names)
                         for name in spec.manual_names]
            for entity,color,limited in entities:
                if entity is None or color is None:
                    continue
                segments = entity.raw_segments if spec.simple else entity.smooth_segments
                frames = entity.raw_segment_frames if spec.simple else entity.smooth_segment_frames
                offsets = entity.raw_offsets if spec.simple else entity.smooth_offsets
                for ranges in ((spec.allowed_ranges if limited else ()), spec.frame_ranges):
                    if not ranges:
                        continue
                    mask = np.zeros(len(frames),bool)
                    for a,b in ranges:
                        mask |= (frames.min(axis=1)>=min(a,b)) & (frames.max(axis=1)<=max(a,b))
                    segments,frames = segments[mask],frames[mask]
                    offsets = offsets[mask]
                if len(segments):
                    vertices = np.ascontiguousarray(np.column_stack((segments,frames,offsets)),np.float64)
                    batches.append(TrailShaderBatch((key,entity.key,entity.geometry_token,mode),vertices,spec,color,*bounds,mode,
                                                   group_key=(entity.key, mode)))
        geometry = TrailGeometry(shader_batches=tuple(batches),cache_bytes=sum(b.vertices.nbytes for b in batches))
        self.geometry_cache.put(key,geometry)
        return geometry

    @staticmethod
    def mode_frame_bounds(snapshot, spec):
        from rendering.trail_styles import shared_frame_bounds
        sources = []
        if spec.extra_frame_bounds is not None:
            a, b = spec.extra_frame_bounds
            sources.append(([a], [b], None))
        for entities, keys, limited in ((snapshot.automatic, spec.automatic_ids, spec.range_automatic_ids),
                                        (snapshot.manual, spec.manual_names, spec.range_manual_names)):
            for key in keys:
                entity = entities.get(key)
                if entity is None:
                    continue
                ranges = spec.frame_ranges or None
                if spec.allowed_ranges and key in limited:
                    ranges = ([(max(a,c), min(b,d)) for a,b in ranges for c,d in spec.allowed_ranges
                               if max(a,c) <= min(b,d)] if ranges is not None else spec.allowed_ranges)
                frames = entity.raw_segment_frames
                sources.append((frames[:,0], frames[:,1], ranges))
        return shared_frame_bounds(sources)

    def _append_mode(
        self,
        snapshot: TrailSnapshot,
        spec: TrailModeSpec,
        *,
        frame_id: int,
        mode: str,
        segment_parts: list[np.ndarray],
        color_parts: list[np.ndarray],
        width_parts: list[np.ndarray],
        style_parts: list[np.ndarray],
        offset_parts: list[np.ndarray],
    ) -> None:
        if not spec.enabled:
            return
        from rendering.trail_styles import trail_fade_distance
        fade_distance = trail_fade_distance(frame_id, mode, self.mode_frame_bounds(snapshot, spec),
                                            spec.frame_limit, spec.far_at)
        for key in spec.automatic_ids:
            entity = snapshot.automatic.get(int(key))
            style = spec.automatic_styles.get(int(key))
            if entity is not None and style is not None:
                self._append_entity(
                    entity,
                    style,
                    spec,
                    frame_id=frame_id,
                    mode=mode,
                    fade_distance=fade_distance,
                    allowed_ranges=(
                        spec.allowed_ranges
                        if int(key) in set(spec.range_automatic_ids)
                        else ()
                    ),
                    segment_parts=segment_parts,
                    color_parts=color_parts,
                    width_parts=width_parts,
                    style_parts=style_parts,
                    offset_parts=offset_parts,
                )
        for key in spec.manual_names:
            entity = snapshot.manual.get(str(key))
            style = spec.manual_styles.get(str(key))
            if entity is not None and style is not None:
                self._append_entity(
                    entity,
                    style,
                    spec,
                    frame_id=frame_id,
                    mode=mode,
                    fade_distance=fade_distance,
                    allowed_ranges=(
                        spec.allowed_ranges
                        if str(key) in set(spec.range_manual_names)
                        else ()
                    ),
                    segment_parts=segment_parts,
                    color_parts=color_parts,
                    width_parts=width_parts,
                    style_parts=style_parts,
                    offset_parts=offset_parts,
                )

    @staticmethod
    def _append_entity(
        entity: TrailEntity,
        entity_style: TrailEntityStyle,
        spec: TrailModeSpec,
        *,
        frame_id: int,
        mode: str,
        fade_distance: float,
        allowed_ranges: tuple[tuple[int, int], ...],
        segment_parts: list[np.ndarray],
        color_parts: list[np.ndarray],
        width_parts: list[np.ndarray],
        style_parts: list[np.ndarray],
        offset_parts: list[np.ndarray],
    ) -> None:
        segments = entity.raw_segments if spec.simple else entity.smooth_segments
        segment_frames = entity.raw_segment_frames if spec.simple else entity.smooth_segment_frames
        if len(segments) == 0:
            return
        segment_min = np.minimum(segment_frames[:, 0], segment_frames[:, 1])
        segment_max = np.maximum(segment_frames[:, 0], segment_frames[:, 1])
        mask = np.ones(len(segments), dtype=bool)
        if spec.frame_ranges:
            frame_mask = np.zeros(len(segments), dtype=bool)
            for a,b in spec.frame_ranges:
                frame_mask |= (segment_min >= a) & (segment_max <= b)
            mask &= frame_mask
        current = float(frame_id)
        if not spec.simple:
            if mode == "before":
                near_frame = segment_max
                mask &= near_frame <= current
                if spec.frame_limit is not None:
                    mask &= near_frame >= current - float(max(1, int(spec.frame_limit)))
                ratios_all = np.clip((current - near_frame) / fade_distance, 0.0, 1.0)
            else:
                near_frame = segment_min
                mask &= near_frame >= current
                if spec.frame_limit is not None:
                    mask &= near_frame <= current + float(max(1, int(spec.frame_limit)))
                ratios_all = np.clip((near_frame - current) / fade_distance, 0.0, 1.0)
        else:
            ratios_all = np.zeros(len(segments), dtype=np.float32)
        if allowed_ranges:
            range_mask = np.zeros(len(segments), dtype=bool)
            for raw_start, raw_end in allowed_ranges:
                start, end = sorted((int(raw_start), int(raw_end)))
                range_mask |= (segment_min >= float(start)) & (segment_max <= float(end))
            mask &= range_mask
        indexes = np.flatnonzero(mask)
        if len(indexes) == 0:
            return
        selected_segments = np.ascontiguousarray(segments[indexes], dtype=np.float32)
        ratios = np.asarray(ratios_all[indexes], dtype=np.float32)
        near = np.asarray(entity_style.near_rgb, dtype=np.float32)
        far = np.asarray(entity_style.far_rgb, dtype=np.float32)
        rgb = np.rint(near[None, :] + (far - near)[None, :] * ratios[:, None])
        alpha = np.rint(
            float(spec.near_alpha)
            + (float(spec.far_alpha) - float(spec.near_alpha)) * ratios
        )
        rgba = np.column_stack((rgb, alpha))
        rgba = np.clip(rgba, 0, 255).astype(np.uint8, copy=False)
        widths = (
            float(spec.near_width)
            + (float(spec.far_width) - float(spec.near_width)) * ratios
        ).astype(np.float32, copy=False)
        valid = widths > 0.0
        if not np.any(valid):
            return
        segment_parts.append(np.ascontiguousarray(selected_segments[valid], dtype=np.float32))
        offsets = entity.raw_offsets if spec.simple else entity.smooth_offsets
        offset_parts.append(offsets[indexes][valid])
        color_parts.append(np.ascontiguousarray(rgba[valid], dtype=np.uint8))
        width_parts.append(np.ascontiguousarray(widths[valid], dtype=np.float32))
        style_code = _style_code(spec.line_style)
        style_parts.append(np.full(int(np.count_nonzero(valid)), style_code, dtype=np.uint8))


def make_entity_style(
    base_rgb: tuple[int, int, int],
    *,
    uniform: bool,
    near_rgb: tuple[int, int, int],
    far_rgb: tuple[int, int, int],
    far_hsv: tuple[int, int],
) -> TrailEntityStyle:
    if uniform:
        return TrailEntityStyle(tuple(near_rgb), tuple(far_rgb))
    normalized = tuple(max(0, min(255, int(value))) for value in base_rgb)
    return TrailEntityStyle(
        normalized,
        _hsv_offset(normalized, int(far_hsv[0]), int(far_hsv[1])),
    )
