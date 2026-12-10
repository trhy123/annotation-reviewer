"""Continuous trail attributes shared by the Qt and OpenGL coverage renderers.

The old dictionary API uses alpha in 0..255, even for the integer 1. Ribbon
attributes use straight RGBA in 0..1; premultiplication happens at the sample.
Each batch key identifies one entity/mode coverage group, not an alpha bucket.
Disconnected segments remain disconnected. Never infer a bridge from an ID.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, replace
import hashlib
from typing import Any

import numpy as np

RENDERER_SCHEMA = "trail-coverage-v2-source-phase"


@dataclass(frozen=True)
class RibbonBatch:
    key: tuple
    segments: np.ndarray
    rgba0: np.ndarray
    rgba1: np.ndarray
    widths: np.ndarray
    ages: np.ndarray
    offsets: np.ndarray
    styles: np.ndarray
    screen_space: bool = False
    geometry_key: Any = None
    phase_lengths: np.ndarray | None = None  # Source/reference arc length, unaffected by view transforms.

    @property
    def cache_bytes(self):
        return sum(a.nbytes for a in (self.segments, self.rgba0, self.rgba1,
                                      self.widths, self.ages, self.offsets, self.styles,
                                      self.phase_lengths) if a is not None)


def ribbon_phase_lengths(batch):
    """Pattern coordinates stay in the source/reference domain after projection."""
    lengths = getattr(batch, "phase_lengths", None)
    if lengths is None:
        xy = np.asarray(batch.segments, dtype=np.float64).reshape(-1, 4)
        return np.linalg.norm(xy[:, 2:] - xy[:, :2], axis=1)
    return np.asarray(lengths, dtype=np.float64).reshape(-1)


def _frozen(array, shape, dtype=np.float32):
    result = np.array(array, dtype=dtype, order="C", copy=True).reshape(shape)
    result.setflags(write=False)
    return result


def make_ribbon(key, segments, rgba0, rgba1, widths, ages, offsets, styles,
                *, screen_space=False, geometry_key=None, phase_lengths=None):
    xy = np.asarray(segments, dtype=float).reshape(-1, 4)
    n = len(xy)
    c0 = np.asarray(rgba0, dtype=float).reshape(n, 4)
    c1 = np.asarray(rgba1, dtype=float).reshape(n, 4)
    width = np.asarray(widths, dtype=float).reshape(n, 2)
    age = np.asarray(ages, dtype=float).reshape(n, 2)
    offset = np.asarray(offsets, dtype=float).reshape(n)
    style = np.asarray(styles).reshape(n)
    phase = (np.hypot(xy[:, 2] - xy[:, 0], xy[:, 3] - xy[:, 1])
             if phase_lengths is None else np.asarray(phase_lengths, dtype=float).reshape(n))
    valid = (np.isfinite(xy).all(axis=1) & np.isfinite(c0).all(axis=1)
             & np.isfinite(c1).all(axis=1) & np.isfinite(width).all(axis=1)
             & np.isfinite(age).all(axis=1) & np.isfinite(offset)
             & np.isfinite(phase) & (phase >= 0)
             & (np.maximum(width[:, 0], width[:, 1]) > 0))
    n = int(valid.sum())
    return RibbonBatch(tuple(key), _frozen(xy[valid], (n, 4)),
        _frozen(np.clip(c0[valid], 0, 1), (n, 4)),
        _frozen(np.clip(c1[valid], 0, 1), (n, 4)),
        _frozen(np.maximum(width[valid], 0), (n, 2)),
        _frozen(np.maximum(age[valid], 0), (n, 2)),
        _frozen(offset[valid], (n,)), _frozen(style[valid], (n,), np.uint8),
        bool(screen_space), geometry_key, _frozen(phase[valid], (n,)))


def ribbon_signature(batches):
    """Value signature: includes time, style and geometry, independent of identity."""
    digest = hashlib.blake2b(digest_size=16)
    digest.update(RENDERER_SCHEMA.encode())
    for batch in batches:
        digest.update(repr((batch.key, batch.screen_space)).encode())
        for value in (batch.segments, batch.rgba0, batch.rgba1, batch.widths,
                      batch.ages, batch.offsets, batch.styles, ribbon_phase_lengths(batch)):
            array = np.ascontiguousarray(value)
            digest.update(str((array.shape, array.dtype.str)).encode())
            digest.update(array.tobytes())
    return digest.digest()


def transform_ribbons(batches, matrix):
    if matrix is None:
        return tuple(batches)
    matrix = np.asarray(matrix, dtype=float).reshape(3, 3)
    result = []
    for batch in batches:
        if batch.screen_space:
            result.append(batch)
            continue
        xy = batch.segments.reshape(-1, 2)
        homogeneous = np.column_stack((xy, np.ones(len(xy)))) @ matrix.T
        with np.errstate(divide="ignore", invalid="ignore"):
            mapped = homogeneous[:, :2] / homogeneous[:, 2, None]
        denominators = homogeneous[:, 2].reshape(-1, 2)
        valid = ((np.abs(denominators).min(axis=1) > 1e-8)
                 & (denominators[:, 0] * denominators[:, 1] > 0))
        mapped.reshape(-1, 4)[~valid] = np.nan
        result.append(make_ribbon(batch.key, mapped.reshape(-1, 4), batch.rgba0,
            batch.rgba1, batch.widths, batch.ages, batch.offsets, batch.styles,
            geometry_key=(batch.geometry_key, tuple(matrix.ravel())),
            phase_lengths=ribbon_phase_lengths(batch)))
    return tuple(result)


def wave_join_ribbons(batches, matrix, width_scale):
    """Connect displaced wave caps at turns in physical output coordinates."""
    groups = {}
    for batch in batches:
        if np.any(batch.styles == 4):
            groups.setdefault(batch.key, []).append(batch)
    joins = []
    for key, source in groups.items():
        parts = transform_ribbons(source, matrix)
        xy = np.concatenate([part.segments for part in parts]).astype(float)
        widths = np.concatenate([part.widths for part in parts])
        ages = np.concatenate([part.ages for part in parts])
        styles = np.concatenate([part.styles for part in parts])
        offsets = np.concatenate([part.offsets for part in parts]).astype(float)
        phases = np.concatenate([ribbon_phase_lengths(part) for part in parts]).astype(float)
        vectors = xy[:, 2:] - xy[:, :2]
        lengths = np.linalg.norm(vectors, axis=1)
        # A real observation gap can share a position, but its time or
        # source arc-length phase must not be mistaken for a shared corner.
        connected = ((styles[:-1] == 4) & (styles[1:] == 4) &
                     (lengths[:-1] > 1e-9) & (lengths[1:] > 1e-9) &
                     (ages[:-1, 1] == ages[1:, 0]) &
                     np.all(np.abs(xy[:-1, 2:] - xy[1:, :2]) <= 1e-5, axis=1) &
                     np.isclose(offsets[:-1] + phases[:-1], offsets[1:], rtol=1e-7, atol=1e-5))
        a = np.flatnonzero(connected)
        if not len(a):
            continue
        b = a + 1
        n0 = vectors[a][:, [1, 0]] * (-1., 1.) / lengths[a, None]
        n1 = vectors[b][:, [1, 0]] * (-1., 1.) / lengths[b, None]
        w0, w1 = widths[a, 1], widths[b, 0]
        d0 = np.maximum(2., 2. * w0) * np.sin((offsets[a] + phases[a]) * (np.pi / 4.))
        d1 = np.maximum(2., 2. * w1) * np.sin(offsets[b] * (np.pi / 4.))
        start = xy[a, 2:] + (d0 * width_scale)[:, None] * n0
        end = xy[b, :2] + (d1 * width_scale)[:, None] * n1
        visible = np.any(np.abs(start - end) > 1e-5, axis=1)
        if visible.any():
            rgba0 = np.concatenate([part.rgba0 for part in parts])
            rgba1 = np.concatenate([part.rgba1 for part in parts])
            count = int(visible.sum())
            joins.append(make_ribbon(key, np.column_stack((start[visible], end[visible])),
                rgba1[a[visible]], rgba0[b[visible]], np.column_stack((w0, w1))[visible],
                np.column_stack((ages[a, 1], ages[b, 0]))[visible], np.zeros(count),
                np.zeros(count, np.uint8), screen_space=True))
    return tuple(joins)


def shader_group_key(batch):
    group = getattr(batch, "group_key", None)
    if group is not None:
        return tuple(group)
    # Compatibility for older callers. New producers explicitly set group_key.
    key = batch.key
    if len(key) == 4:
        return (key[1], batch.mode)
    if len(key) == 3:
        return (key[0], batch.mode)
    return (repr(key), batch.mode)


def ribbons_from_shader_batches(batches, frame):
    """Evaluate time at BOTH endpoints and clip crossing segments geometrically."""
    from rendering.trail_styles import trail_fade_distance
    result = []
    for batch in batches:
        data = np.asarray(batch.vertices, dtype=np.float64)
        if not len(data):
            continue
        spec = batch.spec
        if not spec.simple:
            lo, hi = ((-np.inf, float(frame)) if batch.mode == "before"
                      else (float(frame), np.inf))
            if spec.frame_limit is not None:
                limit = max(1., float(spec.frame_limit))
                if batch.mode == "before":
                    lo = float(frame) - limit
                else:
                    hi = float(frame) + limit
            f0, f1 = data[:, 4], data[:, 5]
            # A temporal boundary touching only an endpoint contributes no extra cap.
            valid = (np.maximum(f0, f1) > lo) & (np.minimum(f0, f1) < hi)
            valid |= (f1 == f0) & (f0 >= lo) & (f0 <= hi)
            data = data[valid]
            if not len(data):
                continue
            frames = data[:, 4:6]
            # Most spans are entirely visible. Only the intersections at the
            # time-window boundaries need geometry and arc-length updates.
            clipped_rows = np.any((frames < lo) | (frames > hi), axis=1)
            if np.any(clipped_rows):
                row = data[clipped_rows]
                ends = row[:, 4:6]
                clipped = np.clip(ends, lo, hi)
                u = (clipped - ends[:, :1]) / (ends[:, 1:] - ends[:, :1])
                origin = row[:, :2].copy()
                vector = row[:, 2:4] - origin
                row[:, 6] += np.hypot(vector[:, 0], vector[:, 1]) * u[:, 0]
                row[:, :2] = origin + vector * u[:, 0, None]
                row[:, 2:4] = origin + vector * u[:, 1, None]
                row[:, 4:6] = clipped
                data[clipped_rows] = row
        xy = data[:, :4]
        frames = data[:, 4:6]
        offsets = data[:, 6]
        if spec.simple:
            ratio = np.zeros_like(frames)
            ages = np.maximum(float(batch.last_frame) - frames, 0.)
        else:
            distance = trail_fade_distance(frame, batch.mode,
                (batch.first_frame, batch.last_frame), spec.frame_limit, spec.far_at)
            # The style is linear until far_at then constant. Preserve that kink
            # rather than interpolating two already-clamped endpoint values.
            boundary = float(frame) + (-distance if batch.mode == "before" else distance)
            crossings = np.flatnonzero((frames[:, 0] - boundary) * (frames[:, 1] - boundary) < 0)
            if len(crossings):
                # A selected block is a copy. Keep the source immutable even
                # when callers pass read-only geometry.
                xy, frames, offsets = xy.copy(), frames.copy(), offsets.copy()
            for index in crossings[::-1]:
                u = (boundary - frames[index, 0]) / (frames[index, 1] - frames[index, 0])
                point = xy[index, :2] + u * (xy[index, 2:] - xy[index, :2])
                right = np.r_[point, xy[index, 2:]]
                right_offset = offsets[index] + np.linalg.norm(point - xy[index, :2])
                right_frames = [boundary, frames[index, 1]]
                xy[index, 2:] = point
                frames[index, 1] = boundary
                xy = np.insert(xy, index + 1, right, axis=0)
                frames = np.insert(frames, index + 1, right_frames, axis=0)
                offsets = np.insert(offsets, index + 1, right_offset)
            ages = np.maximum((float(frame) - frames) if batch.mode == "before"
                              else (frames - float(frame)), 0.)
            ratio = np.clip(ages / distance, 0, 1)
        near = np.array((*batch.color.near_rgb, spec.near_alpha), dtype=float) / 255.
        far = np.array((*batch.color.far_rgb, spec.far_alpha), dtype=float) / 255.
        rgba = near + (far - near) * ratio[:, :, None]
        widths = float(spec.near_width) + (float(spec.far_width) - float(spec.near_width)) * ratio
        styles = np.full(len(xy), style_code(spec.line_style), np.uint8)
        result.append(make_ribbon(shader_group_key(batch), xy, rgba[:, 0], rgba[:, 1],
            widths, ages, offsets, styles, geometry_key=(batch.key, float(frame))))
    return tuple(result)


def style_code(style):
    text = str(style or "solid").lower().replace("-", "").replace("_", "")
    if "wav" in text:
        return 4
    if "dashdot" in text or "dotdash" in text:
        return 3
    if "dash" in text:
        return 1
    if "dot" in text:
        return 2
    return 0


def ribbons_from_trails(trails):
    """Adapt legacy trail dictionaries without confusing byte alpha 1 with 100%."""
    groups = OrderedDict()
    for order, trail in enumerate(trails or ()):
        points = np.asarray(trail.get("points", ()), dtype=float)
        if points.ndim != 2 or points.shape[0] < 2 or points.shape[1] < 2:
            continue
        points = points[:, :2]
        mode = str(trail.get("trail_mode", "after" if trail.get("dotted") else "before"))
        key = (trail.get("track_id", "anonymous"), mode)
        screen = bool(trail.get("screen_space", False))
        group = groups.setdefault((key, screen), [])
        n = len(points) - 1
        color0 = np.asarray(trail.get("color", (255, 255, 0)), dtype=float)[:3]
        color1 = np.asarray(trail.get("color_end", color0), dtype=float)[:3]
        alpha0 = float(trail.get("alpha", 120))
        alpha1 = float(trail.get("alpha_end", alpha0))
        width0 = max(0., float(trail.get("thickness", 1.)))
        width1 = max(0., float(trail.get("thickness_end", width0)))
        parameters = np.linspace(0., 1., n + 1)
        rgba = np.column_stack((color0 + (color1 - color0) * parameters[:, None],
                                alpha0 + (alpha1 - alpha0) * parameters)) / 255.
        widths = width0 + (width1 - width0) * parameters
        if "ages" in trail:
            ages = np.asarray(trail["ages"], dtype=float)
            if len(ages) == 2 and n != 1:
                ages = np.interp(parameters, [0., 1.], ages)
        elif "point_frames" in trail:
            frames = np.asarray(trail["point_frames"], dtype=float)
            current = float(trail.get("current_frame", frames.max()))
            ages = np.abs(current - frames)
        else:
            # Stable ordering for legacy callers with no time attributes.
            ages = np.full(n + 1, float(max(0, len(trails) - order - 1)))
        if ages.shape != (n + 1,):
            raise ValueError("Trail ages must match point count")
        xy = np.column_stack((points[:-1], points[1:]))
        lengths = np.asarray(trail.get("phase_lengths",
            np.linalg.norm(points[1:] - points[:-1], axis=1)), dtype=float).reshape(n)
        offsets = float(trail.get("offset", 0.)) + np.r_[0., np.cumsum(lengths)[:-1]]
        group.append((xy, rgba[:-1], rgba[1:], np.column_stack((widths[:-1], widths[1:])),
            np.column_stack((ages[:-1], ages[1:])), offsets,
            np.full(n, style_code(trail.get("style") or ("dot" if trail.get("dotted") else "solid")), np.uint8), lengths))
    result = []
    for (key, screen), parts in groups.items():
        arrays = [np.concatenate([p[i] for p in parts], axis=0) for i in range(7)]
        phase = np.concatenate([p[7] for p in parts])
        result.append(make_ribbon(key, *arrays, screen_space=screen, phase_lengths=phase))
    return tuple(result)


def ribbons_from_packet(packet):
    """Return trajectories only; axes, rectangles and other strokes stay separate."""
    result = tuple(getattr(packet, "ribbon_batches", ()))
    temporal = ribbons_from_shader_batches(getattr(packet, "shader_trails", ()), packet.frame_id)
    temporal = transform_ribbons(temporal, getattr(packet, "shader_trail_to_source", None))
    return result + temporal
