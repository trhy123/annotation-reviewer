"""Read-only migration planning must preserve scientific evidence and scope."""
import copy
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts.plan_scale_migration import classify_scale, main, plan_file, plan_metadata

ROWS = pd.DataFrame(dict(frame=[1, 2, 3], track_id=[1, 1, 1], x=[20., 50., 80.], y=[20., 25., 30.]))
LINE = dict(id='L1', points=[[10., 10.], [110., 10.], [170., 10.]], segments_cm=[10., 10.], reference_frame=1)
VIDEO = dict(width=200, height=100, fps=25., total_frames=3)


def meta(scale):
    return dict(scale_calibration=scale, info_video=VIDEO, info_points={})


def write_source(path, metadata):
    from core.annotation_store import ResultStore
    with ResultStore(path) as store:
        store.save(ROWS, metadata_values=metadata)


def test_complete_legacy_directional_scale_is_eligible_without_camera_upgrade():
    prior = meta(dict(type='projective_1d', mean=8., lines=[LINE]))
    untouched = copy.deepcopy(prior)
    result = plan_metadata(prior, ROWS)
    assert result['classification'] == 'automatic'
    assert result['assumption'] == 'equal_along_and_transverse_scale_at_first_tick'
    assert result['candidate_scale']['geometry_engine_version'] == 'restricted-ruler-v2'
    assert result['camera']['action'] == 'preserve_saved_camera'
    assert prior == untouched
    assert result['time']['separate_review_needed'] is True
    assert result['contracts']['after']['coordinate_dimension'] == '2d'


def test_complete_2d_and_explicit_1d_are_preserved():
    measured = dict(id='L2', points=[[10., 10.], [10., 90.]], length_cm=10.)
    field = dict(type='local_field', mean=8., lines=[LINE, measured])
    result = classify_scale(meta(field))
    assert result['classification'] == 'unchanged'
    assert result['candidate_scale'] == field
    explicit = dict(type='ruler_1d', dimension_intent='1d_only', mean=8., lines=[LINE])
    result = classify_scale(meta(explicit))
    assert result['classification'] == 'unchanged'
    assert result['candidate_scale'] == explicit
    assert result['reasons'] == ['explicit_1d_intent_preserved']


@pytest.mark.parametrize('bad,reason', [
    (dict(LINE, segments_cm=[10., None]), 'incomplete_ruler_intervals'),
    (dict(LINE, points=[[10., 10.], None, [170., 10.]]), 'missing_ruler_points'),
])
def test_incomplete_along_ruler_information_is_blocked(bad, reason):
    result = classify_scale(meta(dict(type='projective_1d', mean=8., lines=[bad])))
    assert result['classification'] == 'blocked'
    assert result['reasons'] == [reason]


def test_direction_only_bar_with_empty_lengths_does_not_block():
    direction = dict(id='D1', points=[[10., 10.], [10., 90.]], lengths_cm=[], reference_frame=1)
    prior = dict(type='projective_1d', mean=8., lines=[LINE, direction],
                 constraints=[dict(type='angle', line_a='L1', line_b='D1', deg=90.)])
    result = classify_scale(meta(prior))
    assert result['classification'] == 'automatic'


def test_uniform_upgrade_does_not_upgrade_camera_or_redefine_roi():
    prior = meta(10.)
    prior['camera_anchor_keyframes'] = dict(enabled=True, model='translation', keyframes={'1': [[0., 0.]], '3': [[.8, 0.]]})
    result = plan_metadata(prior, ROWS)
    assert result['classification'] == 'automatic'
    assert result['camera']['separate_review_needed'] is True
    assert 'measurement_roi_px' not in result['candidate_scale']
    assert result['contracts']['before']['camera_evidence_sha256'] == result['contracts']['after']['camera_evidence_sha256']
    assert result['sample_comparison']['max_coordinate_delta_cm'] == 0.


def test_conflicting_pts_block_migration_even_if_geometry_is_uniform():
    prior = meta(10.)
    prior['geometry_timeline'] = dict(pts_us=[0, 40000, 80000])
    prior['info_video'] = dict(VIDEO, geometry_timeline=dict(pts_us=[0, 41000, 80000]))
    result = plan_metadata(prior, ROWS)
    assert result['classification'] == 'blocked'
    assert 'conflicting_or_invalid_source_clock' in result['reasons']


def test_file_planning_and_repeat_never_change_original(tmp_path):
    source = tmp_path / 'project.sqlite'
    write_source(source, meta(10.))
    original = source.read_bytes()
    first = plan_file(source, sample_size=3)
    second = plan_file(source, sample_size=3)
    assert first == second
    assert first['source_unchanged']
    assert first['sample'] == dict(total_rows=3, sampled_rows=3, sample_rule='evenly_spaced_sqlite_rowid', full_row_validation=False)
    assert source.read_bytes() == original
    out = tmp_path / 'plans'
    assert main([str(source), '--out', str(out), '--sample-size', '3']) == 0
    before = {p.name: p.read_bytes() for p in out.iterdir()}
    assert main([str(source), '--out', str(out), '--sample-size', '3']) == 0
    assert {p.name: p.read_bytes() for p in out.iterdir()} == before
    assert source.read_bytes() == original
    assert not list(out.glob('*.sqlite'))
    with pytest.raises(SystemExit):
        main([str(source), '--out', str(out), '--apply'])


def test_plan_cannot_overwrite_previous_different_run(tmp_path):
    source = tmp_path / 'project.sqlite'
    write_source(source, meta(10.))
    out = tmp_path / 'plans'
    main([str(source), '--out', str(out), '--sample-size', '3'])
    with sqlite3.connect(source) as db:
        db.execute("UPDATE metadata SET value='20' WHERE key='scale_calibration'")
    with pytest.raises(FileExistsError, match='fresh output directory'):
        main([str(source), '--out', str(out), '--sample-size', '3'])


def test_conditional_candidate_never_enters_automatic_bucket(monkeypatch):
    from scripts import plan_scale_migration as planning
    candidate = dict(type='homography', diagnostics=dict(validation_level='conditional_minimum_constraints'))
    monkeypatch.setattr(planning, 'resolve_effective_scale_calibration', lambda *a, **k: (candidate, {'status': 'derived_directional_scale'}))
    monkeypatch.setattr(planning, 'calibration_to_json_value', lambda value: value)
    result = classify_scale(meta(dict(type='projective_1d', lines=[LINE])))
    assert result['classification'] == 'needs_review'
    assert result['reasons'] == ['conditional_fit_requires_review']


def test_live_wal_is_read_as_part_of_snapshot_and_fingerprinted(tmp_path):
    source = tmp_path / 'live.sqlite'
    write_source(source, meta(10.))
    with sqlite3.connect(source) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute("UPDATE metadata SET value='20' WHERE key='scale_calibration'")
        writer.commit()
        original = source.read_bytes()
        result = plan_file(source, sample_size=3)
        assert result['previous_scale'] == 20
        assert result['source_identity']['wal_bytes'] > 0
        assert result['source_identity']['wal_sha256']
        assert result['source_unchanged']
        assert source.read_bytes() == original


@pytest.mark.parametrize('old', [10., dict(type='projective_1d', mean=8., lines=[LINE])])
def test_proposed_scale_is_idempotent_when_reviewed_in_memory(old):
    first = classify_scale(meta(old))
    assert first['classification'] == 'automatic'
    second = classify_scale(meta(first['candidate_scale']))
    assert second['classification'] == 'unchanged'
    assert second['candidate_scale'] == first['candidate_scale']


def test_scale_unchanged_but_missing_camera_solution_gets_separate_freeze_plan():
    prior = meta(dict(type='affine',matrix_px_to_cm=[[.1,0,0],[0,.1,0],[0,0,1]]))
    camera = dict(enabled=True,model='translation',keyframes={'1':[[0.,0.]],'3':[[2.,0.]]})
    prior['camera_anchor_keyframes'] = camera
    result = plan_metadata(prior,ROWS)
    assert result['scale_classification'] == 'unchanged'
    assert result['classification'] == 'automatic'
    assert result['camera']['action'] == 'freeze_existing_policy_without_model_change'
    assert result['candidate_camera']['model'] == camera['model']
    assert result['candidate_camera']['keyframes'] == camera['keyframes']
    assert result['candidate_camera']['resolved_motion']['id']
    assert 'resolved_motion' not in camera
    assert result['candidate_scale'] == prior['scale_calibration']
    assert result['sample_comparison']['max_coordinate_delta_cm'] == 0.


def test_corrupt_saved_camera_solution_is_blocked_instead_of_silently_refitted():
    from core.camera_solution import freeze_camera_solution
    prior = meta(10.)
    prior['camera_anchor_keyframes'] = freeze_camera_solution(dict(enabled=True,model='translation',
        keyframes={'1':[[0.,0.]],'3':[[2.,0.]]}),3)
    prior['camera_anchor_keyframes']['resolved_motion']['id']='corrupt'
    result=plan_metadata(prior,ROWS)
    assert result['classification']=='blocked'
    assert 'invalid_or_stale_saved_camera_solution' in result['reasons']


def test_camera_freeze_preserves_valid_explicit_one_dimensional_analysis():
    from core.scale_calibration import calibration_to_json_value,ruler_line_calibration
    ruler=ruler_line_calibration(LINE,positive_direction_px=[1.,0.])
    saved=calibration_to_json_value(dict(ruler,dimension_intent='1d_only'))
    prior=meta(saved)
    prior['camera_anchor_keyframes']=dict(enabled=True,model='translation',keyframes={'1':[[0.,0.]],'3':[[2.,0.]]})
    result=plan_metadata(prior,ROWS.assign(y=10.))
    assert result['classification']=='automatic'
    assert result['scale_classification']=='unchanged'
    assert result['sample_comparison']['coordinate_dimension']=='1d'
    assert result['sample_comparison']['paired']==3
    assert result['sample_comparison']['max_coordinate_delta_cm']==0.
