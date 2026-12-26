import json
import pandas as pd
from utils.pose_analysis import pose_axis, pose_points


def test_pose_data():
    nodes = dict(a=dict(x=-2, y=1, state='visible', origin='manual'),
                 b=dict(x=-2, y=-3, state='visible', score=.75),
                 c=dict(x=None, y=None, state='missing'),
                 d=dict(x=2, y=3, state='visible', origin='interpolated'))
    df = pd.DataFrame(dict(frame=[5, 5, 6], track_id=[4, 4, 5],
                           pose_json=[json.dumps(dict(nodes=nodes)), dict(nodes={'a': nodes['a']}), None]))
    pts = pose_points(df, include_interpolated=False)
    assert pts.valid.tolist() == [True, True, False, False, True]
    axes = pose_axis(pts, 'a', 'b')
    assert len(axes) == 2 and axes.length_px[0] == 4 and axes.angle_deg[0] == 90
    assert pd.isna(axes.angle_deg[1])
    assert pose_axis(pose_points(df, min_score=.8), 'a', 'b').angle_deg.isna().all()
    assert pose_axis(pose_points(df[['frame']]), 'a', 'b').empty
