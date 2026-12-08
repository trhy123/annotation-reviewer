"""Run from current AR repository: python -m pytest -q PATH/test_0758_remaining_geometry.py
Two regression requirements which fail on the supplied 0.75.8; one aligned control.
No GUI, no private inputs, and no file mutations.
"""
import numpy as np
import pandas as pd
from core.scale_calibration import fit_planar_calibration, RulerObservationError
from core.annotation_geometry import registered_annotation_rows
from core.camera_geometry import CAMERA_ENGINE_V2, CAMERA_REVIEW_POLICY
from core.camera_solution import freeze_camera_solution


def bars(offset):
    return [dict(id='L1', points=[[0, 0], [50, offset], [100, 0]], segments_cm=[5, 5]),
            dict(id='L2', points=[[0, 0], [0, 100]], length_cm=10),
            dict(id='L3', points=[[0, 0], [60, 80]], length_cm=10)]


def test_planar_auto_does_not_hide_raw_off_line_tick():
    try:
        fit = fit_planar_calibration(bars(30), [], pixel_corners=[[0, 0], [120, 0], [120, 120], [0, 120]])
    except RulerObservationError as error:
        assert error.ruler_id == 'L1' and error.point_index == 1
        return
    assert fit['calibration'] is None, 'An off-line tick of 30 px must not be silently accepted as a valid plane'
    # In a returned rejection result, the production test should additionally check
    # the structured ruler/point/actual residual fields used by the review dialog.


def test_planar_auto_accepts_aligned_uniform_control():
    result = fit_planar_calibration(bars(0), [], pixel_corners=[[0, 0], [120, 0], [120, 120], [0, 120]])
    assert result['calibration']['type'] == 'uniform'


def test_default_origin_uses_valid_camera_reference_when_frame_one_is_unregistered():
    camera = dict(enabled=True, geometry_engine_version=CAMERA_ENGINE_V2,
                  anchor_count=1, model='translation', geometry_reference_frame=10,
                  keyframes={'10': [[20, 20]], '12': [[22, 20]]},
                  review=dict(policy=CAMERA_REVIEW_POLICY, roi_px=[[0, 0], [100, 0], [100, 100], [0, 100]],
                              observation_sigma_px=1., max_disagreement_px=2., timeline=dict(fps=25)))
    rows = pd.DataFrame(dict(frame=[10, 11, 12], x=[40, 41, 42], y=[40, 40, 40]))
    # Fitting belongs to the explicit editor/save preparation, not this reader.
    camera = freeze_camera_solution(camera, 12)
    metadata = dict(camera_anchor_keyframes=camera, scale_calibration=10.,
                    info_video=dict(fps=25, width=100, height=100, total_frames=12))
    data, contract = registered_annotation_rows(rows, metadata)
    result = pd.DataFrame(data)
    np.testing.assert_allclose(result['registered_x_px'], 40.)
    assert result['metric_status'].tolist() == ['valid'] * 3
    np.testing.assert_allclose(result['registered_x_cm'], 4.)
    np.testing.assert_allclose(contract['markers']['origin']['position_cm'], [0., 0.])


def test_explicit_origin_observation_on_unregistered_frame_is_not_rebound():
    camera = dict(enabled=True, geometry_engine_version=CAMERA_ENGINE_V2,
                  anchor_count=1, model='translation', geometry_reference_frame=10,
                  keyframes={'10': [[20, 20]], '12': [[22, 20]]},
                  review=dict(policy=CAMERA_REVIEW_POLICY, roi_px=[[0, 0], [100, 0], [100, 100], [0, 100]],
                              observation_sigma_px=1., max_disagreement_px=2., timeline=dict(fps=25)))
    rows = pd.DataFrame(dict(frame=[10, 11, 12], x=[40, 41, 42], y=[40, 40, 40]))
    explicit = dict(x=3., y=4., frame=1)
    # Fitting belongs to the explicit editor/save preparation, not this reader.
    camera = freeze_camera_solution(camera, 12)
    metadata = dict(camera_anchor_keyframes=camera, scale_calibration=10.,
                    info_points=dict(markers={'origin': explicit, 'hive': '${origin}'}))
    values, contract = registered_annotation_rows(rows, metadata)
    assert values['metric_status'].tolist() == ['unregistered_origin'] * 3
    assert contract['markers']['origin']['observation'] == explicit
