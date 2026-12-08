import json

import numpy as np
import pandas as pd
import pytest

from core.annotation_geometry import registered_annotation_rows
from core.scale_calibration import (calibration_to_json_value, fit_planar_calibration,
                                    planar_metric_points, ruler_line_calibration)

ROI = [[0, 0], [240, 0], [240, 180], [0, 180]]
META = dict(info_video=dict(width=240, height=180, fps=25, total_frames=3))
LINE = dict(id='L1', points=[[20, 20], [100, 20], [160, 20]], segments_cm=[10., 10.])
ROWS = pd.DataFrame(dict(frame=[1, 2, 3], track_id=[1, 1, 1], x=[100., 160., 170.], y=[20., 20., 60.]))


def test_gradient_is_fitted_in_upgrade_and_analysis_loads_only_saved_result():
    from core.scale_calibration import resolve_effective_scale_calibration, normalize_calibration
    original = dict(type='projective_1d', lines=[LINE], mean=7.)
    before = json.dumps(original)
    _, pending = registered_annotation_rows(ROWS, dict(META, scale_calibration=original))
    assert pending['scale_status'] == 'needs_scale_upgrade'
    candidate, decision = resolve_effective_scale_calibration(original, image_size=(240,180), mode='upgrade_candidate')
    assert decision['status'] == 'derived_directional_scale'
    committed = calibration_to_json_value(candidate)
    values, contract = registered_annotation_rows(ROWS, dict(META, scale_calibration=committed))
    assert values['coordinate_dimension'] == '2d'
    assert contract['scale']['version'] == 'restricted-ruler-v2'
    np.testing.assert_allclose(values['registered_y_cm'][1] - values['registered_y_cm'][0], 10.)
    legacy_saved = calibration_to_json_value(normalize_calibration(original))
    old, old_contract = registered_annotation_rows(ROWS, dict(META, scale_calibration=legacy_saved), scale_mode='saved')
    assert old_contract['scale']['model'] == 'projective_1d'
    assert not np.allclose(values['registered_x_cm'], old['registered_x_cm'])
    assert json.dumps(original) == before


def test_unmarked_ruler_needs_upgrade_and_explicit_one_dimensional_intent_survives():
    stored = calibration_to_json_value(ruler_line_calibration(LINE, positive_direction_px=[1., 0.]))
    _, contract = registered_annotation_rows(ROWS, dict(META, scale_calibration=stored))
    assert contract['scale_status'] == 'needs_scale_upgrade'
    flagged = calibration_to_json_value(dict(stored, dimension_intent='1d_only'))
    assert flagged['dimension_intent'] == '1d_only'
    _, contract = registered_annotation_rows(ROWS, dict(META, scale_calibration=flagged))
    assert contract['coordinate_dimension'] == '1d'


@pytest.mark.parametrize('line,diagnostic', [
    (dict(LINE, segments_cm=[10., None]), 'incomplete_ruler_intervals'),
    (dict(LINE, segments_cm=[10., float('nan')]), 'incomplete_ruler_intervals'),
    (dict(LINE, points=[[20, 20], None, [160, 20]]), 'missing_ruler_points'),
    (dict(LINE, points=LINE['points'][:2]), 'missing_ruler_points'),
    (dict(id='L1', points=LINE['points'], length_cm=20.), 'incomplete_ruler_intervals'),
])
def test_never_fill_missing_along_scale_details(line, diagnostic):
    from core.scale_calibration import resolve_effective_scale_calibration
    prior = dict(type='projective_1d', mean=7., lines=[line])
    coords, contract = registered_annotation_rows(ROWS, dict(META, scale_calibration=prior, scale_px_per_cm=7.))
    assert contract['coordinate_dimension'] == 'pixel'
    assert contract['scale_status'] == 'needs_scale_upgrade'
    assert np.isnan(coords['registered_x_cm']).all()
    candidate, report = resolve_effective_scale_calibration(prior, image_size=(240,180), mode='upgrade_candidate')
    assert candidate is None and report['status'] == diagnostic


def test_modelled_two_dimensional_data_stays_authoritative():
    prior = dict(type='affine', matrix_px_to_cm=[[.1, 0, 0], [0, .2, 0], [0, 0, 1]], lines=[LINE])
    values, contract = registered_annotation_rows(ROWS, dict(META, scale_calibration=prior))
    assert contract['scale']['model'] == 'affine'
    np.testing.assert_allclose(values['registered_x_cm'], ROWS.x * .1)
    np.testing.assert_allclose(values['registered_y_cm'], ROWS.y * .2)


def test_complete_parallel_rulers_validate_all_intervals_and_identify_conflict():
    from core.scale_calibration import RulerLengthConflict, fit_directional_scale, prepare_ruler_evidence

    a = dict(id='A', points=[[10, 20], [110, 20]], length_cm=10.)
    b = dict(id='B', points=[[10, 80], [110, 80]], length_cm=10.)
    lines, measured = prepare_ruler_evidence([a, b], [])
    calibration, mode = fit_directional_scale(lines, measured, [], pixel_corners=ROI)
    assert mode == 'uniform'
    assert len(calibration['lines']) == 2
    lines, measured = prepare_ruler_evidence([a, dict(b, length_cm=14.)], [])
    with pytest.raises(RulerLengthConflict) as hit:
        fit_directional_scale(lines, measured, [], pixel_corners=ROI)
    assert (hit.value.ruler_id, hit.value.segment) == ('B', 0)


def test_unmeasured_direction_bars_only_contribute_to_manual_angles():
    from core.scale_calibration import prepare_ruler_evidence, fit_directional_scale

    one = dict(id='A', points=[[10, 20], [110, 20]], length_cm=10.)
    b = dict(id='B', points=[[10, 80], [110, 80]])
    c = dict(id='C', points=[[10, 80], [10, 160]], role='direction_only')
    angles = [dict(type='angle', line_a='B', line_b='C', deg=90., dir_a=1, dir_b=1)]
    lines, measured = prepare_ruler_evidence([one, b, c], angles)
    assert [line['id'] for line in measured] == ['A']
    candidate, mode = fit_directional_scale(lines, measured, angles, pixel_corners=ROI)
    assert mode == 'uniform' and candidate['constraints'] == angles
    pixel, support = registered_annotation_rows(ROWS, dict(META, scale_calibration=dict(
        type='scale_evidence', geometry_engine_version='scale-evidence-v2', lines=[b, c], constraints=angles)))
    assert support['coordinate_dimension'] == 'pixel'
    assert not np.isfinite(pixel['registered_x_cm']).any()


def test_readers_require_the_revision_result_to_be_explicitly_saved(tmp_path):
    from core.annotation_store import ResultStore
    from core.geometry_revision import inspect_revision
    from examples.analysis_example.utils.readers import read_csv, read_sqlite
    meta = dict(META, scale_calibration=dict(type='projective_1d', lines=[LINE], mean=7.))
    sqlite = tmp_path / 'source.sqlite'
    with ResultStore(sqlite) as store:
        store.save(ROWS, metadata_values=meta)
    before = sqlite.read_bytes()
    csv = sqlite.with_suffix('.csv')
    ROWS.to_csv(csv, index=False)
    csv.with_suffix('.metadata.json').write_text(json.dumps(meta), encoding='utf-8')
    a, b = read_sqlite(sqlite), read_csv(csv)
    for out in (a,b):
        assert out.attrs['metadata']['metric_coordinate_contract']['scale_status'] == 'needs_scale_upgrade'
        assert out.analysis_admission.eq('excluded_needs_scale_upgrade').all()
    assert sqlite.read_bytes() == before
    report = inspect_revision(meta)
    assert report['status'] == 'review'
    assert report['previous']['scale_calibration'] == meta['scale_calibration']
    assert report['candidate']['scale_calibration']['geometry_engine_version'] == 'restricted-ruler-v2'
    committed = tmp_path / 'committed.sqlite'
    with ResultStore(committed) as store:
        store.save(ROWS, metadata_values=dict(meta, scale_calibration=report['candidate']['scale_calibration']))
    loaded = read_sqlite(committed)
    assert loaded.point_valid.all()
    assert loaded.scale_version.eq('restricted-ruler-v2').all()


def test_gradient_preserves_all_observed_intervals_and_measured_cross_scale():
    from core.scale_calibration import resolve_effective_scale_calibration

    ticks = np.array([0., 8., 15., 26.])
    line = dict(id='L1', points=np.column_stack([20. + (8*ticks)/(1+.01*ticks), np.full(4, 20.)]).tolist(),
                segments_cm=np.diff(ticks).tolist(), reference_frame=1)
    baseline = dict(type='projective_1d', lines=[line], mean=7.)
    default, _ = resolve_effective_scale_calibration(baseline, image_size=(240,180), mode='upgrade_candidate')
    assert default['cross_scale_px_per_cm'] == pytest.approx(8.)
    measured, _ = resolve_effective_scale_calibration(dict(baseline, cross_direction_px=[0,-1],
        cross_scale_px_per_cm=12., cross_scale_reference_px=[20,20]), image_size=(240,180), mode='upgrade_candidate')
    assert measured['cross_scale_source'] == 'measured_cross_axis'
    assert measured['cross_scale_px_per_cm'] == 12.
    points = planar_metric_points(measured, line['points'], [20,20])
    np.testing.assert_allclose(np.diff(points[:,1]), np.diff(ticks))


def test_reader_checks_saved_contract_and_flags_missing_committed_model(tmp_path):
    from core.annotation_geometry import geometry_fingerprint
    from core.scale_calibration import resolve_effective_scale_calibration
    from examples.analysis_example.utils.readers import read_csv
    scale = dict(type='projective_1d', lines=[LINE], mean=7.)
    meta = dict(META, scale_calibration=scale, info_points={})
    candidate, _ = resolve_effective_scale_calibration(scale, image_size=(240,180), mode='upgrade_candidate')
    columns, original = registered_annotation_rows(ROWS, dict(meta, scale_calibration=calibration_to_json_value(candidate)))
    # Reconstruct the former export contract: the numeric rows were saved,
    # while the metadata still contained only the original directional evidence.
    original['scale_evidence_sha256'] = geometry_fingerprint(scale)
    original['scale_resolution'] = dict(status='derived_directional_scale',policy='analysis_compatibility')
    original['id'] = geometry_fingerprint({k:v for k,v in original.items() if k!='id'})
    columns['metric_contract_id'] = original['id']
    path = tmp_path / 'registered.csv'
    ROWS.assign(**columns).to_csv(path,index=False)
    sidecar = path.with_suffix('.metadata.json')
    sidecar.write_text(json.dumps(dict(meta,metric_coordinate_contract=original)),encoding='utf-8')
    replay = read_csv(path,scale_mode='saved')
    checked = read_csv(path)
    assert replay.point_valid.all()
    assert checked.analysis_admission.eq('excluded_needs_scale_upgrade').all()
    np.testing.assert_allclose(checked.registered_x_cm,replay.registered_x_cm)
    changed = dict(meta,scale_calibration=dict(scale,mean=9.),metric_coordinate_contract=original)
    sidecar.write_text(json.dumps(changed),encoding='utf-8')
    with pytest.raises(ValueError,match='evidence has changed'):
        read_csv(path)


def test_compatibility_uses_saved_reference_and_explicit_origin_outside_measurement_area():
    from core.camera_geometry import CAMERA_REVIEW_POLICY, CAMERA_ENGINE_V2

    camera = dict(enabled=True, model='translation', geometry_engine_version=CAMERA_ENGINE_V2, anchor_count=1,
        geometry_reference_frame=3, keyframes={'3': [[20.,20.]], '5': [[24.,20.]]},
        review=dict(policy=CAMERA_REVIEW_POLICY, roi_px=ROI, observation_sigma_px=1., max_disagreement_px=2.,
                    timeline=dict(fps=25)))
    rows = ROWS.assign(frame=[3,4,5], x=[100.,102.,104.])
    meta = dict(META, scale_calibration=dict(type='projective_1d', lines=[dict(LINE, reference_frame=3)]),
                camera_anchor_keyframes=camera, info_points=dict(axis_origin=dict(x=20,y=-20,frame=3)))
    from core.scale_calibration import resolve_effective_scale_calibration
    from core.camera_solution import freeze_camera_solution
    candidate, _ = resolve_effective_scale_calibration(meta['scale_calibration'], image_size=(240,180), camera_active=True, mode='upgrade_candidate')
    meta['scale_calibration'] = calibration_to_json_value(candidate)
    meta['camera_anchor_keyframes'] = freeze_camera_solution(camera, 5)
    coords, contract = registered_annotation_rows(rows, meta)
    assert contract['scale_reference_frame'] == 3
    assert contract['geometry_reference_frame'] == 3
    assert contract['markers']['origin']['position_cm'] == [0.,0.]
    assert contract['markers']['origin']['status'] == 'extrapolated'
    assert coords['metric_status'].tolist() == ['valid'] * 3
    meta['scale_calibration'] = dict(type='projective_1d',lines=[LINE])
    _, issue = resolve_effective_scale_calibration(meta['scale_calibration'], image_size=(240,180), camera_active=True, mode='upgrade_candidate')
    assert issue['status'] == 'missing_source_scale_reference'
    coords, contract = registered_annotation_rows(rows, meta)
    assert contract['scale_status'] == 'needs_scale_upgrade'
    assert np.isnan(coords['registered_y_cm']).all()


def test_qt_scale_commit_and_reopen_distinguish_unmeasured_intervals_from_direction_bars(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QMessageBox
    from core.annotation_store import ResultStore, metadata
    from ui.window import MainWindow

    app = QApplication.instance() or QApplication([])
    ini = tmp_path / 'settings.ini'
    settings = QSettings(str(ini), QSettings.Format.IniFormat)
    settings.setValue('recovery/enabled', '0')
    settings.sync()
    monkeypatch.setattr('ui.window.SETTINGS_INI_PATH', ini)
    monkeypatch.setattr('app.config.SETTINGS_INI_PATH', ini)
    source = tmp_path / 'source.sqlite'
    with ResultStore(source) as store:
        store.save(ROWS.assign(w=3., h=3., detected=True, confidence=90., **{'class': 'bee'}), metadata_values=META)
    errors = []
    monkeypatch.setattr(QMessageBox, 'critical', lambda parent, title, message: errors.append(message))
    monkeypatch.setattr(QMessageBox, 'warning', lambda parent, title, message, *args: errors.append(message))
    initial = source.read_bytes()
    w = MainWindow(raster_only=True)
    try:
        w.resize(1200, 760)
        w.show()
        w.load_annotation(source, metadata_override={}, auto_open_video=False)
        assert not errors, errors
        w.show_frame(1, frame_override=np.zeros((180,240,3), np.uint8))
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.scale_tab_widget)
        w.begin_scale_edit()
        w.scale_pending_bars = [dict(id='A', role='metric_ruler', points=[[20.,20.],[160.,20.]],
                                    reference_frame=1, lengths_cm=[dict(segment=0, cm=20.)])]
        assert w.scale_insert_middle_point(0, 0, (100.,20.), source_point=(100.,20.))
        assert not w.scale_length_map(w.scale_pending_bars[0])
        dialog = w.open_geometry_review('auto')
        assert not dialog.confirm_button.isEnabled()
        assert '1, 2' in dialog.diagnostics.toPlainText()
        dialog.reject()
        w.write_scale_length_map(w.scale_pending_bars[0], {0: 10., 1: 10.})
        w.scale_pending_bars.append(dict(id='B', role='metric_ruler', points=[[30.,50.],[30.,120.]],
                                          reference_frame=1))
        w.open_scale_segment_editor(1, 0, 30., 80.)
        assert not w.scale_segment_length_edit.text()
        QTest.mouseClick(w.scale_segment_direction_only, Qt.MouseButton.LeftButton)
        assert not w.scale_segment_length_edit.isEnabled()
        w.commit_scale_segment_editor()
        assert w.scale_pending_bars[1]['role'] == 'direction_only'
        dialog = w.open_geometry_review('auto')
        assert dialog.solve_mode() == 'restricted'
        assert dialog.cross_axis_assumption.isChecked()
        assert dialog.confirm_button.isEnabled(), dialog.diagnostics.toPlainText()
        history = len(w.session.commands)
        QTest.mouseClick(dialog.confirm_button, Qt.MouseButton.LeftButton)
        assert len(w.session.commands) == history + 1
        assert w._undo_once()
        assert w._redo_once()
        copy = tmp_path / 'committed.sqlite'
        w.session.save_edited_as(copy)
        assert source.read_bytes() == initial
        cal = metadata(copy)['scale_calibration']
        assert cal['cross_scale_source'] == 'user_confirmed_equal_cross_axis'
        assert cal['lines'][1]['role'] == 'direction_only'
        w.load_annotation(copy, metadata_override={}, auto_open_video=False)
        assert not errors, errors
        assert w.current_committed_scale_calibration()['cross_scale_source'] == 'user_confirmed_equal_cross_axis'
    finally:
        w.session.dirty = False
        w.close()
        app.processEvents()
