"""Final parameters are saved once; analysis never refits Scale or Camera."""
import copy
import json

import numpy as np
import pandas as pd
import pytest

from core.annotation_geometry import registered_annotation_rows
from core.annotation_store import ResultStore
from core.scale_calibration import (calibration_to_json_value, fixed_local_field,
    resolve_effective_scale_calibration, ruler_line_calibration)
from examples.analysis_example.utils.readers import read_csv, read_sqlite

ROWS = pd.DataFrame(dict(frame=[1,2,3],track_id=[1,1,1],x=[30.,80.,130.],y=[10.,10.,10.]))
LINE = dict(id='L1', points=[[10.,10.],[110.,10.],[170.,10.]], segments_cm=[10.,10.], reference_frame=1, placement_frame=1)
VIDEO = dict(width=200,height=150,fps=25,total_frames=3)


def save_pair(tmp_path, model, *, camera=None):
    metadata = dict(info_video=VIDEO,info_points={},scale_calibration=model)
    if camera is not None:
        metadata['camera_anchor_keyframes'] = camera
    sqlite = tmp_path/'source.sqlite'
    with ResultStore(sqlite) as store:
        store.save(ROWS,metadata_values=metadata)
    columns, contract = registered_annotation_rows(ROWS,metadata)
    csv = tmp_path/'source.csv'
    ROWS.assign(**columns).to_csv(csv,index=False)
    csv.with_suffix('.metadata.json').write_text(json.dumps(dict(metadata,metric_coordinate_contract=contract)),encoding='utf-8')
    return sqlite,csv,columns,contract


def prohibit_fitting(monkeypatch):
    from core import scale_calibration as scale
    from core import camera_solution as camera
    def forbidden(*args, **kwargs):
        raise AssertionError('Analysis called an optimizer or fit constructor')
    for name in ('fit_planar_calibration','fit_directional_scale','fit_ruler_line','_fit_line_run',
                 'ruler_line_calibration','fixed_local_field','derive_calibration'):
        if hasattr(scale,name):
            monkeypatch.setattr(scale,name,forbidden)
    monkeypatch.setattr(camera,'saved_camera_motion',forbidden)


@pytest.mark.parametrize('kind',['uniform','affine','homography','ruler_1d','local_field'])
def test_saved_scale_models_load_without_any_fit_constructor(tmp_path,monkeypatch,kind):
    if kind == 'uniform':
        model = calibration_to_json_value(dict(type='uniform',mean=10.,geometry_engine_version='uniform-v2'))
    elif kind == 'affine':
        model = calibration_to_json_value(dict(type='affine',matrix_px_to_cm=[[.1,0,0],[0,.2,0],[0,0,1]],lines=[LINE]))
    elif kind == 'homography':
        model,_ = resolve_effective_scale_calibration(dict(type='projective_1d',lines=[LINE],mean=8.),
            image_size=(200,150),mode='upgrade_candidate')
        model = calibration_to_json_value(model)
    elif kind == 'ruler_1d':
        fitted = ruler_line_calibration(LINE,positive_direction_px=[1.,0.])
        model = calibration_to_json_value(dict(fitted,dimension_intent='1d_only'))
    else:
        model = calibration_to_json_value(fixed_local_field(dict(type='local_field',lines=[LINE]),
            anchor_px=[0.,0.],domain_px=[0.,0.,200.,150.]))
    assert model['fit_result_version'] == 'scale-fit-result-v1'
    source,csv,expected,contract = save_pair(tmp_path,model)
    before = source.read_bytes()
    prohibit_fitting(monkeypatch)
    for reader,path in ((read_sqlite,source),(read_csv,csv)):
        out = reader(path)
        np.testing.assert_allclose(out.registered_x_cm,expected['registered_x_cm'],equal_nan=True)
        np.testing.assert_allclose(out.registered_y_cm,expected['registered_y_cm'],equal_nan=True)
        assert out.attrs['metadata']['metric_coordinate_contract']['scale_status'] == 'available'
        assert out.attrs['metadata']['scale_calibration'] == model
    assert source.read_bytes() == before


def test_uncommitted_history_is_excluded_without_trying_to_fit(tmp_path,monkeypatch):
    old = dict(type='projective_1d',mean=8.,lines=[LINE])
    source,csv,_,_ = save_pair(tmp_path,old)
    prohibit_fitting(monkeypatch)
    for reader,path in ((read_sqlite,source),(read_csv,csv)):
        out = reader(path)
        assert out.attrs['metadata']['metric_coordinate_contract']['scale_status'] == 'needs_scale_upgrade'
        assert out.analysis_admission.eq('excluded_needs_scale_upgrade').all()
        assert not out.point_valid.any()
        np.testing.assert_allclose(out.x_raw,ROWS.x)
        assert out.attrs['metadata']['scale_calibration'] == old


@pytest.mark.parametrize('reader',[read_sqlite,read_csv])
def test_readers_do_not_expose_upgrade_fitting_mode(tmp_path,reader):
    with pytest.raises(ValueError,match='only load saved Scale results'):
        reader(tmp_path/'absent',scale_mode='upgrade_candidate')


def test_saved_camera_solution_is_replayed_and_its_full_identity_is_checked(tmp_path,monkeypatch):
    from core.camera_solution import freeze_camera_solution
    camera = freeze_camera_solution(dict(enabled=True,model='translation',keyframes={'1':[[0.,0.]],'3':[[2.,0.]]}),3)
    source,csv,expected,contract = save_pair(tmp_path,10.,camera=camera)
    assert contract['camera_solution_sha256'] == camera['resolved_motion']['id']
    prohibit_fitting(monkeypatch)
    for reader,path in ((read_sqlite,source),(read_csv,csv)):
        out = reader(path)
        np.testing.assert_allclose(out.registered_x_cm,expected['registered_x_cm'])
        assert out.camera_version.nunique() == 1
    sidecar=csv.with_suffix('.metadata.json')
    payload=json.loads(sidecar.read_text())
    payload['camera_anchor_keyframes']['resolved_motion']['quality_runs'][0]['quality']['status']='tampered'
    sidecar.write_text(json.dumps(payload),encoding='utf-8')
    with pytest.raises(ValueError,match='saved Camera solution has changed'):
        read_csv(csv)


def test_missing_active_camera_solution_is_not_recomputed(tmp_path,monkeypatch):
    camera = dict(enabled=True,model='translation',keyframes={'1':[[0.,0.]],'3':[[2.,0.]]})
    source,_,_,_ = save_pair(tmp_path,10.,camera=camera)
    prohibit_fitting(monkeypatch)
    out = read_sqlite(source)
    assert not out.point_valid.any()
    assert out.camera_frame_status.eq('missing_saved_camera_solution').all()
    assert not out.registered_x_cm.notna().any()


def test_unmarked_saved_1d_csv_keeps_history_but_does_not_compute_admitted_speeds(tmp_path,monkeypatch):
    model=calibration_to_json_value(ruler_line_calibration(LINE,positive_direction_px=[1.,0.]))
    metadata=dict(info_video=VIDEO,info_points={},scale_calibration=model)
    columns,contract=registered_annotation_rows(ROWS,metadata,scale_mode='saved')
    path=tmp_path/'unmarked_1d.csv'
    ROWS.assign(**columns).to_csv(path,index=False)
    path.with_suffix('.metadata.json').write_text(json.dumps(dict(metadata,metric_coordinate_contract=contract)))
    prohibit_fitting(monkeypatch)
    out=read_csv(path)
    assert out.analysis_admission.eq('excluded_needs_scale_upgrade').all()
    assert out.ruler_speed_cm_s.isna().all()
    replay=read_csv(path,scale_mode='saved')
    assert replay.point_valid.all()
    np.testing.assert_allclose(out.registered_ruler_s_cm,replay.registered_ruler_s_cm)


def test_v4_saved_camera_csv_contract_uses_reference_frame_without_refitting(tmp_path,monkeypatch):
    from core.camera_geometry import CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY
    from core.camera_solution import freeze_camera_solution
    camera=dict(enabled=True,model='translation',geometry_engine_version=CAMERA_ENGINE_V2,
        geometry_reference_frame=1,keyframes={'1':[[0.,0.]],'3':[[2.,0.]]},
        review=dict(policy=CAMERA_REVIEW_POLICY,roi_px=[[0,0],[200,0],[200,150],[0,150]],
                    observation_sigma_px=1.,max_disagreement_px=2.,timeline=dict(fps=25.)))
    camera=freeze_camera_solution(camera,3)
    source,csv,expected,contract=save_pair(tmp_path,10.,camera=camera)
    prohibit_fitting(monkeypatch)
    sql_out,csv_out=read_sqlite(source),read_csv(csv)
    np.testing.assert_allclose(sql_out.registered_x_cm,csv_out.registered_x_cm)
    assert csv_out.point_valid.all()
    assert csv_out.attrs['metadata']['metric_coordinate_contract']['camera_solution_sha256']==camera['resolved_motion']['id']
