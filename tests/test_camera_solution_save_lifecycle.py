"""A committed Camera result is immediately reusable, including sparse saves."""
import json
from contextlib import ExitStack
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from core.annotation_store import load_annotations
from core.camera_solution import analysis_camera_motion
from core.reviewer_core import V5AnnotationSession
from workers.annotation_save import AnnotationSaveWorker


def raw_camera():
    return dict(enabled=True, anchor_count=1, model='translation',
                keyframes={'1': [[20, 30]], '3': [[22, 34]]})


@pytest.fixture
def session(tmp_path):
    source = tmp_path / 'source.csv'
    source.write_text('frame,track_id,class,x,y,w,h,detected,confidence\n'
                      '1,1,bee,25,40,4,4,1,90\n2,1,bee,26,42,4,4,1,90\n3,1,bee,27,44,4,4,1,90\n')
    session = V5AnnotationSession()
    session.load_annotation(source)
    session.total_frames = 3
    session.scale_calibration = 2.
    session.metadata['camera_anchor_keyframes'] = raw_camera()
    return session


def prohibit_fitting():
    from core import scale_calibration as scale
    stack = ExitStack()
    for name in ('fit_planar_calibration', 'fit_directional_scale', 'fit_ruler_line',
                 '_fit_line_run', 'ruler_line_calibration', 'fixed_local_field', 'derive_calibration'):
        if hasattr(scale, name):
            stack.enter_context(patch.object(scale, name, side_effect=AssertionError('unexpected Scale fit')))
    for name in ('core.camera_solution.saved_camera_motion', 'core.camera_geometry.fit_camera_motion'):
        stack.enter_context(patch(name, side_effect=AssertionError('unexpected Camera fit')))
    return stack


def test_direct_save_reuses_result_for_immediate_analysis_and_repeated_save(session, tmp_path):
    output = tmp_path / 'saved.sqlite'
    session.save_edited_as(output)
    _, stored = load_annotations(output)
    solution = stored['camera_anchor_keyframes']['resolved_motion']['id']
    assert analysis_camera_motion(session.metadata['camera_anchor_keyframes']).solution_sha256 == solution
    with prohibit_fitting():
        session.export_legacy_csv(tmp_path / 'registered.csv', registered=True)
        session.save_edited_as(output)
    sidecar = json.loads((tmp_path / 'registered.metadata.json').read_text())
    assert sidecar['metric_coordinate_contract']['camera_solution_sha256'] == solution
    assert sidecar['metric_coordinate_contract']['camera_solution_status'] == 'saved_camera_solution'
    rows = pd.read_csv(tmp_path / 'registered.csv')
    np.testing.assert_allclose(rows[['registered_x_px', 'registered_y_px']], [[25., 40.]] * 3)
    assert load_annotations(output)[1]['camera_anchor_keyframes']['resolved_motion']['id'] == solution


def test_worker_metadata_only_delta_saves_current_camera_over_old_metadata(session, tmp_path):
    output = tmp_path / 'saved.sqlite'
    session.save_edited_as(output)
    old_solution = session.metadata['camera_anchor_keyframes']['resolved_motion']['id']
    changed = raw_camera()
    changed['keyframes']['3'][0][0] = 26
    # The GUI freezes its current Camera independently of the session's old
    # SQLite metadata. No annotation rows changed in this incremental save.
    session.mark_metadata_dirty()
    snapshot, token = session.prepare_save(output)
    assert snapshot.save_mode == 'delta' and snapshot.working_df.empty
    worker = AnnotationSaveWorker(snapshot, output, [], '{}', '[]', '2.0',
        dict(enabled=True, camera_enabled=True, keyframes=changed['keyframes'],
             model='translation', anchor_count=1, keyframes_text=json.dumps(changed)))
    failures = []
    worker.failed.connect(failures.append)
    worker.run()
    assert failures == []
    session.mark_saved(token, snapshot.saved_store_revision, output)
    session.adopt_saved_camera_solution(snapshot, current_camera=changed)
    _, metadata = load_annotations(output)
    camera = metadata['camera_anchor_keyframes']
    assert camera['keyframes'] == changed['keyframes']
    assert camera['resolved_motion']['id'] != old_solution
    with prohibit_fitting():
        motion = analysis_camera_motion(camera)
        np.testing.assert_allclose(motion.matrix(3)[:2, 2], [6., 4.])
        session.export_legacy_csv(tmp_path / 'registered.csv', registered=True)
    assert session.metadata['camera_anchor_keyframes'] == camera
    assert len(load_annotations(output)[0]) == 3


def test_successful_save_does_not_overwrite_newer_camera_edit(session, tmp_path):
    snapshot, _ = session.prepare_save(tmp_path / 'saved.sqlite')
    snapshot.save_edited_as(tmp_path / 'saved.sqlite', copy_working=False)
    changed = raw_camera()
    changed['keyframes']['3'][0][0] = 100
    session.metadata['camera_anchor_keyframes'] = changed
    session.mark_metadata_dirty()
    session.adopt_saved_camera_solution(snapshot)
    assert session.metadata['camera_anchor_keyframes'] == changed
    assert 'resolved_motion' not in changed
    assert session.dirty


def test_solution_adoption_preserves_current_camera_labels(session, tmp_path):
    snapshot, _ = session.prepare_save(tmp_path / 'saved.sqlite')
    snapshot.save_edited_as(tmp_path / 'saved.sqlite', copy_working=False)
    current = dict(raw_camera(), anchor_names=['new visible label'], hud_scale=2.)
    session.adopt_saved_camera_solution(snapshot, current_camera=current)
    adopted = session.metadata['camera_anchor_keyframes']
    assert adopted['anchor_names'] == current['anchor_names']
    assert adopted['hud_scale'] == 2.
    assert analysis_camera_motion(adopted).solution_status == 'saved_camera_solution'


def test_prepared_snapshot_isolated_from_mutable_camera_evidence(session, tmp_path):
    snapshot, _ = session.prepare_save(tmp_path / 'saved.sqlite')
    session.metadata['camera_anchor_keyframes']['keyframes']['3'][0][0] = 100
    snapshot.save_edited_as(tmp_path / 'saved.sqlite', copy_working=False)
    saved = load_annotations(tmp_path / 'saved.sqlite')[1]['camera_anchor_keyframes']
    assert saved['keyframes'] == raw_camera()['keyframes']
    assert session.metadata['camera_anchor_keyframes']['keyframes']['3'][0][0] == 100


def test_precise_pts_domain_overrides_nominal_picture_count(session, tmp_path):
    session.total_frames = 50
    session.metadata['geometry_timeline'] = dict(pts_us=[0, 40000, 120000], fps=25.)
    session.save_edited_as(tmp_path / 'saved.sqlite')
    saved = load_annotations(tmp_path / 'saved.sqlite')[1]['camera_anchor_keyframes']
    assert saved['resolved_motion']['frame_count'] == 3
    assert saved['resolved_motion']['frame_count_source'] == 'pts_count'
    with prohibit_fitting():
        motion = analysis_camera_motion(saved)
        assert np.isnan(motion.matrix(4)).all()
        np.testing.assert_allclose(motion.matrix(3)[:2, 2], [2., 4.])


@pytest.mark.parametrize('use_worker', [False, True])
def test_historical_unwrapped_anchor_map_is_frozen_on_save(session, tmp_path, use_worker):
    historical = raw_camera()['keyframes']
    session.metadata['camera_anchor_keyframes'] = historical
    output = tmp_path / 'legacy.sqlite'
    if use_worker:
        snapshot, _ = session.prepare_save(output)
        worker = AnnotationSaveWorker(snapshot, output, [], '{}', '[]', '2.0',
            dict(enabled=True, keyframes_text=json.dumps(historical)))
        failures = []
        worker.failed.connect(failures.append)
        worker.run()
        assert failures == []
        session.adopt_saved_camera_solution(snapshot)
    else:
        session.save_edited_as(output)
    saved = load_annotations(output)[1]['camera_anchor_keyframes']
    assert saved['keyframes'] == historical
    assert analysis_camera_motion(saved).solution_status == 'saved_camera_solution'
    assert analysis_camera_motion(session.metadata['camera_anchor_keyframes']).solution_sha256 == saved['resolved_motion']['id']


@pytest.mark.parametrize('camera, status', [
    (dict(raw_camera(), enabled=False), 'camera_disabled'),
    (dict(enabled=True, keyframes={}), 'missing_saved_camera_solution'),
])
def test_saving_disabled_or_unfinished_camera_replaces_old_live_solution(session, tmp_path, camera, status):
    output = tmp_path / 'saved.sqlite'
    session.save_edited_as(output)
    snapshot, token = session.prepare_save(output)
    worker = AnnotationSaveWorker(snapshot, output, [], '{}', '[]', '2.0',
        dict(enabled=bool(camera['keyframes']), keyframes_text=json.dumps(camera)))
    failures = []
    worker.failed.connect(failures.append)
    worker.run()
    assert failures == []
    session.adopt_saved_camera_solution(snapshot, current_camera=camera)
    assert session.metadata['camera_anchor_keyframes'] == camera
    assert analysis_camera_motion(session.metadata['camera_anchor_keyframes']).solution_status == status


def test_gui_save_publishes_final_camera_to_current_session(tmp_path, session):
    """Exercise the real queued save-completion callback, without reopening."""
    import time
    from types import SimpleNamespace
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from test_settings_roundtrip import SettingsRoundtripTests

    global _app
    _app = QApplication.instance() or QApplication([])
    output = tmp_path / 'gui.sqlite'
    with SettingsRoundtripTests.window(SimpleNamespace(app=_app), tmp_path / 'settings.ini') as window, \
         patch.object(window, 'schedule_recovery_snapshot'), \
         patch.object(window, 'schedule_overlay_snapshot_rebuild'), \
         patch.object(window, 'prompt_update_boutlist_fields'), \
         patch.object(window, 'prepare_save_raw_source', return_value={}), \
         patch.object(window, 'defer_until_picture_index', return_value=False), \
         patch.object(window, 'show_review_verification_dialog', return_value=True), \
         patch.object(window, 'finish_tracking', return_value=True), \
         patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(output), '')), \
         patch('ui.operations.file.QMessageBox.information'), \
         patch('ui.operations.file.QMessageBox.critical') as failed:
        window.session = session
        window.camera_motion_keyframes = {1: [(20, 30)], 3: [(22, 34)]}
        window.camera_anchor_count = 1
        window.set_widget_value_quietly(window.camera_motion_enable_check, True)
        window.camera_motion_model_combo.blockSignals(True)
        window.camera_motion_model_combo.setCurrentIndex(window.camera_motion_model_combo.findData('translation'))
        window.camera_motion_model_combo.blockSignals(False)
        from media.video_pts_index import VideoPtsIndex
        from ui.time_review import show_time_review
        from PySide6.QtWidgets import QCheckBox, QDialogButtonBox
        from ui.widgets import QComboBox
        from examples.analysis_example.utils.readers import read_sqlite
        session.video_path = tmp_path / 'clock-source.avi'
        session.video_path.write_bytes(b'fixture for source fingerprint')
        session.fps = 25.
        session.working_analysis_start_frame, session.working_analysis_end_frame = 1, 3
        window.video_pts_index = VideoPtsIndex(str(session.video_path), (0., .04, .08), 25., True,
            raw_pts=(1., 1.04, 1.08), stream_clock=dict(time_base='1/25', avg_frame_rate='25/1', duration_ts=3))
        dialog = show_time_review(window)
        assert dialog.isVisible() and not dialog.isModal()
        assert show_time_review(window) is dialog
        assert dialog.findChild(QComboBox).currentData() == 'original'
        def approve():
            mode = dialog.findChild(QComboBox)
            mode.setCurrentIndex(mode.findData('original'))
            for field in dialog.findChildren(QCheckBox):
                field.setChecked(True)
            from PySide6.QtWidgets import QLineEdit
            dialog.findChild(QLineEdit, 'experimentEvidence').setText('verified acquisition log')
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        approve()
        window.save_annotations_as()
        deadline = time.monotonic() + 15
        while window.annotation_save_thread is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        assert window.annotation_save_thread is None
        failed.assert_not_called()
        _, stored = load_annotations(output)
        session.video_path.unlink()
        offline = read_sqlite(output)
        assert offline.attrs['time_verified']
        assert offline.attrs['time_evidence'] == 'verified acquisition log'
        np.testing.assert_allclose(offline.analysis_time_s, [0., .04, .08])
        timeline = stored['geometry_timeline']
        assert timeline['decoded_picture_count'] == 3 and timeline['decoded_fps'] == '25'
        assert timeline['pts_us'] == [] and timeline['first_pts_s'] == 1.
        assert all(stored['geometry_review_states'][k]['reviewed'] for k in ('scale', 'origin', 'camera'))
        assert stored['analysis_end_frame'] == stored['info_points']['analysis_end_frame'] == stored['info_video']['analysis_end_frame'] == 3
        identity = stored['camera_anchor_keyframes']['resolved_motion']['id']
        assert analysis_camera_motion(window.session.metadata['camera_anchor_keyframes']).solution_sha256 == identity
        with prohibit_fitting():
            window.session.export_legacy_csv(tmp_path / 'immediate.csv', registered=True)
        contract = json.loads((tmp_path / 'immediate.metadata.json').read_text())['metric_coordinate_contract']
        assert contract['camera_solution_sha256'] == identity
