"""A saved geometry result cannot manufacture an observation outside the source video."""
import numpy as np
import pandas as pd
import pytest

from core.annotation_geometry import registered_annotation_rows
from media.analysis_clock import resolve_analysis_timeline


def metadata(**values):
    return dict(scale_calibration=10., info_video=dict(fps=25.),
                geometry_timeline=dict(pts_us=[0, 40000, 120000]), **values)


def test_picture_domain_applies_when_camera_is_disabled():
    rows = pd.DataFrame(dict(frame=[1., 3., 4., 0., -1., 1.5, np.nan], x=10., y=20.))
    values, contract = registered_annotation_rows(rows, metadata())
    assert list(values['metric_status']) == ['valid', 'valid'] + ['invalid_source_frame'] * 5
    np.testing.assert_allclose(values['registered_x_cm'][:2], [1., 1.])
    assert np.isnan(values['registered_x_cm'][2:]).all()
    assert np.isnan(values['registered_x_px'][2:]).all()
    assert np.isnan(values['geometry_time_us'][2:]).all()
    assert contract['frame_domain'] == dict(first=1, last=3, basis='decoded_picture_count')


@pytest.mark.parametrize('source', ['timeline', 'video'])
def test_explicit_decoded_count_limits_confirmed_cfr(source):
    meta = dict(scale_calibration=10., info_video=dict(fps=25.))
    meta.setdefault('geometry_timeline' if source == 'timeline' else 'info_video', {})['decoded_picture_count'] = 3
    values, _ = registered_annotation_rows(pd.DataFrame(dict(frame=[3, 4], x=[10., 20.], y=[20., 20.])),
                                            meta, confirmed_cfr_fps=25., time_evidence='synthetic native cadence')
    assert list(values['metric_status']) == ['valid', 'invalid_source_frame']
    assert np.isnan(values['geometry_time_us'][1])


def test_legacy_estimated_count_does_not_truncate_saved_observations():
    meta = dict(scale_calibration=10., info_video=dict(fps=25., total_frames=2))
    values, contract = registered_annotation_rows(pd.DataFrame(dict(frame=[3], x=[10.], y=[20.])), meta)
    assert list(values['metric_status']) == ['valid']
    assert contract['frame_domain']['last'] is None


@pytest.mark.parametrize('bad_frame', [0, -1, 1.5, 4, True, 'bad'])
def test_invalid_origin_observation_is_not_rounded_or_replaced(bad_frame):
    values, contract = registered_annotation_rows(pd.DataFrame(dict(frame=[1], x=[10.], y=[20.])),
        metadata(info_points=dict(axis_origin=dict(x=2., y=3., frame=bad_frame))))
    assert list(values['metric_status']) == ['unregistered_origin']
    assert np.isnan(values['registered_x_cm']).all()
    assert contract['markers']['origin']['position_scale_px'] is None


def test_missing_origin_frame_remains_compatible_without_camera():
    values, _ = registered_annotation_rows(pd.DataFrame(dict(frame=[1], x=[10.], y=[20.])),
        metadata(info_points=dict(axis_origin=dict(x=2., y=3.))))
    np.testing.assert_allclose(values['registered_x_cm'], [.8])


def test_exact_pts_expose_their_picture_count():
    assert resolve_analysis_timeline(metadata())['decoded_picture_count'] == 3


@pytest.mark.parametrize('count', [0, -1, 2.5, True, '3'])
def test_invalid_decoded_count_is_not_treated_as_unbounded(count):
    with pytest.raises(ValueError, match='decoded-picture count'):
        resolve_analysis_timeline(dict(geometry_timeline=dict(decoded_picture_count=count)))


def test_conflicting_verified_count_is_not_silently_ignored():
    with pytest.raises(ValueError, match='decoded_picture_count'):
        resolve_analysis_timeline(dict(geometry_timeline=dict(pts_us=[0, 40000, 120000]),
                                       info_video=dict(decoded_picture_count=4)))
