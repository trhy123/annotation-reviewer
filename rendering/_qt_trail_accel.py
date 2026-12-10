"""Optional compiled coverage loop for the Qt raster and export paths."""
from __future__ import annotations

import math
from threading import Lock

import numpy as np
from numba import get_num_threads, njit, prange, set_num_threads


@njit(inline="always")
def _paint_segment(index, xy, rgba0, rgba1, widths, ages, offsets, lengths, styles,
                   box, left, top, right, bottom, samples, width_scale, age_at_sample, owner, color):
    ax, ay, bx, by = xy[index]
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    stationary = length2 <= 1e-18
    w0, w1 = widths[index]
    age0, age1 = ages[index]
    delta_width = w1 - w0
    delta_age = age1 - age0
    minimum_age = min(age0, age1)
    style = styles[index]
    length = math.sqrt(length2)
    normal_x, normal_y = 0., 0.
    max_width = max(w0, w1)
    padding = max_width * .5
    if style == 4 and not stationary:
        normal_x, normal_y = -dy / length, dx / length
        padding += max(2. * width_scale, max_width * 2.)
    col_start = (max(left, box[0]) - left) * samples
    col_stop = (min(right, box[2]) - left) * samples
    # Use the perpendicular strip to bound each slanted row. The extra
    # subpixel padding leaves the capsule's boundary decision to disk coverage.
    angled = math.isfinite(length2) and not stationary and abs(dy) > abs(dx) * .25
    strip = (padding * length / abs(dy)) * samples + 1. if angled else 0.
    for row in range((max(top, box[1]) - top) * samples, (min(bottom, box[3]) - top) * samples):
        y = top + (row + .5) / samples - ay
        start, stop = col_start, col_stop
        if angled:
            center = (ax - left + y * dx / dy) * samples - .5
            start = max(start, int(math.floor(center - strip)))
            stop = min(stop, int(math.ceil(center + strip)) + 1)
        for col in range(start, stop):
            old_age = age_at_sample[row, col]
            old_owner = owner[row, col]
            if minimum_age > old_age or (minimum_age == old_age and index >= old_owner):
                continue
            x = left + (col + .5) / samples - ax
            if stationary:
                # Solve for the newest feasible width at a stationary sample.
                # Its older, wider annulus must survive a narrower endpoint.
                required_width = 2. * math.hypot(x, y)
                t = 1. if age1 < age0 else 0.
                if delta_width > 1e-12:
                    lower = max(0., (required_width - w0) / delta_width)
                    if lower > 1.:
                        continue
                    if age1 >= age0:
                        t = lower
                elif delta_width < -1e-12:
                    upper = min(1., (w0 - required_width) / -delta_width)
                    if upper < 0.:
                        continue
                    if age1 < age0:
                        t = upper
                elif required_width > w0:
                    continue
                radius = max_width * .5
                along = offsets[index]
                sample_x, sample_y = x, y
                width = w0 + delta_width * t
            else:
                projected_t = (x * dx + y * dy) / length2
                t = min(max(projected_t, 0.), 1.)
                width = w0 + delta_width * t
                along = offsets[index] + (t if style == 4 else projected_t) * lengths[index] if style else 0.
                sample_x, sample_y = x - dx * t, y - dy * t
                if style == 4:
                    wave = max(2. * width_scale, width * 2.) * math.sin(along * (math.tau / 8.))
                    sample_x -= normal_x * wave
                    sample_y -= normal_y * wave
                radius = width * .5
            if width <= 0.:
                continue
            distance2 = sample_x * sample_x + sample_y * sample_y
            radius2 = radius * radius
            boundary = abs(distance2 - radius2) <= 1e-7 * max(1., radius2)
            if boundary:
                if not (sample_y < 0. or (sample_y == 0. and sample_x < 0.)):
                    continue
            elif distance2 >= radius2:
                continue
            if style == 1 and along % 14. > 8.:
                continue
            if style == 2 and along % 7. > 2.5:
                continue
            if style == 3:
                phase = along % 20.
                if phase > 8. and not 13. <= phase <= 15.5:
                    continue
            age = age0 + delta_age * t
            if age > old_age or (age == old_age and index >= old_owner):
                continue
            age_at_sample[row, col] = age
            owner[row, col] = index
            fraction = np.float32(t)
            alpha = rgba0[index, 3] + (rgba1[index, 3] - rgba0[index, 3]) * fraction
            for channel in range(3):
                component = rgba0[index, channel] + (rgba1[index, channel] - rgba0[index, channel]) * fraction
                color[row, col, channel] = component * alpha
            color[row, col, 3] = alpha


@njit(cache=True, nogil=True, parallel=True)
def _paint_group(xy, rgba0, rgba1, widths, ages, offsets, lengths, styles, boxes,
                 output, left, top, tile_size, samples, width_scale):
    # Collect stable segment indices per touched tile, using flat arrays
    # sized to the visible geometry. Resolve only each tile's touched extent.
    tile_x = left // tile_size
    tile_y = top // tile_size
    cols = (left + output.shape[1] - 1) // tile_size - tile_x + 1
    rows = (top + output.shape[0] - 1) // tile_size - tile_y + 1
    counts = np.zeros(rows * cols, dtype=np.int64)
    for box in boxes:
        for by in range(box[1] // tile_size - tile_y, (box[3] - 1) // tile_size - tile_y + 1):
            for bx in range(box[0] // tile_size - tile_x, (box[2] - 1) // tile_size - tile_x + 1):
                counts[by * cols + bx] += 1
    after = np.cumsum(counts)
    indexes = np.empty(after[-1], dtype=np.int64)
    cursor = after - counts
    # Visit the nearest candidates first so farther overlapping spans can
    # often skip coverage work. Resolve exact ties by original source order.
    minima = np.minimum(ages[:, 0], ages[:, 1])
    for index in np.argsort(minima):
        box = boxes[index]
        for by in range(box[1] // tile_size - tile_y, (box[3] - 1) // tile_size - tile_y + 1):
            for bx in range(box[0] // tile_size - tile_x, (box[2] - 1) // tile_size - tile_x + 1):
                tile = by * cols + bx
                indexes[cursor[tile]] = index
                cursor[tile] += 1
    divisor = np.float32(1. / (samples * samples))
    active = np.flatnonzero(counts)
    # Tiles write disjoint pixels. Complete one coverage group before
    # compositing the next group in stable source-over order.
    for tile_index in prange(len(active)):
        tile = active[tile_index]
        first, last = after[tile] - counts[tile], after[tile]
        tx = (tile_x + tile % cols) * tile_size
        ty = (tile_y + tile // cols) * tile_size
        x0, y0, x1, y1 = tx + tile_size, ty + tile_size, tx, ty
        for position in range(first, last):
            bx0, by0, bx1, by1 = boxes[indexes[position]]
            x0, y0 = min(x0, bx0), min(y0, by0)
            x1, y1 = max(x1, bx1), max(y1, by1)
        x0, y0 = max(tx, x0), max(ty, y0)
        x1, y1 = min(tx + tile_size, x1), min(ty + tile_size, y1)
        shape = ((y1-y0)*samples, (x1-x0)*samples)
        age_at_sample = np.full(shape, np.inf, dtype=np.float64)
        owner = np.zeros(shape, dtype=np.int32)
        color = np.zeros((shape[0], shape[1], 4), dtype=np.float32)
        for position in range(first, last):
            index = indexes[position]
            _paint_segment(index, xy, rgba0, rgba1, widths, ages, offsets, lengths, styles,
                           boxes[index], x0, y0, x1, y1, samples, width_scale, age_at_sample, owner, color)
        for y in range(y0, y1):
            row = (y - y0) * samples
            for x in range(x0, x1):
                col = (x - x0) * samples
                r = g = b = a = np.float32(0.)
                for j in range(row, row + samples):
                    for i in range(col, col + samples):
                        r += color[j, i, 0]
                        g += color[j, i, 1]
                        b += color[j, i, 2]
                        a += color[j, i, 3]
                dest = output[y - top, x - left]
                inverse = np.float32(1.) - a * divisor
                dest[0] = r * divisor + dest[0] * inverse
                dest[1] = g * divisor + dest[1] * inverse
                dest[2] = b * divisor + dest[2] * inverse
                dest[3] = a * divisor + dest[3] * inverse


_parallel_lock = Lock()


def paint_group(xy, rgba0, rgba1, widths, ages, offsets, lengths, styles, boxes,
                output, left, top, tile_size, samples, width_scale):
    # Some Numba runtimes cannot enter a parallel region concurrently. Qt
    # preview and export can call this from different threads.
    with _parallel_lock:
        previous_threads = get_num_threads()
        threads = min(previous_threads, 6) if len(boxes) >= 1024 else 1
        set_num_threads(threads)
        try:
            _paint_group(xy, rgba0, rgba1, widths, ages, offsets, lengths, styles, boxes,
                         output, left, top, tile_size, samples, width_scale)
        finally:
            set_num_threads(previous_threads)
