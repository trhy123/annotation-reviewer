"""An explicit CFR confirmation survives SQLite metadata replay without guessing from a label."""
import copy
import numpy as np
import pytest

from media.analysis_clock import resolve_analysis_timeline


def clock(rate=25.):
    return dict(fps=rate, decoded_picture_count=3, cfr_confirmation=dict(
        fps=rate, source='explicit_migration_manifest', evidence='CFR confirmed from decoded source pictures'))


def test_saved_cfr_confirmation_survives_an_older_camera_clock():
    meta = dict(info_video=dict(fps=50.), geometry_timeline=clock())
    old = copy.deepcopy(meta)
    timeline = resolve_analysis_timeline(meta, dict(timeline=dict(fps=50.)))
    assert timeline['fps'] == 25.
    assert timeline['rate_verified']
    assert timeline['timestamp_source'] == 'user_confirmed_cfr'
    assert timeline['cfr_confirmation'] == meta['geometry_timeline']['cfr_confirmation']
    assert meta == old


def test_estimated_positions_are_distinct_from_a_verified_playback_clock():
    saved = dict(clock(), frame_mapping='provisional', experiment_time=dict(mode='original', evidence='recording log'))
    timeline = resolve_analysis_timeline(dict(geometry_timeline=saved))
    assert timeline['rate_verified'] and timeline['experiment_available']
    assert timeline['time_diagnostics']['provisional_frames']
    assert not timeline['experiment_verified']


def test_pts_remain_authoritative_for_variable_intervals():
    meta = dict(geometry_timeline=dict(clock(), pts_us=[0, 40000, 160000]))
    timeline = resolve_analysis_timeline(meta, confirmed_cfr_fps=50.)
    assert timeline['timestamp_source'] == 'pts'
    assert timeline['pts_us'] == [0, 40000, 160000]


def test_a_verified_label_without_confirmation_evidence_is_not_a_clock():
    timeline = resolve_analysis_timeline(dict(geometry_timeline=dict(
        fps=50., timestamp_source='user_confirmed_cfr', rate_verified=True)))
    assert timeline['timestamp_source'] == 'fps_derived'
    assert not timeline['rate_verified']


@pytest.mark.parametrize('bad', [{}, dict(fps=25.), dict(fps=-1.,source='manifest',evidence='checked'),
                                dict(fps=np.nan,source='manifest',evidence='checked'),
                                dict(fps=True,source='manifest',evidence='checked'),
                                dict(fps=25.,source='manifest',evidence=' ')])
def test_incomplete_or_invalid_confirmation_is_rejected(bad):
    with pytest.raises(ValueError, match='Saved CFR confirmation'):
        resolve_analysis_timeline(dict(geometry_timeline=dict(fps=50., cfr_confirmation=bad)))


def test_conflicting_saved_confirmation_is_reported():
    with pytest.raises(ValueError, match='sources conflict'):
        resolve_analysis_timeline(dict(geometry_timeline=clock()), dict(timeline=clock(50.)))


def test_explicit_rate_cannot_silently_replace_a_saved_confirmation():
    with pytest.raises(ValueError, match='conflicts'):
        resolve_analysis_timeline(dict(geometry_timeline=clock()), confirmed_cfr_fps=50.)
