"""Regression tests for historical evidence and the 0.75.10 closing changes."""
import copy
import numpy as np
import pytest
from core.geometry_revision import inspect_revision
from core.scale_calibration import (prepare_ruler_evidence, RulerIntervalError,
    resolve_effective_scale_calibration, fixed_local_field, fit_planar_calibration,
    planar_metric_points)

ROI = [[0, 0], [240, 0], [240, 180], [0, 180]]
LINE = dict(id='L1', points=[[20,20], [100,20], [160,20]], segments_cm=[10.,10.])
ANGLE = dict(type='angle', line_a='L1', line_b='D', deg=90.)

@pytest.mark.parametrize('key', ['lengths_cm','segments_cm','segment_cm'])
def test_empty_old_direction_lengths_do_not_make_it_a_metric_ruler(key):
    bar = dict(id='D', points=[[20,20],[20,100]], **{key: []})
    lines, measured = prepare_ruler_evidence([LINE, bar], [ANGLE])
    assert lines[1]['role'] == 'direction_only'
    assert [line['id'] for line in measured] == ['L1']
    with pytest.raises(RulerIntervalError):
        prepare_ruler_evidence([LINE, dict(bar, role='metric_ruler')], [ANGLE])
    with pytest.raises(RulerIntervalError):
        prepare_ruler_evidence([LINE, dict(bar, **{key:[None]})], [ANGLE])


def test_implicit_one_direction_old_field_completed_without_modifying_saved_model():
    prior = dict(type='local_field', mean=7., lines=[LINE])
    old = copy.deepcopy(prior)
    candidate, report = resolve_effective_scale_calibration(prior, image_size=(240,180), mode='upgrade_candidate')
    assert report['status'] == 'derived_directional_scale'
    assert candidate['geometry_engine_version'] == 'restricted-ruler-v2'
    assert candidate['original_scale_model'] == 'local_field'
    metric = planar_metric_points(candidate, LINE['points'], LINE['points'][0])
    np.testing.assert_allclose(np.linalg.norm(np.diff(metric,axis=0),axis=1),[10,10])
    assert prior == old
    from core.scale_calibration import calibration_to_json_value, normalize_calibration
    legacy_final = calibration_to_json_value(normalize_calibration(prior))
    saved, _ = resolve_effective_scale_calibration(legacy_final, image_size=(240,180), mode='saved')
    assert saved['type'] == 'local_field'
    migration = inspect_revision(dict(info_video=dict(width=240,height=180),scale_calibration=prior))
    assert migration['status'] == 'review'
    assert migration['previous']['scale_calibration'] == old
    assert migration['candidate']['scale_calibration']['geometry_engine_version'] == 'restricted-ruler-v2'


def test_legacy_two_direction_field_and_explicit_fixed_field_not_replaced():
    other = dict(id='L2',points=[[20,20],[20,100]],length_cm=9.)
    prior = dict(type='local_field', mean=7., lines=[LINE,other])
    cal, report = resolve_effective_scale_calibration(prior, image_size=(240,180), mode='upgrade_candidate')
    assert cal['type']=='local_field' and report['status']=='saved_model'
    explicit = fixed_local_field(dict(type='local_field',lines=[LINE]), anchor_px=[0,0],domain_px=[0,0,240,180])
    cal, report = resolve_effective_scale_calibration(explicit, image_size=(240,180), mode='upgrade_candidate')
    assert cal['geometry_engine_version']=='fixed-local-field-v2' and report['status']=='saved_model'


def test_old_directional_field_missing_interval_is_not_completed():
    old = dict(type='local_field', mean=7., lines=[dict(LINE,segments_cm=[10.,None])])
    cal, report = resolve_effective_scale_calibration(old, image_size=(240,180), mode='upgrade_candidate')
    assert cal is None and report['status']=='incomplete_ruler_intervals'


def test_direct_planar_fit_rejects_missing_metric_interval():
    old = dict(LINE,segments_cm=[10.,None])
    other = dict(id='L2',points=[[20,20],[20,100]],length_cm=10.)
    with pytest.raises(RulerIntervalError):
        fit_planar_calibration([old,other],[],pixel_corners=ROI)


def test_csv_and_sqlite_old_field_require_an_explicit_saved_upgrade(tmp_path):
    import json
    import pandas as pd
    from core.annotation_store import ResultStore
    from examples.analysis_example.utils.readers import read_csv, read_sqlite
    rows = pd.DataFrame(dict(frame=[1,2],track_id=[1,1],x=[100.,160.],y=[20.,40.]))
    meta = dict(info_video=dict(width=240,height=180,fps=25,total_frames=2),info_points={},
                scale_calibration=dict(type='local_field',mean=7.,lines=[LINE]))
    path = tmp_path / 'old.csv'
    rows.to_csv(path,index=False)
    path.with_suffix('.metadata.json').write_text(json.dumps(meta),encoding='utf-8')
    sql = tmp_path / 'source.sqlite'
    with ResultStore(sql) as store:
        store.save(rows, metadata_values=meta)
    result, reference = read_csv(path), read_sqlite(sql)
    for out in (result, reference):
        assert out.attrs['metadata']['metric_coordinate_contract']['scale_status'] == 'needs_scale_upgrade'
        assert out.analysis_admission.eq('excluded_needs_scale_upgrade').all()
        assert not out.point_valid.any()
    np.testing.assert_allclose(result[['x_raw','y_raw']],reference[['x_raw','y_raw']])


def test_invalid_length_intent_survives_normalization():
    from core.scale_calibration import normalize_line
    bar = dict(id='D', points=[[20,20],[20,100]], lengths_cm=[None])
    with pytest.raises(RulerIntervalError):
        prepare_ruler_evidence([LINE, normalize_line(bar)], [ANGLE])


def test_confirmed_cfr_repairs_nominal_field_rate_without_overriding_pts(tmp_path):
    import json
    import pandas as pd
    from core.annotation_geometry import registered_annotation_rows
    from core.annotation_store import ResultStore
    from examples.analysis_example.utils.readers import read_csv, read_sqlite
    rows = pd.DataFrame(dict(frame=[1,2,3],track_id=[1,1,1],x=[40.,50.,60.],y=[20.,20.,20.]))
    meta = dict(info_video=dict(width=240,height=180,fps=50,total_frames=3), info_points={}, scale_calibration=10.)
    old, contract = registered_annotation_rows(rows, meta)
    np.testing.assert_allclose(old['geometry_time_us'],[0,20000,40000])
    assert contract['timeline']['rate_verified'] is False
    path = tmp_path/'field_rate.sqlite'
    with ResultStore(path) as store:
        store.save(rows, metadata_values=meta)
    csv = tmp_path/'field_rate.csv'
    rows.assign(**old).to_csv(csv,index=False)
    csv.with_suffix('.metadata.json').write_text(json.dumps(dict(meta,metric_coordinate_contract=contract)),encoding='utf-8')
    for read, name in ((read_sqlite,path),(read_csv,csv)):
        out = read(name,assume_cfr=True,fps=25.)
        np.testing.assert_allclose(out.geometry_time_us,[0,40000,80000])
        np.testing.assert_allclose(out.time_s,[0,.04,.08])
        assert out.attrs['time_basis']=='user_confirmed_cfr'
        assert out.attrs['metadata']['metric_coordinate_contract']['timeline']['fps']==25.
        np.testing.assert_allclose(out.x,[4.,5.,6.])
    exact = dict(meta, geometry_timeline=dict(pts_us=[0,40000,120000],fps=25.))
    corrected, report = registered_annotation_rows(rows, exact, confirmed_cfr_fps=50.)
    np.testing.assert_allclose(corrected['geometry_time_us'],[0,40000,120000])
    assert report['timeline']['timestamp_source']=='pts'
    assert report['timeline']['rate_verified'] is True


def test_exact_source_pts_take_priority_over_nominal_camera_timeline():
    import pandas as pd
    from core.annotation_geometry import registered_annotation_rows
    from core.camera_geometry import CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY
    camera = dict(enabled=True, model='translation',geometry_engine_version=CAMERA_ENGINE_V2,
        keyframes={1:[[0.,0.]],3:[[0.,0.]]},
        review=dict(policy=CAMERA_REVIEW_POLICY,roi_px=[[0,0],[100,0],[100,100],[0,100]],
                    observation_sigma_px=1.,max_disagreement_px=2.,timeline=dict(fps=50.,pts_us=[])))
    from core.camera_solution import freeze_camera_solution
    camera = freeze_camera_solution(camera, 3)
    rows = pd.DataFrame(dict(frame=[1,2,3],x=[10.,10.,10.],y=[20.,20.,20.]))
    values, contract = registered_annotation_rows(rows,dict(camera_anchor_keyframes=camera,scale_calibration=10.,
        geometry_timeline=dict(pts_us=[0,40000,120000],fps=25.),info_video=dict(width=100,height=100,fps=50.)))
    np.testing.assert_allclose(values['geometry_time_us'],[0,40000,120000])
    assert contract['timeline']['timestamp_source']=='pts'


def test_clock_correction_does_not_rebase_legacy_hive_relative_csv(tmp_path):
    import json
    import pandas as pd
    from core.annotation_geometry import registered_annotation_rows, geometry_fingerprint
    from examples.analysis_example.utils.readers import read_csv
    rows = pd.DataFrame(dict(frame=[1,2],track_id=[1,1],x=[40.,50.],y=[20.,20.]))
    meta = dict(info_video=dict(width=240,height=180,fps=50,total_frames=2),info_points={},scale_calibration=10.)
    values, basis = registered_annotation_rows(rows,meta)
    basis.update(version=2,space='registered_hive')
    basis['id'] = geometry_fingerprint({key: value for key,value in basis.items() if key != 'id'})
    # The historical coordinate contract already has a different reference.
    values.update(metric_contract_id=basis['id'],registered_x_cm=[-5.,-4.],registered_y_cm=[1.,1.])
    path=tmp_path/'legacy.csv'
    rows.assign(**values).to_csv(path,index=False)
    path.with_suffix('.metadata.json').write_text(json.dumps(dict(meta,metric_coordinate_contract=basis)),encoding='utf-8')
    out=read_csv(path,scale_mode='saved',assume_cfr=True,fps=25.)
    assert out.attrs['metadata']['metric_coordinate_contract']['space']=='registered_hive'
    np.testing.assert_allclose(out.x,[-5.,-4.])
    np.testing.assert_allclose(out.time_s,[0.,.04])


@pytest.mark.parametrize('line,diagnostic', [
    (dict(LINE, segments_cm=[None,None]),'incomplete_ruler_intervals'),
    (dict(LINE, points=[[20,20],None,None]),'missing_ruler_points'),
])
def test_old_implicit_field_cannot_fabricate_missing_ruler_from_a_mean(line,diagnostic):
    saved=dict(type='local_field',mean=7.,lines=[line])
    cal, report=resolve_effective_scale_calibration(saved,image_size=(240,180), mode='upgrade_candidate')
    assert cal is None and report['status']==diagnostic


@pytest.mark.parametrize('other', [
    dict(pts_us=[0,41000,100000]),
    dict(pts_us=[0,40000,100000], video_sample_sha256='another source'),
    dict(pts_us=[0,40000,100000], width=320),
])
def test_conflicting_exact_clocks_are_rejected(other):
    from core.annotation_geometry import resolve_analysis_timeline
    source = dict(pts_us=[0,40000,100000], video_sample_sha256='source', width=240)
    with pytest.raises(ValueError, match='conflict'):
        resolve_analysis_timeline(dict(geometry_timeline=source), dict(timeline=other))


@pytest.mark.parametrize('times', [[0,40000,40000], [0,float('nan'),80000], [0,40000], [0,True,80000]])
def test_exact_clock_rejects_invalid_picture_index(times):
    from core.annotation_geometry import resolve_analysis_timeline
    with pytest.raises(ValueError, match='PTS'):
        resolve_analysis_timeline(dict(geometry_timeline=dict(pts_us=times, decoded_picture_count=3)))


def test_source_clock_binds_legacy_csv_without_changing_saved_coordinates(tmp_path):
    import json
    import pandas as pd
    from core.annotation_geometry import registered_annotation_rows, geometry_fingerprint
    from examples.analysis_example.utils.readers import read_csv
    rows = pd.DataFrame(dict(frame=[1,2,3],track_id=[1,1,1],x=[40.,50.,60.],y=[20.,20.,20.]))
    meta = dict(info_video=dict(width=240,height=180,fps=50,total_frames=3),
                info_points={},scale_calibration=10.)
    values,basis = registered_annotation_rows(rows,meta)
    basis.update(version=2,space='registered_hive')
    basis['id'] = geometry_fingerprint({key: value for key,value in basis.items() if key != 'id'})
    values.update(metric_contract_id=basis['id'],registered_x_cm=[-5.,-4.,-3.])
    path=tmp_path/'legacy.csv'
    rows.assign(**values).to_csv(path,index=False)
    meta['geometry_timeline']=dict(pts_us=[0,40000,120000],decoded_picture_count=3)
    sidecar=path.with_suffix('.metadata.json')
    sidecar.write_text(json.dumps(dict(meta,metric_coordinate_contract=basis)),encoding='utf-8')
    out=read_csv(path,scale_mode='saved')
    assert out.attrs['time_basis']=='pts'
    assert out.attrs['metadata']['metric_coordinate_contract']['space']=='registered_hive'
    np.testing.assert_allclose(out.x,[-5.,-4.,-3.])
    np.testing.assert_allclose(out.time_s,[0.,.04,.12])
    conflicting = dict(meta, camera_anchor_keyframes=dict(review=dict(timeline=dict(pts_us=[0,40000,80000]))))
    sidecar.write_text(json.dumps(dict(conflicting,metric_coordinate_contract=basis)),encoding='utf-8')
    with pytest.raises(ValueError, match='conflict'):
        read_csv(path,scale_mode='saved')


def test_sqlite_registration_validates_raw_camera_pts_before_numeric_coercion():
    import pandas as pd
    from core.annotation_geometry import registered_annotation_rows
    from core.camera_geometry import CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY
    camera = dict(enabled=True, model='translation', geometry_engine_version=CAMERA_ENGINE_V2,
        keyframes={1:[[0.,0.]],3:[[0.,0.]]},
        review=dict(policy=CAMERA_REVIEW_POLICY,roi_px=[[0,0],[100,0],[100,100],[0,100]],
                    observation_sigma_px=1.,max_disagreement_px=2.,timeline=dict(pts_us=[0,40000.7,80000])))
    rows = pd.DataFrame(dict(frame=[1,2,3],x=[10.,10.,10.],y=[20.,20.,20.]))
    with pytest.raises(ValueError, match='PTS'):
        registered_annotation_rows(rows,dict(camera_anchor_keyframes=camera,scale_calibration=10.))
