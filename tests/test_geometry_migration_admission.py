"""Migration saves trustworthy geometry without inventing unavailable observations."""
import copy
import json
import sqlite3
from contextlib import closing

import numpy as np
import pandas as pd
import pytest

from core.annotation_store import ResultStore
from examples.analysis_example.utils.readers import read_sqlite
from scripts.write_scale_migration import main, write_migration_copy


def make_source(tmp_path, *, frames=(1, 2, 3), scale=10., camera=None, markers=None, extras=None):
    path=tmp_path/'input.sqlite'
    data=dict(frame=list(frames),track_id=[1]*len(frames),x=[30.]*len(frames),y=[20.]*len(frames))
    data.update(extras or {})
    metadata=dict(info_video=dict(total_frames=3,width=600,height=150,fps=25.),
        geometry_timeline=dict(pts_us=[0,40000,80000],end_us=120000,decoded_picture_count=3),
        scale_calibration=copy.deepcopy(scale),info_points=markers or {})
    if camera is not None:
        metadata['camera_anchor_keyframes']=camera
    with ResultStore(path) as store:
        store.save(pd.DataFrame(data),metadata_values=metadata)
    return path


def noisy_ruler(offset=5.):
    points=[[10.+x,10.] for x in (0,100,200+offset,300,400,500)]
    return dict(type='projective_1d',mean=10.,lines=[dict(id='L1',points=points,
        segments_cm=[10.]*5,reference_frame=1)])


def translation():
    return dict(enabled=True,model='translation',keyframes={'1':[[0.,0.]],'3':[[2.,0.]]})


def test_conditional_ruler_can_be_reviewed_without_switching_model(tmp_path):
    source=make_source(tmp_path,scale=noisy_ruler())
    before=source.read_bytes()
    project=dict(source=str(source))
    pending=write_migration_copy(project,tmp_path/'copies')
    assert pending['classification']=='needs_review'
    assert pending['reasons']==['conditional_fit_requires_review']
    assert pending['candidate_scale']['geometry_engine_version']=='restricted-ruler-v2'
    assert pending['analysis_ready']
    assert not write_migration_copy(dict(project,approval_id='wrong'),tmp_path/'copies',apply=True).get('published')
    approved=write_migration_copy(dict(project,approval_id=pending['approval_id']),tmp_path/'copies',apply=True)
    assert approved['geometry_published'] and approved['analysis_ready'] and approved['explicitly_approved']
    saved=read_sqlite(approved['published']).attrs['metadata']
    assert saved['scale_calibration']['fit_result_version']=='scale-fit-result-v1'
    assert saved['geometry_revision']['previous']['scale_calibration']==noisy_ruler()
    assert source.read_bytes()==before


def test_ruler_approval_is_bound_to_analysis_window_and_uncertainty(tmp_path):
    source=make_source(tmp_path,scale=noisy_ruler())
    original=dict(source=str(source),analysis_range=[1,3])
    pending=write_migration_copy(original,tmp_path/'copies')
    changed=write_migration_copy(dict(original,analysis_range=[1,2],approval_id=pending['approval_id']),
        tmp_path/'copies',apply=True)
    assert changed['approval_id']!=pending['approval_id'] and not changed.get('published')
    revised=write_migration_copy(dict(original,click_sigma_px=2.),tmp_path/'copies')
    assert revised['click_uncertainty']['requested_sigma_px']==2.
    assert revised['approval_id']!=pending['approval_id']
    assert revised['candidate_scale']['fit_tolerances']['click_sigma_px']==2.


def test_uncertainty_never_completes_missing_measured_intervals(tmp_path):
    ruler=noisy_ruler()
    ruler['lines'][0]['segments_cm'][1]=None
    source=make_source(tmp_path,scale=ruler)
    result=write_migration_copy(dict(source=str(source),click_sigma_px=500.),tmp_path/'copies',apply=True)
    assert result['classification']=='blocked' and not result.get('published')
    assert 'incomplete_ruler_intervals' in result['reasons']


def test_missing_origin_can_save_geometry_without_claiming_analysis_ready(tmp_path):
    source=make_source(tmp_path,camera=translation(),markers=dict(hive_x_px=10.,hive_y_px=15.))
    before=source.read_bytes()
    project=dict(source=str(source))
    regular=write_migration_copy(project,tmp_path/'ordinary',apply=True)
    assert not regular.get('published') and not regular['analysis_ready']
    result=write_migration_copy(dict(project,publication_scope='geometry_only'),tmp_path/'geometry',apply=True)
    assert result['geometry_published'] and not result['analysis_ready']
    assert result['status_in_analysis_range']=={'unregistered_origin':3}
    out=read_sqlite(result['published'])
    assert not out.point_valid.any()
    saved=out.attrs['metadata']
    assert saved['camera_anchor_keyframes']['resolved_motion']['frame_count']==3
    assert saved['scale_calibration']['fit_result_version']=='scale-fit-result-v1'
    assert saved['info_points']==dict(hive_x_px=10.,hive_y_px=15.)
    assert saved['geometry_revision']['validation_scope']['analysis_ready'] is False
    assert source.read_bytes()==before


def test_geometry_only_batch_is_partial_completion_with_clear_receipt(tmp_path):
    source=make_source(tmp_path,camera=translation(),markers=dict(hive_x_px=10.,hive_y_px=15.))
    manifest=tmp_path/'manifest.json'
    manifest.write_text(json.dumps([dict(source=str(source),publication_scope='geometry_only')]))
    directory=tmp_path/'geometry'
    assert main(['--manifest',str(manifest),'--out',str(directory),'--apply'])==1
    report=json.loads((directory/'written-revisions.json').read_text())
    assert report['publication_summary']==dict(geometry_published=1,analysis_ready_published=0,
        geometry_only_published=1,unverified_time_published=0,unpublished=0)


def test_outside_window_bad_frame_ids_require_receipt_and_remain_raw(tmp_path):
    source=make_source(tmp_path,frames=(-2,-1,0,1,2,3))
    before=source.read_bytes()
    project=dict(source=str(source),analysis_range=[1,3])
    with pytest.raises(ValueError,match='invalid_rows_policy'):
        write_migration_copy(project,tmp_path/'copies',apply=True)
    result=write_migration_copy(dict(project,invalid_rows_policy='preserve_exclude_outside_analysis',
        invalid_rows_reason='Reviewed source window is 1–3; prior negative rows retain their original IDs.'),
        tmp_path/'copies',apply=True)
    assert result['geometry_published'] and result['analysis_ready']
    assert result['row_exclusions']['source_frames']==[-2,-1,0]
    out=read_sqlite(result['published'])
    assert out.frame.tolist()==[-2,-1,0,1,2,3]
    assert out.point_valid.tolist()==[False,False,False,True,True,True]
    assert out.attrs['metadata']['geometry_revision']['validation_scope']['row_exclusions']['count']==3
    assert source.read_bytes()==before


@pytest.mark.parametrize('frames,bounds,error', [
    ((1,1.5,3),[1,3],'inside the analysis range'),
    ((float('nan'),2,3),[1,3],'unknown source picture IDs'),
    ((1,2,3),[1.2,3],'boundaries must be integer'),
])
def test_scope_never_guesses_unknown_or_fractional_frame_evidence(tmp_path,frames,bounds,error):
    source=make_source(tmp_path,frames=frames)
    with pytest.raises(ValueError,match=error):
        write_migration_copy(dict(source=str(source),analysis_range=bounds,
            invalid_rows_policy='preserve_exclude_outside_analysis',invalid_rows_reason='checked'),
            tmp_path/'copies',apply=True)


def test_reused_revision_must_preserve_its_full_history(tmp_path):
    source=make_source(tmp_path)
    project=dict(source=str(source))
    directory=tmp_path/'copies'
    result=write_migration_copy(project,directory,apply=True)
    with closing(sqlite3.connect(result['published'])) as db:
        history=json.loads(db.execute("SELECT value FROM metadata WHERE key='geometry_revision'").fetchone()[0])
        history['previous']['scale_calibration']=999.
        db.execute("UPDATE metadata SET value=? WHERE key='geometry_revision'",(json.dumps(history),))
        db.commit()
    with pytest.raises(ValueError,match='historical provenance'):
        write_migration_copy(project,directory,apply=True)


def test_reader_honors_explicit_2d_admission_and_reports_correct_denominator(tmp_path):
    source=make_source(tmp_path,extras=dict(analysis_keep=[1,0,'false']))
    out=read_sqlite(source)
    assert out.metric_status.eq('valid').all()
    assert out.point_valid.tolist()==[True,False,False]
    assert out.analysis_admission.tolist()==['included','excluded_analysis_keep','excluded_analysis_keep']
    assert out.attrs['analysis_geometry_qc']['included']==1
    assert out.attrs['analysis_geometry_qc']['excluded_analysis_keep']==2
    assert out.registered_x_cm.notna().all()


def test_nominal_vfr_rate_never_enters_analysis_ready_registry(tmp_path):
    source=make_source(tmp_path)
    with closing(sqlite3.connect(source)) as db:
        db.execute("DELETE FROM metadata WHERE key='geometry_timeline'")
        info=json.loads(db.execute("SELECT value FROM metadata WHERE key='info_video'").fetchone()[0])
        info.update(fps=29.97,variable_frame_rate=True)
        db.execute("UPDATE metadata SET value=? WHERE key='info_video'",(json.dumps(info),))
        db.commit()
    result=write_migration_copy(dict(source=str(source)),tmp_path/'copies',apply=True)
    assert result['geometry_published'] and result['geometry_ready']
    assert not result['metric_time_ready'] and not result['analysis_ready']
    assert result['time']['publication_limit']=='geometry_only_until_source_timing_is_verified'
    read=read_sqlite(result['published'])
    assert not read.attrs['metadata']['metric_coordinate_contract']['timeline']['rate_verified']


def test_confirmed_cfr_declaration_survives_sqlite_reopen(tmp_path):
    source=make_source(tmp_path)
    with closing(sqlite3.connect(source)) as db:
        db.execute("DELETE FROM metadata WHERE key='geometry_timeline'")
        db.commit()
    result=write_migration_copy(dict(source=str(source),confirmed_cfr_fps=25.,
        timing_evidence='Source inspection confirms 25 decoded pictures per second and a constant interval.'),
        tmp_path/'copies',apply=True)
    assert result['metric_time_ready'] and result['analysis_ready'] and result['geometry_published']
    out=read_sqlite(result['published'])
    clock=out.attrs['metadata']['metric_coordinate_contract']['timeline']
    assert clock['timestamp_source']=='user_confirmed_cfr' and clock['rate_verified']
    np.testing.assert_allclose(out.time_s,[0.,.04,.08])
    assert clock['cfr_confirmation']['fps']==25.


def test_ordinary_many_tick_click_noise_does_not_force_manual_migration():
    from scripts.plan_scale_migration import plan_metadata
    rng=np.random.default_rng(0)
    truth=np.column_stack([20.+20.*np.arange(40),np.full(40,20.)])
    line=dict(id='L1',points=(truth+rng.normal(0.,1.,truth.shape)).tolist(),segments_cm=[1.]*39,reference_frame=1)
    metadata=dict(info_video=dict(width=900,height=150,fps=25.,total_frames=3),
        scale_calibration=dict(type='projective_1d',mean=20.,lines=[line]))
    untouched=copy.deepcopy(metadata)
    rows=pd.DataFrame(dict(frame=[1,2,3],track_id=1,x=[80.,200.,600.],y=20.))
    result=plan_metadata(metadata,rows)
    assert result['classification']=='automatic'
    assert set(result['nonblocking_warnings'])=={'noise_tolerated_residual','noise_tolerated_ruler_observation'}
    assert result['candidate_scale']['diagnostics']['validation_level']=='declared_ruler_assumption'
    assert result['contracts']['after']['scale_status']=='available'
    assert result['sample_comparison']['after_status']=={'valid':3}
    assert metadata==untouched


def test_gross_bad_tick_cannot_use_warning_admission_or_approval(tmp_path):
    source=make_source(tmp_path,scale=noisy_ruler(offset=20.))
    project=dict(source=str(source))
    pending=write_migration_copy(project,tmp_path/'copies')
    assert pending['classification'] in ('blocked','needs_review')
    assert pending['resolution']['status']=='ruler_review_required'
    # A historical mapping may still be replayable; a failed new fit must not
    # become an approved replacement merely because old coordinates exist.
    assert pending['candidate_scale']['type']=='projective_1d'
    result=write_migration_copy(dict(project,approval_id=pending.get('approval_id')),tmp_path/'copies',apply=True)
    assert not result.get('published')
