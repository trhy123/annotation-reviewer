"""Bounded CPU coverage compositor for continuous, tapered trail segments.

One entity/mode is a coverage field: overlapping samples select the lowest
age, rather than applying alpha once per segment. RGB and alpha interpolate
separately and are premultiplied exactly once. This is the same tapered-capsule
model as the OpenGL trail renderer, not a particle simulation or data smoother.

Only NumPy is required. If Numba is available, the same sample model can use a
compiled coverage loop. Qt preview and export use the ROI API. Supersampling is bounded to 8x;
extremely thin subpixel strokes still have finite-sampling limits.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import logging
import math
import threading
from typing import NamedTuple

import numpy as np
from rendering.trail_ribbon import wave_join_ribbons


TILE_SIZE = 64
MAX_SUPERSAMPLE = 8


@dataclass(frozen=True)
class TrailRasterLayer:
    """Premultiplied float32 RGBA in physical output pixels, limited to bounds."""
    bounds: tuple[int, int, int, int]
    rgba: np.ndarray

    @property
    def empty(self):
        return not self.rgba.size


class _PreparedBatch(NamedTuple):
    segments: np.ndarray
    rgba0: np.ndarray
    rgba1: np.ndarray
    widths: np.ndarray
    ages: np.ndarray
    offsets: np.ndarray
    phase_lengths: np.ndarray
    styles: np.ndarray
    boxes: np.ndarray


class _Workspace:
    """A single reusable tile buffer per calling thread; never stores frames."""
    def __init__(self):
        self.age = np.empty((0, 0), dtype=np.float64)
        self.rgba = np.empty((0, 0, 4), dtype=np.float32)
        self.order = np.empty((0, 0), dtype=np.int32)

    def clear(self, height, width):
        if height > self.age.shape[0] or width > self.age.shape[1]:
            h = max(height, self.age.shape[0])
            w = max(width, self.age.shape[1])
            self.age = np.empty((h, w), dtype=np.float64)
            self.rgba = np.empty((h, w, 4), dtype=np.float32)
            self.order = np.empty((h, w), dtype=np.int32)
        ages = self.age[:height, :width]
        colors = self.rgba[:height, :width]
        orders = self.order[:height, :width]
        ages.fill(np.inf)
        colors.fill(0)
        orders.fill(np.iinfo(np.int32).max)
        return ages, colors, orders


_local = threading.local()
_accelerator_lock = threading.Lock()
_accelerator_started = False
_accelerator = None


def _load_accelerator():
    global _accelerator
    try:
        from rendering._qt_trail_accel import paint_group
        # Compile off the UI thread with the same contiguous array layouts as
        # _prepare. Publish it only after the first call has completed.
        xy = np.zeros((1, 4), np.float64)
        color = np.zeros((1, 4), np.float32)
        pairs = np.zeros((1, 2), np.float64)
        phase = np.zeros(1, np.float64)
        paint_group(xy, color, color, pairs, pairs, phase, phase, np.zeros(1, np.uint8),
                    np.array([[0, 0, 1, 1]], np.int64), np.zeros((1, 1, 4), np.float32),
                    0, 0, TILE_SIZE, 2, 1.)
    except ImportError:
        return
    except Exception:
        logging.getLogger(__name__).debug("Compiled Trail coverage unavailable", exc_info=True)
        return
    _accelerator = paint_group


def warm_trail_raster():
    """Start the optional compiler once. The NumPy renderer stays usable."""
    global _accelerator_started
    if _accelerator_started:
        return
    with _accelerator_lock:
        if _accelerator_started:
            return
        _accelerator_started = True
        threading.Thread(target=_load_accelerator, name="trail-raster-warmup", daemon=True).start()


def _workspace():
    if not hasattr(_local, "trail_workspace"):
        _local.trail_workspace = _Workspace()
    return _local.trail_workspace


def _target_matrix(transform):
    if transform is None:
        return np.eye(3, dtype=np.float64)
    matrix = np.asarray(transform, dtype=np.float64)
    if matrix.shape == (2, 3):
        matrix = np.vstack((matrix, [0., 0., 1.]))
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
        raise ValueError("Trail transform must be a finite 2x3 or 3x3 matrix")
    return matrix


def _prepare(batches, output_size, transform, width_scale):
    width, height = map(int, output_size)
    matrix = _target_matrix(transform)
    groups = OrderedDict()
    bounds = None
    for batch in batches:
        source = np.asarray(batch.segments, dtype=np.float64).reshape(-1, 4)
        if not len(source):
            continue
        n = len(source)
        points = source.reshape(-1, 2)
        valid_horizon = np.ones(n, dtype=bool)
        if not batch.screen_space:
            if matrix[2, 0] == 0. and matrix[2, 1] == 0. and abs(matrix[2, 2]) > 1e-8:
                affine = matrix[:2] / matrix[2, 2]
                if affine[0, 1] == 0. and affine[1, 0] == 0.:
                    points = points * affine[[0, 1], [0, 1]] + affine[:, 2]
                else:
                    points = points @ affine[:, :2].T + affine[:, 2]
            else:
                homogeneous = np.column_stack((points, np.ones(len(points)))) @ matrix.T
                projective_w = homogeneous[:, 2].reshape(n, 2)
                # Do not join endpoints across a projective horizon.
                valid_horizon = (np.min(np.abs(projective_w), axis=1) > 1e-8)
                valid_horizon &= projective_w[:, 0] * projective_w[:, 1] > 0.
                with np.errstate(divide="ignore", invalid="ignore"):
                    points = homogeneous[:, :2] / homogeneous[:, 2, None]
        xy = points.reshape(-1, 4)
        widths = np.maximum(np.asarray(batch.widths, dtype=np.float64).reshape(n, 2), 0.) * width_scale
        c0 = np.asarray(batch.rgba0, dtype=np.float32).reshape(n, 4)
        c1 = np.asarray(batch.rgba1, dtype=np.float32).reshape(n, 4)
        ages = np.asarray(batch.ages, dtype=np.float64).reshape(n, 2)
        offsets = np.asarray(batch.offsets, dtype=np.float64).reshape(n)
        styles = np.asarray(batch.styles, dtype=np.uint8).reshape(n)
        source_phase = getattr(batch, 'phase_lengths', None)
        phase_lengths = (np.hypot(source[:, 2] - source[:, 0], source[:, 3] - source[:, 1])
                         if source_phase is None else np.asarray(source_phase, dtype=np.float64).reshape(n))
        max_widths = np.maximum(widths[:, 0], widths[:, 1])
        valid = (valid_horizon & np.isfinite(xy).all(axis=1) & np.isfinite(widths).all(axis=1)
                 & np.isfinite(c0).all(axis=1) & np.isfinite(c1).all(axis=1)
                 & np.isfinite(ages).all(axis=1) & np.isfinite(offsets)
                 & np.isfinite(phase_lengths) & (phase_lengths >= 0.)
                 & (max_widths > 0.))
        if not valid.any():
            continue
        if not valid.all():
            xy, widths, c0, c1, ages, offsets, phase_lengths, styles, max_widths = (
                value[valid] for value in (xy, widths, c0, c1, ages, offsets, phase_lengths, styles, max_widths))
        radius = max_widths * .5
        wave = np.where(styles == 4, np.maximum(2. * width_scale, max_widths * 2.), 0.)
        pad = radius + wave + 1.
        # Clip before converting to integer, including extremely distant points.
        left = np.clip(np.floor(np.minimum(xy[:, 0], xy[:, 2]) - pad), 0, width)
        top = np.clip(np.floor(np.minimum(xy[:, 1], xy[:, 3]) - pad), 0, height)
        right = np.clip(np.ceil(np.maximum(xy[:, 0], xy[:, 2]) + pad), 0, width)
        bottom = np.clip(np.ceil(np.maximum(xy[:, 1], xy[:, 3]) + pad), 0, height)
        visible = (right > left) & (bottom > top)
        if not visible.any():
            continue
        box = np.column_stack((left, top, right, bottom)).astype(np.int64)[visible]
        prepared = _PreparedBatch(xy[visible], np.clip(c0[visible], 0., 1.),
            np.clip(c1[visible], 0., 1.), widths[visible], ages[visible],
            offsets[visible], phase_lengths[visible], styles[visible], box)
        # Distinct cache blocks belonging to one entity/mode share ownership.
        groups.setdefault(tuple(batch.key), []).append(prepared)
        b = (int(box[:, 0].min()), int(box[:, 1].min()),
             int(box[:, 2].max()), int(box[:, 3].max()))
        bounds = b if bounds is None else (min(bounds[0], b[0]), min(bounds[1], b[1]),
                                          max(bounds[2], b[2]), max(bounds[3], b[3]))
    return groups, bounds


def _sample_count(parts, requested):
    samples = requested
    # A consistent sample lattice for the complete coverage group avoids changes
    # in phase when a thin tail crosses a tile/cache-block boundary.
    for part in parts:
        positive = part.widths[part.widths > 0.]
        if not len(positive):
            continue
        thin = float(positive.min())
        if np.any(part.widths == 0.):
            samples = MAX_SUPERSAMPLE
        elif thin < 1.:
            required = min(MAX_SUPERSAMPLE, max(1, math.ceil(2. / thin)))
            while samples < required and samples < MAX_SUPERSAMPLE:
                samples *= 2
    return min(MAX_SUPERSAMPLE, samples)


def _pattern_mask(style, along):
    if style == 1:
        return np.remainder(along, 14.) <= 8.
    if style == 2:
        return np.remainder(along, 7.) <= 2.5
    if style == 3:
        phase = np.remainder(along, 20.)
        return (phase <= 8.) | ((phase >= 13.) & (phase <= 15.5))
    return True


def _disk_hit(dx, dy, radius):
    """Half-open disk coverage on an exact sample boundary (top/left wins).

    Counting both radius boundaries overestimates a .75 px horizontal stroke
    by one sample even at 4x sampling. The same rule is used by the GL shader.
    """
    distance2 = dx * dx + dy * dy
    radius2 = radius * radius
    boundary = np.abs(distance2 - radius2) <= 1e-7 * np.maximum(1., radius2)
    top_left = (dy < 0.) | ((dy == 0.) & (dx < 0.))
    return ((distance2 < radius2) & ~boundary) | (boundary & top_left)


def _segment_samples(part, index, tile, samples, width_scale, owner, pixels,
                     owner_order=None, segment_order=0):
    tx, ty, tw, th = tile
    box = part.boxes[index]
    x0, y0 = max(tx, int(box[0])), max(ty, int(box[1]))
    x1, y1 = min(tx + tw, int(box[2])), min(ty + th, int(box[3]))
    if x0 >= x1 or y0 >= y1:
        return
    rows = slice((y0 - ty) * samples, (y1 - ty) * samples)
    cols = slice((x0 - tx) * samples, (x1 - tx) * samples)
    x = x0 + (np.arange((x1 - x0) * samples, dtype=np.float64)[None, :] + .5) / samples
    y = y0 + (np.arange((y1 - y0) * samples, dtype=np.float64)[:, None] + .5) / samples
    ax, ay, bx, by = part.segments[index]
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    w0, w1 = part.widths[index]
    age0, age1 = part.ages[index]
    style = int(part.styles[index])
    if length2 <= 1e-18:
        # At a stationary point, the newer narrower disk must not erase the
        # older wider annulus. Solve the feasible time interval for each sample.
        distance = np.hypot(x - ax, y - ay)
        required = 2. * distance
        if abs(w1 - w0) <= 1e-12:
            t = np.full_like(distance, 1. if age1 < age0 else 0.)
            hit = required <= w0
        elif w1 > w0:
            lower = np.maximum(0., (required - w0) / (w1 - w0))
            hit = lower <= 1.
            t = np.ones_like(lower) if age1 < age0 else np.minimum(lower, 1.)
        else:
            upper = np.minimum(1., (w0 - required) / (w0 - w1))
            hit = upper >= 0.
            t = np.maximum(upper, 0.) if age1 < age0 else np.zeros_like(upper)
        # Only the outer silhouette has a half-open boundary. Applying this
        # test to w(t) would erase half the stationary interpolated annulus.
        hit &= _disk_hit(x - ax, y - ay, max(w0, w1) * .5)
        hit &= (w0 + (w1 - w0) * t) > 0.
        along = np.full_like(t, part.offsets[index])
    else:
        length = math.sqrt(length2)
        projected_t = ((x - ax) * dx + (y - ay) * dy) / length2
        t = np.clip(projected_t, 0., 1.)
        current_width = w0 + (w1 - w0) * t
        cx, cy = ax + t * dx, ay + t * dy
        # Pattern masks extend the source phase beyond an internal cap, so a
        # subdivision cannot paint an extra dot/dash into the preceding gap.
        phase_t = t if style == 4 else projected_t
        along = part.offsets[index] + phase_t * part.phase_lengths[index]
        if style == 4:
            wave = np.maximum(2. * width_scale, current_width * 2.) * np.sin(along * (math.tau / 8.))
            cx = cx - dy / length * wave
            cy = cy + dx / length * wave
        hit = _disk_hit(x - cx, y - cy, current_width * .5)
        hit &= current_width > 0.
    hit &= _pattern_mask(style, along)
    if not np.any(hit):
        return
    age = age0 + (age1 - age0) * t
    old = owner[rows, cols]
    if owner_order is None:
        choose = hit & (age < old)
    else:
        previous_order = owner_order[rows, cols]
        choose = hit & ((age < old) | ((age == old) & (segment_order < previous_order)))
    if not np.any(choose):
        return
    old[choose] = age[choose]
    if owner_order is not None:
        previous_order[choose] = segment_order
    fraction = t[choose].astype(np.float32)[:, None]
    color = part.rgba0[index] + (part.rgba1[index] - part.rgba0[index]) * fraction
    color[:, :3] *= color[:, 3:4]
    pixels[rows, cols][choose] = color


def _segment_batch(entries, tile, samples, width_scale, owner, pixels, owner_order, order_start):
    """Vectorize bounded segment patches; scatter the minimum age per sample.

    Unlike an N-segments by full-image tensor, each batch is limited to tile
    patches. The caller bounds the batch to at most 262144 sample candidates.
    """
    tx, ty, tw, th = tile
    xy = np.array([p.segments[i] for p, i in entries], dtype=np.float64)
    boxes = np.array([p.boxes[i] for p, i in entries], dtype=np.int64)
    widths = np.array([p.widths[i] for p, i in entries], dtype=np.float64)
    ages = np.array([p.ages[i] for p, i in entries], dtype=np.float64)
    offsets = np.array([p.offsets[i] for p, i in entries], dtype=np.float64)[:, None, None]
    phase_lengths = np.array([p.phase_lengths[i] for p, i in entries], dtype=np.float64)[:, None, None]
    styles = np.array([p.styles[i] for p, i in entries], dtype=np.uint8)[:, None, None]
    x0, y0 = np.maximum(boxes[:, 0], tx), np.maximum(boxes[:, 1], ty)
    x1, y1 = np.minimum(boxes[:, 2], tx + tw), np.minimum(boxes[:, 3], ty + th)
    patch_w, patch_h = int((x1 - x0).max()) * samples, int((y1 - y0).max()) * samples
    ix = (x0 - tx)[:, None, None] * samples + np.arange(patch_w)[None, None, :]
    iy = (y0 - ty)[:, None, None] * samples + np.arange(patch_h)[None, :, None]
    x = tx + (ix + .5) / samples
    y = ty + (iy + .5) / samples
    ax, ay, bx, by = (xy[:, k, None, None] for k in range(4))
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    stationary = length2 <= 1e-18
    length = np.sqrt(length2)
    w0, w1 = widths[:, 0, None, None], widths[:, 1, None, None]
    age0, age1 = ages[:, 0, None, None], ages[:, 1, None, None]
    projected_t = ((x - ax) * dx + (y - ay) * dy) / np.maximum(length2, 1e-18)
    t = np.clip(projected_t, 0., 1.)
    if stationary.any():
        required = 2. * np.hypot(x - ax, y - ay)
        delta_width = w1 - w0
        lower = np.maximum(0., (required - w0) / np.maximum(delta_width, 1e-12))
        upper = np.minimum(1., (w0 - required) / np.maximum(-delta_width, 1e-12))
        newer_at_end = age1 < age0
        stationary_t = np.where(delta_width > 1e-12,
            np.where(newer_at_end, 1., np.minimum(lower, 1.)),
            np.where(delta_width < -1e-12,
                np.where(newer_at_end, np.maximum(upper, 0.), 0.),
                np.where(newer_at_end, 1., 0.)))
        stationary_hit = np.where(delta_width > 1e-12, lower <= 1.,
            np.where(delta_width < -1e-12, upper >= 0., required <= w0))
        stationary_hit &= _disk_hit(x - ax, y - ay, np.maximum(w0, w1) * .5)
        t = np.where(stationary, stationary_t, t)
    current_width = w0 + (w1 - w0) * t
    cx, cy = ax + t * dx, ay + t * dy
    phase_t = np.where(stationary | (styles == 4), t, projected_t)
    along = offsets + phase_t * phase_lengths
    if np.any(styles == 4):
        wave = np.where((styles == 4) & ~stationary,
            np.maximum(2. * width_scale, current_width * 2.) * np.sin(along * (math.tau / 8.)), 0.)
        cx = cx - dy / np.maximum(length, 1e-9) * wave
        cy = cy + dx / np.maximum(length, 1e-9) * wave
    hit = _disk_hit(x - cx, y - cy, current_width * .5)
    if stationary.any():
        hit = np.where(stationary, stationary_hit, hit)
    hit &= current_width > 0.
    hit &= np.arange(patch_w)[None, None, :] < ((x1 - x0) * samples)[:, None, None]
    hit &= np.arange(patch_h)[None, :, None] < ((y1 - y0) * samples)[:, None, None]
    if np.any((styles > 0) & (styles < 4)):
        phase14, phase7, phase20 = np.remainder(along, 14.), np.remainder(along, 7.), np.remainder(along, 20.)
        hit &= ((styles != 1) | (phase14 <= 8.))
        hit &= ((styles != 2) | (phase7 <= 2.5))
        hit &= ((styles != 3) | (phase20 <= 8.) | ((phase20 >= 13.) & (phase20 <= 15.5)))
    locations = np.flatnonzero(hit)
    if not len(locations):
        return
    segment_index = locations // (patch_h * patch_w)
    sample_t = t.ravel()[locations]
    sample_age = ages[segment_index, 0] + (ages[segment_index, 1] - ages[segment_index, 0]) * sample_t
    # Coordinate views are strided if a smaller tile follows a larger one.
    # Index the two dimensions directly so no ravel() copy loses writeback.
    sample_y = np.broadcast_to(iy, hit.shape).ravel()[locations]
    sample_x = np.broadcast_to(ix, hit.shape).ravel()[locations]
    previous = owner[sample_y, sample_x].copy()
    np.minimum.at(owner, (sample_y, sample_x), sample_age)
    improved = sample_age < previous
    owner_order[sample_y[improved], sample_x[improved]] = np.iinfo(np.int32).max
    best = sample_age == owner[sample_y, sample_x]
    orders = segment_index.astype(np.int32) + int(order_start)
    np.minimum.at(owner_order, (sample_y[best], sample_x[best]), orders[best])
    winners = best & (orders == owner_order[sample_y, sample_x])
    if not winners.any():
        return
    start_colors = np.array([p.rgba0[i] for p, i in entries], dtype=np.float32)
    end_colors = np.array([p.rgba1[i] for p, i in entries], dtype=np.float32)
    chosen = segment_index[winners]
    color = start_colors[chosen] + (end_colors[chosen] - start_colors[chosen]) * sample_t[winners, None].astype(np.float32)
    color[:, :3] *= color[:, 3:4]
    pixels[sample_y[winners], sample_x[winners]] = color


def rasterize_ribbons_roi(batches, output_size, transform=None, width_scale=1.0, supersample=2):
    """Return one bounded premultiplied RGBA layer; input coordinates stay intact.

    output_size is (width, height) in physical pixels. transform maps source
    points to those pixels. Widths are cosmetic: multiply by width_scale once
    (the preview DPR); export uses 1. screen_space batches already use target
    physical coordinates. Supersample is a sampling count, not an image scale.
    """
    width, height = map(int, output_size)
    if width < 0 or height < 0:
        raise ValueError("Output dimensions must be nonnegative")
    width_scale = float(width_scale)
    if not math.isfinite(width_scale) or width_scale <= 0.:
        raise ValueError("width_scale must be finite and positive")
    samples = int(supersample)
    if samples < 1 or samples > MAX_SUPERSAMPLE:
        raise ValueError("supersample must be between 1 and 8")
    empty = lambda: TrailRasterLayer((0, 0, 0, 0), np.empty((0, 0, 4), np.float32))
    if width == 0 or height == 0:
        return empty()
    batches = tuple(batches)
    matrix = _target_matrix(transform)
    batches += wave_join_ribbons(batches, matrix, width_scale)
    groups, bounds = _prepare(batches, (width, height), matrix, width_scale)
    if bounds is None:
        return empty()
    warm_trail_raster()
    accelerator = _accelerator
    left, top, right, bottom = bounds
    output = np.zeros((bottom - top, right - left, 4), dtype=np.float32)
    workspace = _workspace()
    for parts in groups.values():
        sampling = _sample_count(parts, samples)
        if accelerator is not None:
            arrays = parts[0] if len(parts) == 1 else (np.concatenate(field) for field in zip(*parts))
            accelerator(*arrays, output, left, top, TILE_SIZE, sampling, width_scale)
            continue
        bins = {}
        for part in parts:
            for index, box in enumerate(part.boxes):
                for ty in range(int(box[1]) // TILE_SIZE, (int(box[3]) - 1) // TILE_SIZE + 1):
                    for tx in range(int(box[0]) // TILE_SIZE, (int(box[2]) - 1) // TILE_SIZE + 1):
                        bins.setdefault((tx, ty), []).append((part, index))
        for (bx, by), segments in bins.items():
            # Clear/resolve only the touched rectangle of a tile. A narrow
            # horizontal stroke does not need 64 full rows of sample buffers.
            tx = max(left, bx * TILE_SIZE, min(int(p.boxes[i, 0]) for p, i in segments))
            ty = max(top, by * TILE_SIZE, min(int(p.boxes[i, 1]) for p, i in segments))
            tw = min(right, (bx + 1) * TILE_SIZE, max(int(p.boxes[i, 2]) for p, i in segments)) - tx
            th = min(bottom, (by + 1) * TILE_SIZE, max(int(p.boxes[i, 3]) for p, i in segments)) - ty
            owner, sample_rgba, owner_order = workspace.clear(th * sampling, tw * sampling)
            start = 0
            while start < len(segments):
                chunk = segments[start:start + 64]
                # Cap temporary arrays independently from total segment count.
                max_width = max(min(tx + tw, int(p.boxes[i, 2])) - max(tx, int(p.boxes[i, 0])) for p, i in chunk)
                max_height = max(min(ty + th, int(p.boxes[i, 3])) - max(ty, int(p.boxes[i, 1])) for p, i in chunk)
                limit = max(1, 262144 // max(1, max_width * max_height * sampling * sampling))
                chunk = chunk[:limit]
                if len(chunk) <= 4:
                    for order, (part, index) in enumerate(chunk, start):
                        _segment_samples(part, index, (tx, ty, tw, th), sampling,
                                         width_scale, owner, sample_rgba, owner_order, order)
                else:
                    _segment_batch(chunk, (tx, ty, tw, th), sampling, width_scale,
                                   owner, sample_rgba, owner_order, start)
                start += len(chunk)
            resolved = sample_rgba.reshape(th, sampling, tw, sampling, 4).mean(axis=(1, 3))
            target = output[ty - top:ty - top + th, tx - left:tx - left + tw]
            target[:] = resolved + target * (1. - resolved[..., 3:4])
    return TrailRasterLayer((left, top, right - left, bottom - top), output)


def rasterize_ribbons(batches, output_size, transform=None, width_scale=1.0, supersample=2):
    """Full-frame convenience wrapper; Qt uses rasterize_ribbons_roi instead."""
    layer = rasterize_ribbons_roi(batches, output_size, transform, width_scale, supersample)
    width, height = map(int, output_size)
    output = np.zeros((height, width, 4), dtype=np.float32)
    if not layer.empty:
        x, y, w, h = layer.bounds
        output[y:y + h, x:x + w] = layer.rgba
    return output


def composite_bgr_inplace(frame, layer):
    """Apply an ROI layer once to a uint8 BGR frame, without a coverage square."""
    if layer.empty:
        return frame
    x, y, width, height = layer.bounds
    target = frame[y:y + height, x:x + width]
    rgba = layer.rgba
    if target.shape[:2] != rgba.shape[:2]:
        raise ValueError("Trail layer bounds exceed the destination frame")
    result = rgba[..., :3][..., ::-1] * 255. + target * (1. - rgba[..., 3:4])
    target[:] = np.clip(np.rint(result), 0., 255.).astype(np.uint8)
    return frame


def qimage_for_ribbon_layer(layer, device_pixel_ratio=1.0):
    """Create an owning Qt image; importing the CPU compositor needs no Qt."""
    from PySide6.QtGui import QImage
    if layer.empty:
        return QImage()
    # The compositor produces nonnegative premultiplied channels in [0, 1].
    # Convert and saturate in one pass before transferring QImage ownership.
    import cv2
    pixels = cv2.convertScaleAbs(layer.rgba, alpha=255.)
    height, width = pixels.shape[:2]
    image = QImage(pixels.data, width, height, pixels.strides[0],
                   QImage.Format.Format_RGBA8888_Premultiplied).copy()
    image.setDevicePixelRatio(float(device_pixel_ratio))
    return image
