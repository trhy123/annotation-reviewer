"""Read named keypoints in source pixels, independently of box calibration."""
import json
import math

import numpy as np
import pandas as pd


def pose_points(rows, *, min_score=0., include_interpolated=True):
    """One row per saved node, including missing points. Instance is positional in rows."""
    if not 0 <= min_score <= 1:
        raise ValueError("min_score must be between 0 and 1")
    keys = [k for k in ('frame', 'track_id', 'class', 'time_s', 'analysis_keep', 'pose_review') if k in rows]
    columns = ['instance', 'name', 'x_px', 'y_px', 'score', 'state', 'origin', 'locked', 'valid']

    def records():
        for i, value in enumerate(rows.get('pose_json', ())):
            if not isinstance(value, dict):
                if pd.isna(value) or not value:
                    continue
                value = json.loads(value)
            if not value:
                continue
            for name, node in value['nodes'].items():
                x, y, score = node.get('x'), node.get('y'), node.get('score')
                state, origin = node.get('state'), node.get('origin')
                valid = (state == 'visible' and x is not None and y is not None
                         and math.isfinite(x) and math.isfinite(y)
                         and (score is None or score >= min_score)
                         and (include_interpolated or origin != 'interpolated'))
                yield i, name, x, y, score, state, origin, bool(node.get('locked')), valid

    points = pd.DataFrame.from_records(records(), columns=columns)
    return points.join(rows[keys].reset_index(drop=True), on='instance')


def pose_axis(points, start, end):
    """One vector per pose, including invalid vectors. Angles increase counterclockwise from +X."""
    if start == end:
        raise ValueError("Choose two different point names")
    keys = [k for k in ('instance', 'frame', 'track_id', 'class', 'time_s', 'analysis_keep', 'pose_review')
            if k in points]
    out = points[keys].drop_duplicates('instance').set_index('instance')
    for role, name in [('start', start), ('end', end)]:
        selected = points.loc[points.name.eq(name) & points.valid, ['instance', 'x_px', 'y_px']]
        out = out.join(selected.set_index('instance').astype(float).add_prefix(role + '_'), validate='1:1')
    dx = out.end_x_px - out.start_x_px
    dy = out.start_y_px - out.end_y_px
    out['length_px'] = np.hypot(dx, dy)
    out['angle_deg'] = (np.degrees(np.arctan2(dy, dx)) % 360).where(out.length_px > 1e-6)
    return out.reset_index()
