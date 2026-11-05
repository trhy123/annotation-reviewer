"""Distance-based line patterns shared by trail renderers."""
import math
import numpy as np


def shared_frame_bounds(sources):
    """Bounds of sorted segment frames, clipped without scanning every frame."""
    bounds = []
    for starts, ends, ranges in sources:
        if not len(starts):
            continue
        if ranges is None:
            bounds.append((float(starts[0]), float(ends[-1])))
            continue
        for a, b in ranges:
            left = int(np.searchsorted(starts, a, side='left'))
            right = int(np.searchsorted(ends, b, side='right'))
            if left < right:
                bounds.append((float(starts[left]), float(ends[right-1])))
    return (min(a for a, b in bounds), max(b for a, b in bounds)) if bounds else None


def trail_fade_distance(frame, mode, bounds, frame_limit=None, far_at=None):
    if far_at is not None:
        return max(1., float(far_at))
    if frame_limit is not None:
        return max(1., float(frame_limit))
    if bounds is None:
        return 1.
    return max(1., frame-bounds[0] if mode == 'before' else bounds[1]-frame)


def segment_offsets(segments):
    if not len(segments):
        return np.empty(0, np.float32)
    lengths = np.linalg.norm(segments[:, 2:] - segments[:, :2], axis=1)
    offsets = np.r_[0., np.cumsum(lengths, dtype=np.float64)[:-1]]
    breaks = np.r_[True, np.any(segments[1:, :2] != segments[:-1, 2:], axis=1)]
    starts = np.maximum.accumulate(np.where(breaks, np.arange(len(segments)), 0))
    return np.ascontiguousarray(offsets-offsets[starts], np.float32)


def wave_points(left, right, width, offset=0.):
    left, right = np.asarray(left, float), np.asarray(right, float)
    delta = right-left
    length = float(np.linalg.norm(delta))
    normal = np.array((-delta[1],delta[0]))/max(length,1e-9)
    distance = np.linspace(0.,length,max(1,math.ceil(length))+1)
    center = left + distance[:,None]*delta/max(length,1e-9)
    return center + normal* (max(2.,width*2)*np.sin((offset+distance)/8*math.tau))[:,None]
