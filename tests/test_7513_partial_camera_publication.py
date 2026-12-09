"""Geometry-only publication retains a partial final Camera without admitting the bad frames."""
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from core.annotation_store import ResultStore
from core.camera_geometry import CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY
from core.camera_solution import analysis_camera_motion, freeze_camera_solution
from examples.analysis_example.utils.readers import read_sqlite
from scripts.write_scale_migration import write_migration_copy


def make_partial(tmp_path, *, frames=range(1, 6), x=30.):
    times = [0, 40000, 80000, 120000, 160000]
    camera = dict(enabled=True, anchor_count=1, model='translation',
        geometry_engine_version=CAMERA_ENGINE_V2, geometry_reference_frame=2,
        keyframes={'2': [[20., 30.]], '4': [[22., 30.]], '5': [[23., 30.]]},
        review=dict(policy=CAMERA_REVIEW_POLICY, roi_px=[[0.,0.],[100.,0.],[100.,100.],[0.,100.]],
            observation_sigma_px=1., max_disagreement_px=2., timeline=dict(pts_us=times, fps=25.)))
    camera = freeze_camera_solution(camera, 5)
    assert np.isfinite(analysis_camera_motion(camera).matrices(range(1,6))).all(axis=(1,2)).tolist() == [False,True,True,True,True]
    source = tmp_path / 'source.sqlite'
    frames = list(frames)
    with ResultStore(source) as store:
        store.save(pd.DataFrame(dict(frame=frames,track_id=1,x=x,y=20.)),metadata_values=dict(
            info_video=dict(total_frames=5,width=100,height=100,fps=25.),
            geometry_timeline=dict(pts_us=times,end_us=200000,decoded_picture_count=5),
            scale_calibration=10.,camera_anchor_keyframes=camera,info_points={}))
    return source, camera


def test_explicit_geometry_only_preserves_partial_camera_and_raw_rows(tmp_path):
    source, camera = make_partial(tmp_path)
    before = source.read_bytes()
    project = dict(source=str(source))
    strict = write_migration_copy(project,tmp_path/'strict',apply=True)
    assert not strict['geometry_published'] and not strict['analysis_ready']
    result = write_migration_copy(dict(project,publication_scope='geometry_only'),tmp_path/'partial',apply=True)
    assert result['geometry_published'] and not result['geometry_ready'] and not result['analysis_ready']
    assert result['camera_coverage']['valid'] == 4 and result['camera_coverage']['invalid'] == 1
    assert result['status_in_analysis_range'] == {'camera_unregistered':1,'valid':4}
    with patch('core.camera_solution.saved_camera_motion', side_effect=AssertionError('must not fit')), \
         patch('core.scale_calibration.derive_calibration',side_effect=AssertionError('must not fit')):
        out = read_sqlite(result['published'])
    assert out.frame.tolist() == [1,2,3,4,5]
    assert out.point_valid.tolist() == [False,True,True,True,True]
    meta = out.attrs['metadata']
    assert meta['camera_anchor_keyframes']['resolved_motion']['id'] == camera['resolved_motion']['id']
    assert meta['geometry_revision']['validation_scope']['analysis_ready'] is False
    assert source.read_bytes() == before
    repeat = write_migration_copy(dict(project,publication_scope='geometry_only'),tmp_path/'partial',apply=True)
    assert repeat['published_sha256'] == result['published_sha256']


def test_geometry_only_does_not_publish_a_window_without_any_registered_frame(tmp_path):
    source, _ = make_partial(tmp_path)
    result = write_migration_copy(dict(source=str(source),publication_scope='geometry_only',analysis_range=[1,1]),tmp_path/'partial',apply=True)
    assert not result['geometry_published'] and not result['analysis_ready']


def test_geometry_only_does_not_hide_malformed_frame_inside_window(tmp_path):
    source, _ = make_partial(tmp_path, frames=[1,2,2.5,4,5])
    with pytest.raises(ValueError,match='inside the analysis range'):
        write_migration_copy(dict(source=str(source),publication_scope='geometry_only',analysis_range=[1,5]),tmp_path/'partial',apply=True)


def test_geometry_only_does_not_hide_bad_scale_observation(tmp_path):
    source, _ = make_partial(tmp_path, x=[30.,30.,float('nan'),30.,30.])
    result = write_migration_copy(dict(source=str(source),publication_scope='geometry_only'),tmp_path/'partial',apply=True)
    assert not result['geometry_published'] and not result['analysis_ready']
