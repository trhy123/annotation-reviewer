"""Distance-based line patterns shared by trail renderers."""
import math
import numpy as np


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
