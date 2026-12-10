"""Selected-plane sensitivity and persistent ruler appearance, without Qt."""
import copy
import json
import numpy as np
from core import scale_calibration as scale
from ui.scale_review_state import saved_scale_mode, saved_ruler_highlights, ruler_color
from test_scale_click_noise_review import synthetic_plane, ROI


def test_manual_homography_exposes_minimal_constraints_and_comparisons():
    # Independent angle pairs at different positions/directions, with a
    # deliberately minimally determined projective model (not private data).
    truth = np.array([[.05, 0., -50.], [0., .05, -10.], [.00005, -.00002, 1.]])
    inverse = np.linalg.inv(truth)
    specs = [('A', [[0,0],[-30,40]],50.), ('B',[[0,0],[27,36]],45.)]
    angles = []
    for i, (point, angle) in enumerate([([-25,5],0),([25,5],30),([-10,35],-30)]):
        point = np.asarray(point)
        u = np.array([np.cos(np.deg2rad(angle)), np.sin(np.deg2rad(angle))])
        v = np.array([-u[1], u[0]])
        specs.extend([(f'C{i}',[point,point+10*u],None),(f'D{i}',[point,point+10*v],None)])
        angles.append(dict(type='angle',line_a=f'C{i}',line_b=f'D{i}',deg=90.))
    rng = np.random.default_rng(12)
    lines = []
    for identity, points, length in specs:
        px = scale._apply_matrix(inverse,np.asarray(points))
        px += rng.normal(0,1.,px.shape)
        line = dict(id=identity,points=px.tolist())
        line.update(length_cm=length) if length else line.update(role='direction_only')
        lines.append(line)
    before = copy.deepcopy((lines, angles))
    result = scale.fit_planar_calibration(lines, angles, pixel_corners=ROI,
                                          requested='homography')
    assert (lines, angles) == before
    report = result['candidates']['homography']
    assert report['constraint_count'] == 5
    assert report['residual_redundancy'] == 0
    assert report['validation_status'] == 'insufficient_validation'
    # Valid explicit candidate is still allowed; no independent verification is implied.
    assert result['calibration']['type'] == 'homography'
    assert result['validation_level'] == 'conditional_minimum_constraints'
    assert 'roi_model_comparisons' in result
    json.dumps(scale.calibration_to_json_value(result['calibration']), allow_nan=False)


def test_manual_plane_compares_other_compatible_models_without_switching():
    # Simple nearly isotropic fixture: all three models have compatible fits.
    lines, angles, _ = synthetic_plane()
    _, _, truth = synthetic_plane()
    for line in lines:
        # Convert each generated pixel back to metric truth and apply a uniform pixel map.
        real = scale._apply_matrix(truth, np.asarray(line['points']))
        line['points'] = (real * 20 + [1000, 200]).tolist()
    result = scale.fit_planar_calibration(lines, angles, pixel_corners=ROI,
                                          requested='homography')
    assert result['selected_model'] == 'homography'
    pairs = {frozenset([p['first'],p['second']]) for p in result['roi_model_comparisons']}
    assert frozenset(['uniform','homography']) in pairs
    assert all(p['distance_rel'] is not None and p['local_scale_rel'] is not None
               for p in result['roi_model_comparisons'])


def test_model_mapping_preserves_explicit_model_and_restricted_engine():
    assert saved_scale_mode(None) == 'auto'
    assert saved_scale_mode(20.) == 'uniform'
    assert saved_scale_mode(dict(type='homography', geometry_engine_version='restricted-ruler-v2')) == 'restricted'
    for key in ('uniform', 'ruler_1d', 'affine', 'homography', 'local_field'):
        assert saved_scale_mode(dict(type=key)) == key
    assert saved_scale_mode(dict(type='scale_evidence')) == 'auto'


def test_saved_highlights_ignore_other_model_and_keep_pair_status():
    cal = dict(type='homography',diagnostics=dict(selected_model='homography',candidates={
        'uniform':dict(length_residuals=[dict(line='L1',severity='error')]),
        'homography':dict(angle_residuals=[dict(line_a='L3',line_b='L5',severity='warning')],
                          length_residuals=[dict(line='L3',severity='error')])}))
    assert saved_ruler_highlights(cal)=={'L3':'error','L5':'warning'}
    assert ruler_color('L3','error')=='#ef5350'
    assert ruler_color('L5','warning')=='#facc15'
    assert ruler_color('L3','error',excluded=True)=='#9ca3af'
    assert ruler_color('L3',direction_only=True)=='#c084fc'
    assert len({ruler_color(f'L{i}') for i in range(1,9)}) > 2

def test_review_does_not_report_speed_differences_from_nominal_fps():
    from types import SimpleNamespace

    import pandas as pd
    from ui.geometry_review import GeometryReviewDialog

    session = SimpleNamespace(working_df=pd.DataFrame(dict(frame=[1, 2], track_id=[1, 1],
                              x=[10., 20.], y=[10., 10.])), max_frame=2,
                              metadata={"info_video": {"fps": 50}})
    reviewer = SimpleNamespace(compact_camera_state=lambda: {}, compact_session_metadata=lambda: {},
                               compact_scale_calibration=lambda: 10.)
    review = SimpleNamespace(session=session, reviewer=reviewer, preview={"calibration": 20., "camera": None})
    nominal = GeometryReviewDialog.preview_summary(review, True)
    assert "Position 1.118 cm (2)" in nominal
    assert "speed — cm/s (0)" in nominal
    session.metadata["geometry_timeline"] = {"pts_us": [0, 40000], "end_us": 80000}
    verified = GeometryReviewDialog.preview_summary(review, True)
    assert "speed 12.5 cm/s (1)" in verified
