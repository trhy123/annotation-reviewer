"""Camera-anchor result buffer; never produces object annotation commands."""
from types import SimpleNamespace
import numpy as np
import pandas as pd
from .tracking_models import TrackingBuffer


def redundant_anchor_frames(frames, points, threshold, *, floating=False):
    """Keep motion boundaries and bound the positional error at removed samples."""
    if threshold <= 0 or len(frames) <= 2:
        return set()
    times = np.asarray(frames, dtype=np.int64)
    xy = np.asarray(points, dtype=float)
    distance_sq = threshold ** 2
    keep = np.zeros(len(frames), dtype=bool)
    keep[[0, -1]] = True
    large = np.flatnonzero(np.square(np.diff(xy, axis=0)).sum(axis=1) >= distance_sq)
    keep[large] = keep[large + 1] = True
    fixed = np.flatnonzero(keep)
    intervals = list(zip(fixed[:-1], fixed[1:]))
    while intervals:
        left, right = intervals.pop()
        if right - left <= 1:
            continue
        ratio = (times[left+1:right] - times[left]) / (times[right] - times[left])
        predicted = xy[left] + ratio[:, None] * (xy[right] - xy[left])
        if not floating:
            predicted = np.rint(predicted)
        error = np.square(xy[left+1:right] - predicted).sum(axis=1)
        worst = int(error.argmax())
        if error[worst] >= distance_sq:
            middle = left + 1 + worst
            keep[middle] = True
            intervals.extend(((left, middle), (middle, right)))
    return {frame for frame, required in zip(frames, keep) if not required}


class CameraAnchorBuffer(TrackingBuffer):
    def __init__(self, keyframes, slot, width=9, height=9, *, floating=False):
        self.slot = int(slot)
        self.floating = floating
        rows = [dict(frame=int(f), x=float(points[slot][0]), y=float(points[slot][1]),
                     w=width, h=height, track_id=-slot-1, **{"class":"camera anchor"})
                for f,points in keyframes.items() if len(points)>slot and points[slot] is not None]
        super().__init__(SimpleNamespace(track_rows=lambda _id: pd.DataFrame(rows)),
                         -slot-1, "camera anchor", "Camera anchor")

    def position_row(self, frame, box, source, **scores):
        row = super().position_row(frame, box, source, **scores)
        if not self.floating:
            row["x"], row["y"] = round(row["x"]), round(row["y"])
        return row

    def command(self):
        raise RuntimeError("Camera anchors must be committed through Camera history, not annotation commands.")

    def merge_frame(self, keyframes, frame):
        row = self.rows.get(frame)
        points = list(keyframes.get(frame, ()))
        if row is not None:
            point = ((float(row['x']), float(row['y'])) if self.floating
                     else (int(round(row['x'])), int(round(row['y']))))
            if len(points) > self.slot and points[self.slot] == point:
                return False
            points.extend([None] * max(0, self.slot + 1 - len(points)))
            points[self.slot] = point
            keyframes[frame] = points
        elif frame in self.deleted and len(points) > self.slot and points[self.slot] is not None:
            points[self.slot] = None
            if any(point is not None for point in points):
                keyframes[frame] = points
            else:
                keyframes.pop(frame)
        else:
            return False
        return True

    def merge(self, keyframes, *, compact=False):
        result = {int(frame): list(points) for frame, points in keyframes.items()}
        for frame in self.deleted | self.rows.keys():
            self.merge_frame(result, frame)
        if compact:
            samples = [(f, points[self.slot]) for f, points in sorted(result.items())
                       if len(points) > self.slot and points[self.slot] is not None]
            for index in range(1, len(samples) - 1):
                frame, point = samples[index]
                row = self.rows.get(frame)
                existing = keyframes.get(frame, ())
                if (row is None or row.get('position_source') not in ('template_track', 'guided_track')
                        or (len(existing) > self.slot and existing[self.slot] is not None)
                        or samples[index - 1][1] != point
                        or samples[index + 1][1] != point):
                    continue
                # Keep both observed endpoints when compacting equal interior samples.
                result[frame][self.slot] = None
                if not any(value is not None for value in result[frame]):
                    result.pop(frame)
        return result

