from __future__ import annotations
from core.reviewer_core import AnnotationSession, safe_int
from rendering.track_text import TEXT_ANCHORS, TEXT_PLACEMENTS, label_lines

import hashlib
import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Any, Iterable, Mapping, Sequence

import numpy as np
import pandas as pd
from rendering.trail_styles import segment_offsets


CLASS_OTHER = np.uint8(0)
CLASS_BEE = np.uint8(1)
CLASS_HORNET = np.uint8(2)

FLAG_DETECTED = np.uint16(1 << 0)
FLAG_INTERPOLATED = np.uint16(1 << 1)
FLAG_FIRST = np.uint16(1 << 2)
FLAG_LAST = np.uint16(1 << 3)
FLAG_MATCHED = np.uint16(1 << 4)
FLAG_MERGE_ORIGINAL = np.uint16(1 << 5)
FLAG_MERGE_FINAL = np.uint16(1 << 6)
FLAG_SELECTED = np.uint16(1 << 7)
FLAG_MANUAL = np.uint16(1 << 8)
FLAG_BIND_DERIVED = np.uint16(1 << 9)
FLAG_RAW_ID = np.uint16(1 << 10)
FLAG_PREVIEW_DIM = np.uint16(1 << 11)
FLAG_RAW_DISCARDED = np.uint16(1 << 12)
FLAG_PREVIEW_ESTIMATE = np.uint16(1 << 13)
FLAG_PREVIEW_RECOVERED = np.uint16(1 << 14)


def _uid_hash_int(value: Any) -> int:
    raw = str(value or "").encode("utf-8", errors="replace")
    return int.from_bytes(hashlib.blake2b(raw, digest_size=8).digest(), "little")


def uid_hash(value: Any) -> np.uint64:
    return np.uint64(_uid_hash_int(value))


def _numeric_array(
    frame: pd.DataFrame,
    column: str,
    *,
    dtype: np.dtype[Any],
    default: float | int = 0,
) -> np.ndarray:
    if column not in frame.columns:
        return np.full(len(frame), default, dtype=dtype)
    values = pd.to_numeric(frame[column], errors="coerce").fillna(default)
    return values.to_numpy(dtype=dtype, copy=True)


def _string_array(frame: pd.DataFrame, column: str) -> np.ndarray:
    if column not in frame.columns:
        return np.full(len(frame), "", dtype=object)
    return frame[column].fillna("").astype(str).to_numpy(dtype=object, copy=True)


def _class_codes(values: np.ndarray) -> np.ndarray:
    normalized = np.char.lower(np.char.strip(values.astype(str)))
    out = np.zeros(len(values), dtype=np.uint8)
    out[normalized == "bee"] = CLASS_BEE
    out[normalized == "hornet"] = CLASS_HORNET
    return out


def _rgba(value: Sequence[int] | None, fallback: tuple[int, int, int, int]) -> np.ndarray:
    if value is None:
        return np.asarray(fallback, dtype=np.uint8)
    parts = list(value)
    if len(parts) < 3:
        return np.asarray(fallback, dtype=np.uint8)
    if len(parts) < 4:
        parts.append(fallback[3])
    return np.asarray([max(0, min(255, int(part))) for part in parts[:4]], dtype=np.uint8)


@dataclass(frozen=True, slots=True)
class OverlayStyle:
    marker_mode: str = "box"
    box_width: float = 1.0
    point_size: float = 7.0
    point_fill: bool = False
    point_fill_use_id: bool = True
    point_fill_rgba: tuple[int, int, int, int] = (255, 255, 0, 150)
    show_ids: bool = True
    show_confidence: bool = False
    id_font_size: float = 12.0
    id_font_weight: int = 500
    id_outline_width: float = 1.0
    id_outline_rgba: tuple[int, int, int, int] = (0, 0, 0, 255)
    class_colors: Mapping[str, tuple[int,int,int]] = field(default_factory=dict)
    interpolated_rgba: tuple[int, int, int, int] = (70, 130, 255, 255)
    other_rgba: tuple[int, int, int, int] = (255, 255, 255, 255)
    selected_alpha: int = 72
    id_colors: Mapping[int, tuple[int, int, int]] = field(default_factory=dict)
    box_styles: Mapping[int, tuple[tuple[int, int, int] | None, float | None]] = field(default_factory=dict)
    show_track_ends: bool = True
    track_labels: Mapping[int, str] = field(default_factory=dict)
    text_placements: Mapping[str, tuple[str, float, float]] = field(default_factory=dict)

    def cache_key(self) -> tuple[Any, ...]:
        return (
            self.marker_mode,
            round(float(self.box_width), 3),
            round(float(self.point_size), 3),
            bool(self.point_fill),
            bool(self.point_fill_use_id),
            tuple(self.point_fill_rgba),
            bool(self.show_ids),
            bool(self.show_confidence),
            round(float(self.id_font_size), 3),
            int(self.id_font_weight),
            round(float(self.id_outline_width), 3),
            tuple(self.id_outline_rgba),
            tuple(sorted((key,tuple(value)) for key,value in self.class_colors.items())),
            tuple(self.interpolated_rgba),
            tuple(self.other_rgba),
            int(self.selected_alpha),
            tuple(sorted((int(key), tuple(value)) for key, value in self.id_colors.items())),
            tuple(sorted(self.box_styles.items())),
            self.show_track_ends,
            tuple(sorted(self.track_labels.items())),
            tuple(sorted(self.text_placements.items())),
        )


@dataclass(frozen=True, slots=True)
class TextInstance:
    x: float
    y: float
    text: str
    rgba: tuple[int, int, int, int]
    size: float
    weight: int = 500
    outline_rgba: tuple[int, int, int, int] = (0, 0, 0, 255)
    outline_width: float = 1.0
    screen_offset_x: float = 0.0
    screen_offset_y: float = 0.0
    screen_space: bool = False
    italic: bool = False
    align_x: float = 0.0
    runs: tuple[tuple[str, int, bool], ...] = ()


@dataclass(frozen=True, slots=True)
class FrameOverlayPacket:
    frame_id: int
    generation: int
    revision: int
    image_size: tuple[int, int]
    rects: np.ndarray
    centers: np.ndarray
    colors: np.ndarray
    diagonal_colors: np.ndarray
    widths: np.ndarray
    flags: np.ndarray
    track_ids: np.ndarray
    class_codes: np.ndarray
    uid_hashes: np.ndarray
    confidences: np.ndarray
    marker_mode: str = "box"
    point_size: float = 7.0
    point_fill_colors: np.ndarray = field(default_factory=lambda: np.empty((0, 4), dtype=np.uint8))
    selected_alpha: int = 72
    text: tuple[TextInstance, ...] = ()
    manual_points: np.ndarray = field(default_factory=lambda: np.empty((0, 2), dtype=np.float32))
    manual_colors: np.ndarray = field(default_factory=lambda: np.empty((0, 4), dtype=np.uint8))
    manual_sizes: np.ndarray = field(default_factory=lambda: np.empty((0,), dtype=np.float32))
    manual_shapes: np.ndarray = field(default_factory=lambda: np.empty((0,), dtype=np.uint8))
    manual_flags: np.ndarray = field(default_factory=lambda: np.empty((0,), dtype=np.uint16))
    trail_segments: np.ndarray = field(default_factory=lambda: np.empty((0, 4), dtype=np.float32))
    trail_colors: np.ndarray = field(default_factory=lambda: np.empty((0, 4), dtype=np.uint8))
    trail_widths: np.ndarray = field(default_factory=lambda: np.empty((0,), dtype=np.float32))
    trail_styles: np.ndarray = field(default_factory=lambda: np.empty((0,), dtype=np.uint8))
    trail_offsets: np.ndarray = field(default_factory=lambda: np.empty((0,), dtype=np.float32))
    trail_screen_space: np.ndarray = field(default_factory=lambda: np.empty((0,), dtype=np.uint8))
    shader_trails: tuple = ()
    shader_trail_to_source: np.ndarray | None = None
    ribbon_batches: tuple = ()
    cache_bytes: int = 0

    @property
    def empty(self) -> bool:
        return (
            self.rects.size == 0
            and self.manual_points.size == 0
            and self.trail_segments.size == 0
            and not self.shader_trails
            and not self.ribbon_batches
            and not self.text
        )


@dataclass(frozen=True, slots=True)
class AutoOverlayLayer:
    """Selection-independent automatic annotation geometry and text for one frame."""

    frame_id: int
    revision: int
    rects: np.ndarray
    centers: np.ndarray
    colors: np.ndarray
    widths: np.ndarray
    flags: np.ndarray
    track_ids: np.ndarray
    class_codes: np.ndarray
    uid_hashes: np.ndarray
    confidences: np.ndarray
    text: tuple[TextInstance, ...] = ()
    cache_bytes: int = 0


@dataclass(frozen=True, slots=True)
class OverlaySnapshot:
    revision: int
    min_frame: int
    max_frame: int
    frame_offsets: np.ndarray
    xywh: np.ndarray
    track_ids: np.ndarray
    class_codes: np.ndarray
    class_ids: np.ndarray
    class_names: tuple[str, ...]
    confidences: np.ndarray
    flags: np.ndarray
    uid_hashes: np.ndarray
    frame_ids: np.ndarray

    def bounds(self, frame_id: int) -> tuple[int, int]:
        if frame_id < self.min_frame or frame_id > self.max_frame:
            return 0, 0
        offset = int(frame_id - self.min_frame)
        return int(self.frame_offsets[offset]), int(self.frame_offsets[offset + 1])


@dataclass(frozen=True, slots=True)
class ManualOverlaySnapshot:
    revision: int
    min_frame: int
    max_frame: int
    frame_offsets: np.ndarray
    frame_ids: np.ndarray
    xy: np.ndarray
    class_codes: np.ndarray
    names: tuple[str, ...]
    point_orders: np.ndarray

    def bounds(self, frame_id: int) -> tuple[int, int]:
        if frame_id < self.min_frame or frame_id > self.max_frame:
            return 0, 0
        offset = int(frame_id - self.min_frame)
        return int(self.frame_offsets[offset]), int(self.frame_offsets[offset + 1])


class PacketLruCache:
    def __init__(self, max_bytes: int = 256 * 1024 * 1024):
        self.max_bytes = max(0, int(max_bytes))
        self._bytes = 0
        self._items: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
        self._lock = threading.RLock()
        self._hits = 0
        self._misses = 0
        self._puts = 0
        self._evictions = 0
        self._invalidations = 0
        self._kind_hits: dict[str, int] = {}
        self._kind_misses: dict[str, int] = {}
        self._kind_puts: dict[str, int] = {}

    @staticmethod
    def _kind(key: tuple[Any, ...]) -> str:
        return str(key[0]) if key else "unknown"

    @property
    def current_bytes(self) -> int:
        with self._lock:
            return int(self._bytes)

    def set_limit(self, max_bytes: int) -> None:
        with self._lock:
            self.max_bytes = max(0, int(max_bytes))
            self._trim()

    def clear(self) -> None:
        with self._lock:
            self._invalidations += len(self._items)
            self._items.clear()
            self._bytes = 0

    def get(self, key: tuple[Any, ...]) -> Any | None:
        with self._lock:
            packet = self._items.pop(key, None)
            if packet is not None:
                self._items[key] = packet
                self._hits += 1
                kind = self._kind(key)
                self._kind_hits[kind] = int(self._kind_hits.get(kind, 0)) + 1
            else:
                self._misses += 1
                kind = self._kind(key)
                self._kind_misses[kind] = int(self._kind_misses.get(kind, 0)) + 1
            return packet

    def put(self, key: tuple[Any, ...], packet: Any) -> None:
        if self.max_bytes <= 0:
            return
        with self._lock:
            self._puts += 1
            kind = self._kind(key)
            self._kind_puts[kind] = int(self._kind_puts.get(kind, 0)) + 1
            previous = self._items.pop(key, None)
            if previous is not None:
                self._bytes -= int(previous.cache_bytes)
            self._items[key] = packet
            self._bytes += int(packet.cache_bytes)
            self._trim()

    def invalidate_frames(self, frame_ids: Iterable[int]) -> None:
        wanted = {int(value) for value in frame_ids}
        if not wanted:
            return
        with self._lock:
            for key in list(self._items):
                kind = self._kind(key)
                frame_index = {"packet": 3, "auto-base": 2}.get(kind)
                if frame_index is None or len(key) <= frame_index:
                    continue
                try:
                    cached_frame = int(key[frame_index])
                except (TypeError, ValueError):
                    continue
                if cached_frame not in wanted:
                    continue
                packet = self._items.pop(key)
                self._bytes -= int(packet.cache_bytes)
                self._invalidations += 1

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
                "auto_base_hits": int(self._kind_hits.get("auto-base", 0)),
                "auto_base_misses": int(self._kind_misses.get("auto-base", 0)),
                "auto_base_puts": int(self._kind_puts.get("auto-base", 0)),
                "packet_hits": int(self._kind_hits.get("packet", 0)),
                "packet_misses": int(self._kind_misses.get("packet", 0)),
                "packet_puts": int(self._kind_puts.get("packet", 0)),
            }
            if reset:
                self._hits = 0
                self._misses = 0
                self._puts = 0
                self._evictions = 0
                self._invalidations = 0
                self._kind_hits.clear()
                self._kind_misses.clear()
                self._kind_puts.clear()
            return result

    def _trim(self) -> None:
        while self._items and self._bytes > self.max_bytes:
            _, packet = self._items.popitem(last=False)
            self._bytes -= int(packet.cache_bytes)
            self._evictions += 1


class OverlayDataStore:
    """Thread-safe, compact annotation snapshot used by preview and export."""

    def __init__(self, *, packet_cache_bytes: int = 256 * 1024 * 1024):
        self._snapshot: OverlaySnapshot | None = None
        self._manual_snapshot: ManualOverlaySnapshot | None = None
        self._lock = threading.RLock()
        self.packet_cache = PacketLruCache(packet_cache_bytes)
        self._dirty_layers: dict[str, int] = {
            "auto": 0,
            "manual": 0,
            "match": 0,
            "selection": 0,
            "static": 0,
            "hud": 0,
            "trail": 0,
        }

    @property
    def revision(self) -> int:
        with self._lock:
            return int(self._snapshot.revision) if self._snapshot is not None else -1

    @property
    def snapshot(self) -> OverlaySnapshot | None:
        with self._lock:
            return self._snapshot

    @property
    def layer_versions(self) -> dict[str, int]:
        with self._lock:
            return dict(self._dirty_layers)

    def clear(self) -> None:
        """Drop every retained annotation snapshot and packet for the current bout."""
        with self._lock:
            self._snapshot = None
            self._manual_snapshot = None
            for name in tuple(self._dirty_layers):
                self._dirty_layers[name] = int(self._dirty_layers.get(name, 0)) + 1
            self.packet_cache.clear()

    def invalidate(self, *layers: str, frame_ids: Iterable[int] | None = None) -> None:
        with self._lock:
            names = layers or tuple(self._dirty_layers)
            for name in names:
                self._dirty_layers[name] = int(self._dirty_layers.get(name, 0)) + 1
            if frame_ids is None:
                self.packet_cache.clear()
            else:
                self.packet_cache.invalidate_frames(frame_ids)

    def rebuild(self, frame: pd.DataFrame, *, revision: int) -> OverlaySnapshot:
        snapshot = self.compile_dataframe(frame, revision=revision)
        self.install_snapshot(snapshot)
        return snapshot

    def install_snapshot(
        self,
        snapshot: OverlaySnapshot,
        manual_snapshot: ManualOverlaySnapshot | None = None,
    ) -> None:
        with self._lock:
            self._snapshot = snapshot
            if manual_snapshot is not None:
                self._manual_snapshot = manual_snapshot
            self._dirty_layers["auto"] += 1
            if manual_snapshot is not None:
                self._dirty_layers["manual"] += 1
            self.packet_cache.clear()

    def install_manual_snapshot(self, snapshot: ManualOverlaySnapshot) -> None:
        with self._lock:
            self._manual_snapshot = snapshot
            self._dirty_layers["manual"] += 1
            self.packet_cache.clear()

    def snapshot_revision(self) -> int:
        with self._lock:
            return int(self._snapshot.revision) if self._snapshot is not None else -1

    def manual_snapshot_revision(self) -> int:
        with self._lock:
            return (
                int(self._manual_snapshot.revision)
                if self._manual_snapshot is not None
                else -1
            )

    def promote_snapshot_revision(self, revision: int) -> bool:
        """Advance an unchanged automatic snapshot without copying its arrays."""
        with self._lock:
            if self._snapshot is None:
                return False
            if int(self._snapshot.revision) != int(revision):
                self._snapshot = replace(self._snapshot, revision=int(revision))
            return True

    def promote_manual_snapshot_revision(self, revision: int) -> bool:
        """Advance an unchanged manual snapshot without recompiling its points."""
        with self._lock:
            if self._manual_snapshot is None:
                return False
            if int(self._manual_snapshot.revision) != int(revision):
                self._manual_snapshot = replace(
                    self._manual_snapshot,
                    revision=int(revision),
                )
            return True

    def frame_class_counts(self, frame_id: int) -> dict[str, int]:
        with self._lock:
            snapshot = self._snapshot
            if snapshot is None:
                return {}
            start, end = snapshot.bounds(int(frame_id))
            classes = snapshot.class_ids[start:end]
        counts = {}
        for index, count in enumerate(np.bincount(classes, minlength=len(snapshot.class_names))):
            name = snapshot.class_names[index]
            if name and count:
                counts[name] = counts.get(name, 0) + int(count)
        return counts

    @staticmethod
    def compile_manual_points(
        points_by_frame: Mapping[int, Sequence[Mapping[str, Any]]] | None,
        *,
        revision: int,
    ) -> ManualOverlaySnapshot:
        rows: list[tuple[int, float, float, int, str, int]] = []
        for raw_frame_id, points in dict(points_by_frame or {}).items():
            try:
                frame_id = max(1, int(raw_frame_id))
            except Exception:
                continue
            for point in points or ():
                try:
                    x = float(point.get("x", math.nan))
                    y = float(point.get("y", math.nan))
                except Exception:
                    continue
                if not (math.isfinite(x) and math.isfinite(y)):
                    continue
                cls = str(point.get("class", "") or "").strip().lower()
                class_code = int(
                    CLASS_BEE
                    if cls == "bee"
                    else CLASS_HORNET
                    if cls == "hornet"
                    else CLASS_OTHER
                )
                name = str(
                    point.get("manual_track_name")
                    or point.get("track_name")
                    or point.get("name")
                    or ""
                ).strip()
                try:
                    point_order = int(round(float(point.get("point_order", -1))))
                except Exception:
                    point_order = -1
                rows.append((frame_id, x, y, class_code, name, point_order))
        if not rows:
            return ManualOverlaySnapshot(
                revision=int(revision),
                min_frame=1,
                max_frame=1,
                frame_offsets=np.asarray([0, 0], dtype=np.int64),
                frame_ids=np.empty((0,), dtype=np.int32),
                xy=np.empty((0, 2), dtype=np.float32),
                class_codes=np.empty((0,), dtype=np.uint8),
                names=(),
                point_orders=np.empty((0,), dtype=np.int32),
            )
        rows.sort(key=lambda row: (row[0], row[4], row[5]))
        frame_ids = np.fromiter((row[0] for row in rows), dtype=np.int32, count=len(rows))
        xy = np.asarray([(row[1], row[2]) for row in rows], dtype=np.float32)
        class_codes = np.fromiter((row[3] for row in rows), dtype=np.uint8, count=len(rows))
        names = tuple(row[4] for row in rows)
        point_orders = np.fromiter((row[5] for row in rows), dtype=np.int32, count=len(rows))
        min_frame = max(1, int(frame_ids.min(initial=1)))
        max_frame = max(min_frame, int(frame_ids.max(initial=min_frame)))
        relative = frame_ids.astype(np.int64) - min_frame
        counts = np.bincount(relative, minlength=max_frame - min_frame + 1)
        frame_offsets = np.empty(len(counts) + 1, dtype=np.int64)
        frame_offsets[0] = 0
        np.cumsum(counts, out=frame_offsets[1:])
        return ManualOverlaySnapshot(
            revision=int(revision),
            min_frame=min_frame,
            max_frame=max_frame,
            frame_offsets=np.ascontiguousarray(frame_offsets),
            frame_ids=np.ascontiguousarray(frame_ids),
            xy=np.ascontiguousarray(xy),
            class_codes=np.ascontiguousarray(class_codes),
            names=names,
            point_orders=np.ascontiguousarray(point_orders),
        )

    @staticmethod
    def compile_dataframe(frame: pd.DataFrame, *, revision: int, cancelled=None) -> OverlaySnapshot:
        if frame is None or frame.empty:
            empty = np.empty((0,), dtype=np.int32)
            return OverlaySnapshot(
                revision=int(revision),
                min_frame=1,
                max_frame=1,
                frame_offsets=np.asarray([0, 0], dtype=np.int64),
                xywh=np.empty((0, 4), dtype=np.float32),
                track_ids=empty,
                class_codes=np.empty((0,), dtype=np.uint8),
                class_ids=empty,
                class_names=(),
                confidences=np.empty((0,), dtype=np.float32),
                flags=np.empty((0,), dtype=np.uint16),
                uid_hashes=np.empty((0,), dtype=np.uint64),
                frame_ids=empty,
            )

        if cancelled is not None and cancelled():
            raise InterruptedError()
        keep = np.ones(len(frame), dtype=bool)
        if "analysis_keep" in frame.columns:
            keep = pd.to_numeric(frame["analysis_keep"], errors="coerce").fillna(1).astype(int).eq(1).to_numpy()
        columns = ('frame', 'track_id', 'class', 'confidence', 'detected', 'x', 'y', 'w', 'h',
                   'is_first_frame', 'is_last_frame', 'source', 'position_source', 'manual_match_status',
                   'manual_binding_state', '_bind_derived', '_bind_manual_track', '_review_uid')
        data = frame.loc[keep, [column for column in columns if column in frame]]
        frame_ids = _numeric_array(data, "frame", dtype=np.int32, default=1)
        order = np.lexsort(
            (
                _numeric_array(data, "x", dtype=np.float32),
                _numeric_array(data, "track_id", dtype=np.int32, default=-1),
                frame_ids,
            )
        )
        frame_ids = np.ascontiguousarray(frame_ids[order])
        xywh = np.column_stack(
            [
                _numeric_array(data, "x", dtype=np.float32),
                _numeric_array(data, "y", dtype=np.float32),
                _numeric_array(data, "w", dtype=np.float32),
                _numeric_array(data, "h", dtype=np.float32),
            ]
        )[order]
        track_ids = _numeric_array(data, "track_id", dtype=np.int32, default=-1)[order]
        class_ids, class_names = pd.factorize(_string_array(data, "class"))
        class_codes = _class_codes(class_names)[class_ids[order]]
        confidences = _numeric_array(data, "confidence", dtype=np.float32, default=math.nan)[order]
        detected = _numeric_array(data, "detected", dtype=np.int16, default=0)[order]
        first = _numeric_array(data, "is_first_frame", dtype=np.int16, default=0)[order]
        last = _numeric_array(data, "is_last_frame", dtype=np.int16, default=0)[order]
        def text_flags(column, *predicates):
            codes, values = pd.factorize(_string_array(data, column))
            values = [value.lower() for value in values]
            return [np.asarray([test(value) for value in values], dtype=bool)[codes[order]]
                    for test in predicates]

        if cancelled is not None and cancelled():
            raise InterruptedError()
        source_interp, = text_flags('source', lambda name: 'interp' in name)
        position_interp, = text_flags('position_source', lambda name: 'interp' in name)
        manual_hornet, manual_final = text_flags('manual_match_status',
                                                 lambda name: name == 'manual_hornet',
                                                 lambda name: name == 'matched_final')
        binding_final, = text_flags('manual_binding_state', lambda name: name == 'final')
        bind_derived = _numeric_array(data, "_bind_derived", dtype=np.int16, default=0)[order]
        legacy_bind_class = (bind_derived != 0) & (class_codes == CLASS_OTHER)
        if legacy_bind_class.any():
            is_hornet, = text_flags('_bind_manual_track', lambda name: 'hornet' in name)
            class_codes[legacy_bind_class & is_hornet] = CLASS_HORNET
            class_codes[legacy_bind_class & ~is_hornet] = CLASS_BEE
        flags = np.zeros(len(data), dtype=np.uint16)
        flags[detected != 0] |= FLAG_DETECTED
        pose_interp, = text_flags('pose_review',lambda name: 'interpolated' in name)
        state_interp, = text_flags('state',lambda name: 'interp' in name)
        interpolated = source_interp | position_interp | pose_interp | state_interp
        for name in ('interpolated','is_interpolated'):
            if name in data:
                interpolated |= _numeric_array(data,name,dtype=np.int16)[order]!=0
        flags[interpolated] |= FLAG_INTERPOLATED
        flags[first != 0] |= FLAG_FIRST
        flags[last != 0] |= FLAG_LAST
        # ``matched`` and ``source=manual_merge`` are historical provenance,
        # not proof that the current row is a reviewed Final result.  Live
        # Candidates are applied below through ``matched_uid_colors``.  Only
        # explicit persisted Final state (or a current derived Final row) may
        # receive Final geometry.
        flags[manual_hornet] |= FLAG_MATCHED
        persisted_final = binding_final | manual_final
        flags[persisted_final] |= FLAG_MATCHED | FLAG_MERGE_FINAL
        flags[bind_derived != 0] |= (
            FLAG_MATCHED | FLAG_MERGE_FINAL | FLAG_BIND_DERIVED
        )
        uid_values = _string_array(data, "_review_uid")[order]
        uid_hashes = np.empty(len(uid_values), dtype=np.uint64)
        for start in range(0, len(uid_values), 32_768):
            if cancelled is not None and cancelled():
                raise InterruptedError()
            block = uid_values[start:start + 32_768]
            uid_hashes[start:start + len(block)] = np.fromiter(map(_uid_hash_int, block), dtype=np.uint64, count=len(block))

        min_frame = max(1, int(frame_ids.min(initial=1)))
        max_frame = max(min_frame, int(frame_ids.max(initial=min_frame)))
        relative = np.clip(frame_ids.astype(np.int64) - min_frame, 0, max_frame - min_frame)
        counts = np.bincount(relative, minlength=max_frame - min_frame + 1)
        frame_offsets = np.empty(len(counts) + 1, dtype=np.int64)
        frame_offsets[0] = 0
        np.cumsum(counts, out=frame_offsets[1:])
        return OverlaySnapshot(
            revision=int(revision),
            min_frame=min_frame,
            max_frame=max_frame,
            frame_offsets=np.ascontiguousarray(frame_offsets),
            xywh=np.ascontiguousarray(xywh, dtype=np.float32),
            track_ids=np.ascontiguousarray(track_ids, dtype=np.int32),
            class_codes=np.ascontiguousarray(class_codes, dtype=np.uint8),
            class_ids=np.ascontiguousarray(class_ids[order], dtype=np.int32),
            class_names=tuple(str(name).strip().casefold() for name in class_names),
            confidences=np.ascontiguousarray(confidences, dtype=np.float32),
            flags=np.ascontiguousarray(flags, dtype=np.uint16),
            uid_hashes=np.ascontiguousarray(uid_hashes, dtype=np.uint64),
            frame_ids=np.ascontiguousarray(frame_ids, dtype=np.int32),
        )

    def build_packet(
        self,
        frame_id: int,
        *,
        generation: int,
        image_size: tuple[int, int],
        style: OverlayStyle,
        selected_uid_hashes: Iterable[int] = (),
        selected_track_ids: Iterable[int] = (),
        dynamic_items: Sequence[Mapping[str, Any]] = (),
        manual_points: Sequence[Mapping[str, Any]] | None = None,
        selected_manual_keys: Iterable[tuple[str, int | None, int | None]] = (),
        manual_id_colors: Mapping[str, Sequence[int]] | None = None,
        trails: Sequence[Mapping[str, Any]] = (),
        trail_geometry: Any | None = None,
        use_snapshot: bool = True,
        matched_uid_colors: Mapping[int, Sequence[int]] | None = None,
        authoritative_binding_final_uid_hashes: Iterable[int] | None = None,
        cache_token: Any | None = None,
        hidden_track_ids: Iterable[int] = (),
    ) -> FrameOverlayPacket:
        with self._lock:
            snapshot = self._snapshot
            manual_snapshot = self._manual_snapshot
            layer_key = tuple(sorted(self._dirty_layers.items()))
        hidden_tracks = frozenset(int(value) for value in hidden_track_ids)
        selected = frozenset(int(value) for value in selected_uid_hashes)
        selected_tracks = frozenset(int(value) for value in selected_track_ids)
        selected_manual = frozenset(
            (
                str(name),
                -1 if frame is None else int(frame),
                -1 if order is None else int(order),
            )
            for name, frame, order in selected_manual_keys
        )
        manual_colors = {
            str(name): tuple(max(0, min(255, int(part))) for part in list(color)[:3])
            for name, color in dict(manual_id_colors or {}).items()
        }
        match_colors = {
            int(key): tuple(int(part) for part in list(value)[:4])
            for key, value in dict(matched_uid_colors or {}).items()
        }
        authoritative_final_hashes = (
            None
            if authoritative_binding_final_uid_hashes is None
            else frozenset(
                int(value) for value in authoritative_binding_final_uid_hashes
            )
        )
        has_precompiled_trails = bool(
            trail_geometry is not None
            and (int(len(getattr(trail_geometry, "segments", ()))) > 0
                 or bool(getattr(trail_geometry, 'shader_batches', ()))
                 or bool(getattr(trail_geometry, 'ribbon_batches', ())))
        )
        cache_key = (
            "packet",
            snapshot.revision if snapshot is not None else -1,
            cache_token,
            int(frame_id),
            hidden_tracks,
            style.cache_key(),
            selected,
            selected_tracks,
            layer_key,
            len(dynamic_items),
            -1 if manual_points is None else len(manual_points),
            selected_manual,
            tuple(sorted(manual_colors.items())),
            len(trails),
            int(len(getattr(trail_geometry, "segments", ()))) if trail_geometry is not None else 0,
            tuple(batch.key for batch in getattr(trail_geometry, 'shader_batches', ())),
            tuple(batch.geometry_key for batch in getattr(trail_geometry, 'ribbon_batches', ())),
            tuple(int(value) for value in image_size),
            bool(use_snapshot),
            tuple(sorted(match_colors.items())),
            (
                None
                if authoritative_final_hashes is None
                else tuple(sorted(authoritative_final_hashes))
            ),
        )
        packet_cacheable = bool(
            (
                use_snapshot
                and not dynamic_items
                and manual_points is None
                and not trails
                and not has_precompiled_trails
            )
            or cache_token is not None
        )
        if packet_cacheable:
            cached = self.packet_cache.get(cache_key)
            if isinstance(cached, FrameOverlayPacket):
                return FrameOverlayPacket(
                    **{name: getattr(cached, name) for name in cached.__dataclass_fields__ if name != "generation"},
                    generation=int(generation),
                )

        names = np.empty(0,dtype=object)
        auto_layer: AutoOverlayLayer | None = None
        if snapshot is None or not use_snapshot:
            base_xywh = np.empty((0, 4), dtype=np.float32)
            track_ids = np.empty((0,), dtype=np.int32)
            classes = np.empty((0,), dtype=np.uint8)
            confidences = np.empty((0,), dtype=np.float32)
            flags = np.empty((0,), dtype=np.uint16)
            hashes = np.empty((0,), dtype=np.uint64)
            try:
                revision = int(
                    cache_token[0]
                    if isinstance(cache_token, (tuple, list)) and cache_token
                    else cache_token
                )
            except (TypeError, ValueError):
                revision = -1
        elif not dynamic_items and authoritative_final_hashes is None and not hidden_tracks:
            auto_key = (
                "auto-base",
                int(snapshot.revision),
                int(frame_id),
                style.cache_key(),
                int(dict(layer_key).get("auto", 0)),
            )
            cached_layer = self.packet_cache.get(auto_key)
            if isinstance(cached_layer, AutoOverlayLayer):
                auto_layer = cached_layer
            else:
                auto_layer = build_auto_overlay_layer(snapshot, int(frame_id), style)
                self.packet_cache.put(auto_key, auto_layer)
            base_xywh = np.empty((0, 4), dtype=np.float32)
            track_ids = auto_layer.track_ids
            classes = auto_layer.class_codes
            confidences = auto_layer.confidences
            flags = auto_layer.flags.copy()
            hashes = auto_layer.uid_hashes
            revision = auto_layer.revision
        else:
            start, end = snapshot.bounds(int(frame_id))
            base_xywh = snapshot.xywh[start:end]
            track_ids = snapshot.track_ids[start:end]
            classes = snapshot.class_codes[start:end]
            names = np.asarray(snapshot.class_names,dtype=object)[snapshot.class_ids[start:end]]
            confidences = snapshot.confidences[start:end]
            flags = snapshot.flags[start:end].copy()
            hashes = snapshot.uid_hashes[start:end]
            revision = snapshot.revision

        if selected and hashes.size:
            flags[np.isin(hashes, np.fromiter(selected, dtype=np.uint64))] |= FLAG_SELECTED
        if selected_tracks and track_ids.size:
            flags[
                np.isin(
                    track_ids,
                    np.fromiter(selected_tracks, dtype=np.int32),
                )
            ] |= FLAG_SELECTED
        if match_colors and hashes.size:
            matched_hashes = np.fromiter(match_colors, dtype=np.uint64)
            flags[np.isin(hashes, matched_hashes)] |= FLAG_MATCHED

        if dynamic_items:
            dyn = records_to_arrays(dynamic_items)
            if selected:
                dyn['flags'][np.isin(dyn['uid_hashes'], np.fromiter(selected, dtype=np.uint64))] |= FLAG_SELECTED
            base_xywh = np.concatenate((base_xywh, dyn["xywh"]), axis=0)
            track_ids = np.concatenate((track_ids, dyn["track_ids"]))
            classes = np.concatenate((classes, dyn["class_codes"]))
            confidences = np.concatenate((confidences, dyn["confidences"]))
            flags = np.concatenate((flags, dyn["flags"]))
            hashes = np.concatenate((hashes, dyn["uid_hashes"]))
            order = merge_original_first_order(flags)
            base_xywh = base_xywh[order]
            track_ids = track_ids[order]
            classes = classes[order]
            names = np.concatenate((names,[str(item.get("class","")).strip().casefold() for item in dynamic_items]))[order]
            confidences = confidences[order]
            flags = flags[order]
            hashes = hashes[order]

        if hidden_tracks and track_ids.size:
            keep = ~np.isin(track_ids, list(hidden_tracks))
            base_xywh, track_ids, classes = base_xywh[keep], track_ids[keep], classes[keep]
            names = names[keep]
            confidences, flags, hashes = confidences[keep], flags[keep], hashes[keep]

        if authoritative_final_hashes is not None and hashes.size:
            bind_derived = (flags & FLAG_BIND_DERIVED) != 0
            if authoritative_final_hashes:
                allowed_hashes = np.fromiter(
                    authoritative_final_hashes,
                    dtype=np.uint64,
                )
                invalid_bind_final = bind_derived & ~np.isin(
                    hashes,
                    allowed_hashes,
                )
            else:
                invalid_bind_final = bind_derived
            if invalid_bind_final.any():
                keep = ~invalid_bind_final
                base_xywh = base_xywh[keep]
                track_ids = track_ids[keep]
                classes = classes[keep]
                names = names[keep]
                confidences = confidences[keep]
                flags = flags[keep]
                hashes = hashes[keep]

        if not style.show_track_ends:
            flags &= np.uint16(~(FLAG_FIRST | FLAG_LAST))
        if auto_layer is not None:
            centers = auto_layer.centers
            rects = auto_layer.rects
            colors = auto_layer.colors
            widths = auto_layer.widths.copy()
            text: list[TextInstance] = list(auto_layer.text)
        else:
            centers = np.ascontiguousarray(base_xywh[:, :2], dtype=np.float32)
            rects = np.empty_like(base_xywh, dtype=np.float32)
            if base_xywh.size:
                rects[:, 0] = base_xywh[:, 0] - base_xywh[:, 2] * 0.5
                rects[:, 1] = base_xywh[:, 1] - base_xywh[:, 3] * 0.5
                rects[:, 2] = base_xywh[:, 0] + base_xywh[:, 2] * 0.5
                rects[:, 3] = base_xywh[:, 1] + base_xywh[:, 3] * 0.5
            colors = colors_for_annotations(classes, flags, style, names)
            widths = np.full(len(rects), max(0.0, float(style.box_width)), dtype=np.float32)
            apply_marker_box_styles(track_ids, flags, style, colors, widths)
            widths[(flags & FLAG_MERGE_FINAL) != 0] *= 2.0
            text = build_auto_text_instances(
                rects,
                track_ids,
                confidences,
                flags,
                colors,
                style,
            )
        if not style.show_track_ends:
            flags &= np.uint16(~FLAG_INTERPOLATED)
        candidate_outline = (
            ((flags & FLAG_MATCHED) != 0)
            & ((flags & FLAG_MERGE_FINAL) == 0)
        )
        widths[candidate_outline] *= 2.0
        diagonal_colors = colors.copy()
        if match_colors and hashes.size:
            for matched_hash, raw_color in match_colors.items():
                rgba = list(raw_color)
                if len(rgba) < 4:
                    rgba.append(255)
                diagonal_colors[hashes == np.uint64(matched_hash)] = np.asarray(rgba[:4], dtype=np.uint8)
        merge_original = (flags & FLAG_MERGE_ORIGINAL) != 0
        flags[merge_original] &= np.uint16(~int(FLAG_SELECTED) & 0xFFFF)
        widths[merge_original] = np.minimum(widths[merge_original], 1.0)
        widths[(flags & FLAG_SELECTED) != 0] = np.maximum(widths[(flags & FLAG_SELECTED) != 0], 3.0)
        point_fill_colors = np.zeros((len(rects), 4), dtype=np.uint8)
        if style.point_fill and len(rects):
            fill_alpha = max(0, min(255, int(style.point_fill_rgba[3])))
            if style.point_fill_use_id:
                for index, track_id in enumerate(track_ids.tolist()):
                    rgb = style.id_colors.get(int(track_id))
                    if rgb is None:
                        rgb = deterministic_track_rgb(int(track_id))
                    point_fill_colors[index] = np.asarray(
                        (int(rgb[0]), int(rgb[1]), int(rgb[2]), fill_alpha),
                        dtype=np.uint8,
                    )
            else:
                point_fill_colors[:] = np.asarray(style.point_fill_rgba, dtype=np.uint8)

        if manual_points is None and manual_snapshot is not None:
            manual_xy, manual_rgba, manual_sizes, manual_shapes, manual_flags, manual_text = pack_manual_snapshot(
                manual_snapshot,
                int(frame_id),
                style=style,
                selected_keys=selected_manual,
                id_colors=manual_colors,
            )
        else:
            manual_xy, manual_rgba, manual_sizes, manual_shapes, manual_flags, manual_text = pack_manual_points(
                manual_points or (),
                style=style,
            )
        text.extend(manual_text)
        from rendering.trail_ribbon import ribbons_from_trails
        ribbon_batches = tuple(getattr(trail_geometry, 'ribbon_batches', ()))
        if trail_geometry is None:
            ribbon_batches = ribbons_from_trails(trails)
        if ribbon_batches or trail_geometry is None:
            # Trajectories use a separate coverage channel. Legacy stroke arrays
            # remain available for axes, tracking boxes and other independent lines.
            trail_xy, trail_rgba, trail_widths, trail_styles, trail_offsets = pack_trails(())
        else:
            trail_xy = np.ascontiguousarray(
                getattr(trail_geometry, "segments", np.empty((0, 4))),
                dtype=np.float32,
            ).reshape((-1, 4))
            trail_rgba = np.ascontiguousarray(
                getattr(trail_geometry, "colors", np.empty((0, 4))),
                dtype=np.uint8,
            ).reshape((-1, 4))
            trail_widths = np.ascontiguousarray(
                getattr(trail_geometry, "widths", np.empty((0,))),
                dtype=np.float32,
            )
            trail_styles = np.ascontiguousarray(
                getattr(trail_geometry, "styles", np.zeros(len(trail_xy))),
                dtype=np.uint8,
            )
            trail_offsets = np.ascontiguousarray(getattr(trail_geometry,'offsets',()), dtype=np.float32)
            if len(trail_offsets) != len(trail_xy):trail_offsets = segment_offsets(trail_xy)
            if not (
                len(trail_xy)
                == len(trail_rgba)
                == len(trail_widths)
                == len(trail_styles)
            ):
                raise ValueError("Precompiled Trail geometry arrays have inconsistent lengths.")
        cache_bytes = sum(
            array.nbytes
            for array in (
                rects,
                centers,
                colors,
                diagonal_colors,
                widths,
                flags,
                track_ids,
                classes,
                hashes,
                confidences,
                point_fill_colors,
                manual_xy,
                manual_rgba,
                manual_sizes,
                manual_shapes,
                manual_flags,
                trail_xy,
                trail_rgba,
                trail_widths,
                trail_styles,
                trail_offsets,
            )
        ) + sum(len(item.text.encode("utf-8")) + 64 for item in text)
        cache_bytes += sum(batch.cache_bytes for batch in ribbon_batches)
        packet = FrameOverlayPacket(
            frame_id=int(frame_id),
            generation=int(generation),
            revision=int(revision),
            image_size=(max(1, int(image_size[0])), max(1, int(image_size[1]))),
            rects=np.ascontiguousarray(rects, dtype=np.float32),
            centers=centers,
            colors=np.ascontiguousarray(colors, dtype=np.uint8),
            diagonal_colors=np.ascontiguousarray(diagonal_colors, dtype=np.uint8),
            widths=np.ascontiguousarray(widths, dtype=np.float32),
            flags=np.ascontiguousarray(flags, dtype=np.uint16),
            track_ids=np.ascontiguousarray(track_ids, dtype=np.int32),
            class_codes=np.ascontiguousarray(classes, dtype=np.uint8),
            uid_hashes=np.ascontiguousarray(hashes, dtype=np.uint64),
            confidences=np.ascontiguousarray(confidences, dtype=np.float32),
            marker_mode=str(style.marker_mode),
            point_size=float(style.point_size),
            point_fill_colors=np.ascontiguousarray(point_fill_colors, dtype=np.uint8),
            selected_alpha=max(0, min(255, int(style.selected_alpha))),
            text=tuple(text),
            manual_points=manual_xy,
            manual_colors=manual_rgba,
            manual_sizes=manual_sizes,
            manual_shapes=manual_shapes,
            manual_flags=manual_flags,
            trail_segments=trail_xy,
            trail_colors=trail_rgba,
            trail_widths=trail_widths,
            trail_styles=trail_styles,
            trail_offsets=trail_offsets,
            shader_trails=tuple(getattr(trail_geometry, 'shader_batches', ())),
            shader_trail_to_source=getattr(trail_geometry, 'shader_to_source', None),
            ribbon_batches=ribbon_batches,
            cache_bytes=int(cache_bytes),
        )
        if packet_cacheable:
            self.packet_cache.put(cache_key, packet)
        return packet


def track_text_instances(rect, track_id, confidence, flags, color, style, *, id_label=None, id_rgb=None):
    if not style.show_ids and not style.show_confidence and not style.track_labels:
        return []
    left, top, right, bottom = map(float, rect)
    original = bool(flags & int(FLAG_MERGE_ORIGINAL | FLAG_RAW_DISCARDED))
    dimmed = bool(flags & int(FLAG_PREVIEW_DIM))
    id_rgb = id_rgb or style.id_colors.get(track_id) or deterministic_track_rgb(track_id)
    outline = style.id_outline_rgba
    if dimmed:
        outline = (*outline[:3], int(outline[3] * .3))
    text = []

    def append(kind, value, rgba, *, size, weight, stroke, outline_rgba=outline,
               italic=False, runs=(), line=0, line_count=1):
        placement = style.text_placements.get(kind, TEXT_PLACEMENTS[kind])
        anchor, dx, dy = placement
        _, align_x, align_y, down = TEXT_ANCHORS[anchor]
        x = left + (right - left) * align_x
        if kind == 'id' and original and placement == TEXT_PLACEMENTS['id']:
            x, dx = right, 2.
        if down is None:
            baseline = size * (2. / 3.)
            line_offset = (line - (line_count - 1) / 2.) * size * 1.55
        else:
            baseline = size * (4. / 3.) + 3. if down else -3.
            line_offset = (line if down else line - line_count + 1) * size * 1.55
        text.append(TextInstance(
            x=x, y=top + (bottom - top) * align_y, text=value, rgba=rgba, size=size, weight=weight,
            outline_rgba=outline_rgba, outline_width=stroke, screen_offset_x=dx,
            screen_offset_y=dy + baseline + line_offset, italic=italic, align_x=align_x, runs=runs,
        ))

    size, weight, stroke = style.id_font_size, style.id_font_weight, style.id_outline_width
    id_rgba = (*id_rgb, 76 if dimmed else 255)
    if style.show_ids:
        if id_label is None:
            id_label = f'{track_id:03d}' if 0 <= track_id < 1_000_000 else str(track_id)
            if flags & int(FLAG_PREVIEW_ESTIMATE):
                id_label += ' ~'
            elif flags & int(FLAG_PREVIEW_RECOVERED):
                id_label += ' R'
        append('id', id_label, (0, 0, 0, 255) if original else id_rgba, size=size, weight=weight,
               stroke=max(.5, stroke) if original else stroke,
               outline_rgba=(255, 255, 255, 220) if original else outline,
               italic=bool(flags & int(FLAG_RAW_ID)))
    if not original and (label := style.track_labels.get(track_id)):
        lines = label_lines(label, weight)
        for index, runs in enumerate(lines):
            if runs:
                append('label', ''.join(part for part, _, _ in runs), id_rgba, size=size,
                       weight=weight, stroke=stroke, runs=runs, line=index, line_count=len(lines))
    if style.show_confidence and not original and flags & int(FLAG_DETECTED) and math.isfinite(confidence):
        append('confidence', f'{confidence:.2f}%', tuple(map(int, color)),
               size=max(8., size * .82), weight=400, stroke=stroke * .75)
    return text


def build_auto_text_instances(rects, track_ids, confidences, flags, colors, style: OverlayStyle) -> list[TextInstance]:
    if not style.show_ids and not style.show_confidence and not style.track_labels:
        return []
    return [text for rect, tid, confidence, flag, color in zip(rects, track_ids, confidences, flags, colors)
            for text in track_text_instances(rect, int(tid), float(confidence), int(flag), color, style)]


def build_auto_overlay_layer(
    snapshot: OverlaySnapshot,
    frame_id: int,
    style: OverlayStyle,
) -> AutoOverlayLayer:
    start, end = snapshot.bounds(int(frame_id))
    flags = snapshot.flags[start:end]
    order = merge_original_first_order(flags)
    xywh = snapshot.xywh[start:end][order]
    track_ids = snapshot.track_ids[start:end][order]
    classes = snapshot.class_codes[start:end][order]
    confidences = snapshot.confidences[start:end][order]
    flags = flags[order]
    hashes = snapshot.uid_hashes[start:end][order]
    centers = np.ascontiguousarray(xywh[:, :2], dtype=np.float32)
    rects = np.empty_like(xywh, dtype=np.float32)
    if xywh.size:
        rects[:, 0] = xywh[:, 0] - xywh[:, 2] * 0.5
        rects[:, 1] = xywh[:, 1] - xywh[:, 3] * 0.5
        rects[:, 2] = xywh[:, 0] + xywh[:, 2] * 0.5
        rects[:, 3] = xywh[:, 1] + xywh[:, 3] * 0.5
    names = np.asarray(snapshot.class_names,dtype=object)[snapshot.class_ids[start:end][order]]
    colors = colors_for_annotations(classes, flags, style, names)
    widths = np.full(len(rects), max(0.0, float(style.box_width)), dtype=np.float32)
    apply_marker_box_styles(track_ids, flags, style, colors, widths)
    widths[(flags & FLAG_MERGE_ORIGINAL) != 0] = np.minimum(
        widths[(flags & FLAG_MERGE_ORIGINAL) != 0],
        1.0,
    )
    widths[(flags & FLAG_MERGE_FINAL) != 0] *= 2.0
    text = tuple(
        build_auto_text_instances(
            rects,
            track_ids,
            confidences,
            flags,
            colors,
            style,
        )
    )
    cache_bytes = sum(
        array.nbytes
        for array in (
            rects,
            centers,
            colors,
            widths,
            flags,
            track_ids,
            classes,
            hashes,
            confidences,
        )
    ) + sum(len(item.text.encode("utf-8")) + 64 for item in text)
    return AutoOverlayLayer(
        frame_id=int(frame_id),
        revision=int(snapshot.revision),
        rects=np.ascontiguousarray(rects, dtype=np.float32),
        centers=centers,
        colors=np.ascontiguousarray(colors, dtype=np.uint8),
        widths=np.ascontiguousarray(widths, dtype=np.float32),
        flags=np.ascontiguousarray(flags, dtype=np.uint16),
        track_ids=np.ascontiguousarray(track_ids, dtype=np.int32),
        class_codes=np.ascontiguousarray(classes, dtype=np.uint8),
        uid_hashes=np.ascontiguousarray(hashes, dtype=np.uint64),
        confidences=np.ascontiguousarray(confidences, dtype=np.float32),
        text=text,
        cache_bytes=int(cache_bytes),
    )


def merge_original_first_order(flags: np.ndarray) -> np.ndarray:
    """Return a stable draw order with diagnostic pre-merge rows underneath."""
    if len(flags) <= 1:
        return np.arange(len(flags), dtype=np.int64)
    rank = ((np.asarray(flags, dtype=np.uint16) & FLAG_MERGE_ORIGINAL) == 0).astype(np.uint8)
    return np.argsort(rank, kind="stable")


@lru_cache(maxsize=8192)
def deterministic_track_rgb(track_id: int) -> tuple[int, int, int]:
    import colorsys
    first = ((255,240,0), (41,226,74), (64,194,255), (255,72,78), (255,144,20),
             (227,83,248), (8,224,192), (255,82,160))
    i = int(track_id) - 1
    if 0 <= i < len(first):
        return first[i]
    hue = ((i-len(first))*0.61803398875 + 0.62) % 1.0
    rgb = colorsys.hsv_to_rgb(hue, (0.87,0.65,0.78)[i%3], (0.91,1.)[i%2])
    return tuple(round(255*v) for v in rgb)


def apply_marker_box_styles(track_ids, flags, style, colors, widths):
    if style.marker_mode != 'box' or not style.box_styles:
        return
    regular = (flags & (FLAG_MERGE_ORIGINAL | FLAG_RAW_DISCARDED)) == 0
    for track_id, (rgb, width) in style.box_styles.items():
        mask = regular & (track_ids == track_id)
        if rgb is not None:
            colors[mask, :3] = rgb
        if width is not None:
            widths[mask] = width


def is_interpolated(item):
    return AnnotationSession._row_is_interpolated(item) or 'interpolated' in str(item.get('pose_review',''))


def corner_segments(vertices):
    for i,start in enumerate(vertices):
        for end in (vertices[i-1],vertices[(i+1)%4]):
            yield start,start+(end-start)*.2


def colors_for_annotations(classes: np.ndarray, flags: np.ndarray, style: OverlayStyle, names=None) -> np.ndarray:
    colors = np.tile(_rgba(style.other_rgba, (255, 255, 255, 255)), (len(classes), 1))
    if names is None:
        names = np.asarray(['','bee','hornet'],dtype=object)[classes]
    for name,rgb in style.class_colors.items():
        colors[names==name] = _rgba(rgb,style.other_rgba)
    original = (flags & FLAG_MERGE_ORIGINAL) != 0
    colors[original] = np.asarray((0, 0, 0, 255), dtype=np.uint8)
    colors[(flags & FLAG_RAW_DISCARDED) != 0] = np.asarray((0,0,0,255),dtype=np.uint8)
    estimated = ((flags & FLAG_PREVIEW_ESTIMATE)!=0) & ((flags & FLAG_INTERPOLATED)==0)
    colors[estimated] = _rgba(style.interpolated_rgba, (70,130,255,255))
    colors[(flags & FLAG_PREVIEW_DIM) != 0,3] = (colors[(flags & FLAG_PREVIEW_DIM) != 0,3] * 0.3).astype(np.uint8)
    return np.ascontiguousarray(colors, dtype=np.uint8)


def records_to_arrays(items: Sequence[Mapping[str, Any]]) -> dict[str, np.ndarray]:
    xywh = np.empty((len(items), 4), dtype=np.float32)
    track_ids = np.empty((len(items),), dtype=np.int32)
    class_codes = np.empty((len(items),), dtype=np.uint8)
    confidences = np.empty((len(items),), dtype=np.float32)
    flags = np.zeros((len(items),), dtype=np.uint16)
    hashes = np.empty((len(items),), dtype=np.uint64)
    for index, item in enumerate(items):
        xywh[index] = (
            float(item.get("x", 0.0) or 0.0),
            float(item.get("y", 0.0) or 0.0),
            float(item.get("w", 0.0) or 0.0),
            float(item.get("h", 0.0) or 0.0),
        )
        try:
            track_ids[index] = int(round(float(item.get("track_id", -1))))
        except Exception:
            track_ids[index] = -1
        cls = str(item.get("class", "") or "").strip().lower()
        class_codes[index] = CLASS_BEE if cls == "bee" else CLASS_HORNET if cls == "hornet" else CLASS_OTHER
        try:
            confidences[index] = float(item.get("confidence", math.nan))
        except Exception:
            confidences[index] = math.nan
        if bool(item.get("detected", False)):
            flags[index] |= FLAG_DETECTED
        if item.get('Source') == 'Raw' or item.get('_raw_id_label', False):
            flags[index] |= FLAG_RAW_ID
        if item.get('_preview_dim'):
            flags[index] |= FLAG_PREVIEW_DIM
        if item.get('_preview_discarded'):
            flags[index] |= FLAG_RAW_DISCARDED
        if str(item.get('_lab_marker','')).strip() == 'R':
            flags[index] |= FLAG_PREVIEW_RECOVERED
        if item.get('Source') and not item.get('detected', 1):
            flags[index] |= FLAG_PREVIEW_ESTIMATE
        if is_interpolated(item):
            flags[index] |= FLAG_INTERPOLATED
        if bool(item.get("is_first_frame", False)):
            flags[index] |= FLAG_FIRST
        if bool(item.get("is_last_frame", False)):
            flags[index] |= FLAG_LAST
        status = str(item.get("manual_match_status", "") or "").strip().lower()
        binding_state = str(item.get("manual_binding_state", "") or "").strip().lower()
        if (
            bool((safe_int(item.get("_binding_candidate_preview"), 0) == 1))
            or status == "matched_preview"
            or status == "manual_hornet"
        ):
            flags[index] |= FLAG_MATCHED
        if bool((safe_int(item.get("merge_original_preview"), 0) == 1)):
            flags[index] |= FLAG_MERGE_ORIGINAL
        if bool((safe_int(item.get("merge_final_preview"), 0) == 1)):
            flags[index] |= FLAG_MERGE_FINAL
        if binding_state == "final" or status == "matched_final":
            flags[index] |= FLAG_MATCHED | FLAG_MERGE_FINAL
        if bool((safe_int(item.get("_bind_derived"), 0) == 1)):
            flags[index] |= (
                FLAG_MATCHED | FLAG_MERGE_FINAL | FLAG_BIND_DERIVED
            )
        hashes[index] = uid_hash(item.get("_review_uid") or item.get("row_uid"))
    return {
        "xywh": xywh,
        "track_ids": track_ids,
        "class_codes": class_codes,
        "confidences": confidences,
        "flags": flags,
        "uid_hashes": hashes,
    }


def pack_manual_points(
    points: Sequence[Mapping[str, Any]],
    *,
    style: OverlayStyle,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[TextInstance]]:
    xy = np.empty((len(points), 2), dtype=np.float32)
    colors = np.empty((len(points), 4), dtype=np.uint8)
    sizes = np.full((len(points),), max(24.0, float(style.point_size) * 2.0), dtype=np.float32)
    shapes = np.zeros((len(points),), dtype=np.uint8)
    flags = np.zeros((len(points),), dtype=np.uint16)
    text: list[TextInstance] = []
    for index, point in enumerate(points):
        xy[index] = (float(point.get("x", 0.0) or 0.0), float(point.get("y", 0.0) or 0.0))
        cls = str(point.get("class", "") or "").strip().lower()
        raw_color = point.get("color")
        if isinstance(raw_color, (tuple, list)) and len(raw_color) >= 3:
            rgb = tuple(int(value) for value in raw_color[:3])
        else:
            identity = str(point.get("manual_track_name") or point.get("track_name") or "")
            stable = int.from_bytes(hashlib.blake2b(identity.encode("utf-8"), digest_size=4).digest(), "little")
            rgb = deterministic_track_rgb(stable)
        colors[index] = np.asarray((*rgb, 255), dtype=np.uint8)
        shapes[index] = 1 if cls == "hornet" else 0
        if bool(point.get("selected", False)):
            flags[index] |= np.uint16(FLAG_SELECTED)
        if style.show_ids:
            label = str(point.get("manual_track_name") or point.get("track_name") or "").strip()
            if label:
                text.append(
                    TextInstance(
                        x=float(xy[index, 0]),
                        y=float(xy[index, 1]),
                        text=label,
                        rgba=tuple(int(value) for value in colors[index]),
                        size=float(style.id_font_size),
                        weight=int(style.id_font_weight),
                        outline_rgba=tuple(int(value) for value in style.id_outline_rgba),
                        outline_width=float(style.id_outline_width),
                        screen_offset_x=8.0,
                        screen_offset_y=-8.0,
                    )
                )
    return xy, colors, sizes, shapes, flags, text


def pack_manual_snapshot(
    snapshot: ManualOverlaySnapshot,
    frame_id: int,
    *,
    style: OverlayStyle,
    selected_keys: frozenset[tuple[str, int, int]] = frozenset(),
    id_colors: Mapping[str, tuple[int, ...]] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[TextInstance]]:
    start, end = snapshot.bounds(int(frame_id))
    if start >= end:
        return (
            np.empty((0, 2), dtype=np.float32),
            np.empty((0, 4), dtype=np.uint8),
            np.empty((0,), dtype=np.float32),
            np.empty((0,), dtype=np.uint8),
            np.empty((0,), dtype=np.uint16),
            [],
        )
    xy = np.ascontiguousarray(snapshot.xy[start:end], dtype=np.float32)
    classes = snapshot.class_codes[start:end]
    names = snapshot.names[start:end]
    orders = snapshot.point_orders[start:end]
    count = int(end - start)
    colors = np.empty((count, 4), dtype=np.uint8)
    sizes = np.full((count,), max(24.0, float(style.point_size) * 2.0), dtype=np.float32)
    shapes = np.where(classes == CLASS_HORNET, 1, 0).astype(np.uint8, copy=False)
    flags = np.zeros((count,), dtype=np.uint16)
    text: list[TextInstance] = []
    color_map = dict(id_colors or {})
    for index, name in enumerate(names):
        rgb = color_map.get(str(name))
        if rgb is None or len(rgb) < 3:
            stable = int.from_bytes(
                hashlib.blake2b(str(name).encode("utf-8"), digest_size=4).digest(),
                "little",
            )
            rgb = deterministic_track_rgb(stable)
        colors[index] = np.asarray(
            (int(rgb[0]), int(rgb[1]), int(rgb[2]), 255),
            dtype=np.uint8,
        )
        key = (str(name), int(frame_id), int(orders[index]))
        if (
            key in selected_keys
            or (str(name), -1, -1) in selected_keys
            or (str(name), int(frame_id), -1) in selected_keys
        ):
            flags[index] |= np.uint16(FLAG_SELECTED)
        if style.show_ids and str(name):
            text.append(
                TextInstance(
                    x=float(xy[index, 0]),
                    y=float(xy[index, 1]),
                    text=str(name),
                    rgba=tuple(int(value) for value in colors[index]),
                    size=float(style.id_font_size),
                    weight=int(style.id_font_weight),
                    outline_rgba=tuple(int(value) for value in style.id_outline_rgba),
                    outline_width=float(style.id_outline_width),
                    screen_offset_x=8.0,
                    screen_offset_y=-8.0,
                )
            )
    return (
        xy,
        np.ascontiguousarray(colors),
        np.ascontiguousarray(sizes),
        np.ascontiguousarray(shapes),
        np.ascontiguousarray(flags),
        text,
    )


def pack_trails(
    trails: Sequence[Mapping[str, Any]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    from rendering.trail_overlay_store import _style_code
    segments: list[tuple[float, float, float, float]] = []
    colors: list[tuple[int, int, int, int]] = []
    widths: list[float] = []
    styles: list[int] = []
    offsets: list[float] = []
    for trail in trails:
        points = trail.get("points", ())
        if not isinstance(points, Sequence) or len(points) < 2:
            continue
        alpha = max(0, min(255, int(trail.get("alpha", 120) or 0)))
        raw_color = trail.get("color", (255, 255, 255))
        rgb = tuple(int(value) for value in list(raw_color)[:3])
        width = max(0.0, float(trail.get("thickness", 1.0) or 0.0))
        if alpha <= 0 or width <= 0:
            continue
        style = _style_code(trail.get('style') or ('dot' if trail.get('dotted') else 'solid'))
        offset = float(trail.get('offset',0))
        for left, right in zip(points[:-1], points[1:]):
            segments.append((float(left[0]), float(left[1]), float(right[0]), float(right[1])))
            colors.append((rgb[0], rgb[1], rgb[2], alpha))
            widths.append(width)
            styles.append(style)
            offsets.append(offset)
            offset += math.hypot(float(right[0])-float(left[0]),float(right[1])-float(left[1]))
    return (
        np.ascontiguousarray(segments, dtype=np.float32).reshape((-1, 4)),
        np.ascontiguousarray(colors, dtype=np.uint8).reshape((-1, 4)),
        np.ascontiguousarray(widths, dtype=np.float32),
        np.ascontiguousarray(styles, dtype=np.uint8),
        np.ascontiguousarray(offsets, dtype=np.float32),
    )
