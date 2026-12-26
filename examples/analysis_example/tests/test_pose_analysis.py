import json
import pandas as pd
import numpy as np
import pytest
from utils.pose_analysis import (pose_axis, pose_points, pose_samples, pose_bones, pose_angle,
                                 pose_quality, pose_trajectory, read_pose_layouts)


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
    empty = pose_points(df[['frame','track_id']])
    assert pose_axis(empty, 'a', 'b').empty
    assert pose_trajectory(empty, 'a').empty
    assert pose_bones(empty, space='metric').empty


def test_per_node_camera_domain_clock_and_exclusions():
    from demo_geometry import geometry_fixture
    rows, metadata, truth = geometry_fixture()
    # The observation is a keypoint. Deliberately move the enclosing box away.
    rows['pose_json'] = [dict(nodes=dict(tip=dict(x=x,y=y,state='visible'),
                                         base=dict(x=x+10,y=y,state='visible')))
                         for x,y in zip(rows.x,rows.y)]
    rows['x'] = rows['y'] = -999.
    points = pose_points(rows, metadata=metadata)
    tip = points[points.name == 'tip']
    np.testing.assert_allclose(tip[['registered_x_cm','registered_y_cm']], truth['positions_cm'], atol=1e-8)
    assert list(tip.loc[tip.point_valid, 'frame']) == truth['admitted_frames']
    axis = pose_axis(points, 'tip','base',space='metric')
    assert axis.length_cm[0] == pytest.approx(1.)
    assert not axis.reliable[3] and not axis.reliable[5]
    assert pd.isna(axis.angle_deg[5])
    trajectory = pose_trajectory(points, 'tip', space='metric')
    assert trajectory.speed[1] == pytest.approx(125.)
    assert trajectory.speed[2] == pytest.approx(62.5)
    assert trajectory.acceleration[2] == pytest.approx(-62.5/.06)
    assert trajectory.speed.iloc[3:7].isna().all()
    allowed = pose_points(rows, metadata=metadata, include_extrapolated=True)
    assert allowed[allowed.name == 'tip'].point_valid.tolist() == [True]*5 + [False,True,True]


def test_multi_sample_directions_bones_quality_and_timing():
    names = ['0','1','2','3']
    profile = dict(roles=['thorax','head','left','right'], labels=['body','front','L','R'])
    nodes = dict(zip(names,[dict(x=1,y=1,state='visible'), dict(x=1,y=0,state='visible'),
                            dict(x=2,y=1,state='visible'), dict(x=0,y=1,state='occluded')]))
    value = dict(nodes=nodes,edges=[['0','1'],['0','2'],['0','3']])
    df = pd.DataFrame(dict(frame=[1,2], track_id=3, time_s=[0,.04], pose_json=[value,value]))
    df.attrs['metadata'] = {'pose_profiles':{'["0","1","2","3"]':profile}}
    pts = pose_samples({'first':df,'second':df})
    assert set(pts.role) == set(profile['roles'])
    assert set(pts.label) == set(profile['labels'])
    assert pose_axis(pts).angle_deg.tolist() == [90.]*4
    assert not pose_axis(pts, min_length=2.).reliable.any()
    assert pose_angle(pts,'1','0','2').angle_deg.tolist() == [90.]*4
    bones = pose_bones(pts)
    assert len(bones)==12 and bones.reliable.sum()==8
    quality = pose_quality(pts)
    assert quality.occluded.tolist()==[1]*4 and not quality.complete.any()
    trajectory = pose_trajectory(pts,'thorax',by_role=True)
    assert trajectory.sample_id.tolist() == ['first','first','second','second']
    assert trajectory.speed.isna().tolist()==[True,False,True,False]
    with pytest.raises(ValueError,match='2D scale'):
        pose_axis(pts,space='metric')


def test_pose_ranges_duplicates_discontinuities_and_score():
    nodes = dict(a=dict(x=12,y=0,state='visible',score=.4), b=dict(x=15,y=0,state='visible'))
    df = pd.DataFrame(dict(frame=range(1,10),track_id=1, time_s=np.arange(9)*.03,
                           pose_json=[dict(nodes=nodes)]*9))
    df['repair_no_link_before'] = df.frame.eq(7)
    df['analysis_duplicate_flag'] = df.frame.eq(8)
    df.attrs['metadata'] = dict(analysis_start_frame=2,analysis_end_frame=3,
        info_points=dict(markers=dict(analysis_start_frame_2=6,analysis_end_frame_2=9)))
    pts = pose_points(df,min_score=.5)
    t = pose_trajectory(pts,'b')
    assert t.point_valid.tolist() == [False,True,True,False,False,True,True,False,True]
    assert t.speed.notna().tolist() == [False,False,True,False,False,False,False,False,False]
    assert not pose_axis(pts,'a','b').reliable.any()


def test_ruler_has_no_planar_angle_or_invented_time():
    from demo_geometry import ruler_fixture
    df, metadata = ruler_fixture()
    df['pose_json'] = [dict(nodes=dict(a=dict(x=x,y=y,state='visible'))) for x,y in zip(df.x,df.y)]
    points = pose_points(df,metadata=metadata)
    path = pose_trajectory(points,'a',space='ruler')
    assert path.step_distance.tolist()[1:] == pytest.approx([2.,1.])
    assert path.speed.isna().all()
    assert 'y' not in path
    with pytest.raises(ValueError, match='2D scale'):
        pose_axis(points,'a','b',space='metric')


def test_saved_layout_from_ini(tmp_path):
    from urllib.parse import quote
    key = quote(quote(json.dumps(['a','b'] ),safe=''),safe='')
    value = json.dumps(json.dumps(dict(edges=[['a','b']],arrow=['b','a'])))
    path = tmp_path/'settings.ini'
    path.write_text('[pose_display]\nlinks\\'+key+'='+value+'\n',encoding='utf-8')
    pose = dict(nodes=dict(a=dict(x=10,y=0,state='visible'),b=dict(x=0,y=0,state='visible')))
    points = pose_points(pd.DataFrame(dict(frame=[1],pose_json=[pose])),layouts=read_pose_layouts(path))
    assert pose_axis(points).angle_deg.tolist() == [0.]
    assert pose_bones(points).length_px.tolist() == [10.]
