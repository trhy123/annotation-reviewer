from dataclasses import replace
import json
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from core.annotation_geometry import registered_export_coordinates
from core.camera_geometry import CAMERA_ENGINE_V2, transform_points_homography
from core.camera_solution import freeze_camera_solution
from core.scale_calibration import (calibration_to_json_value, planar_calibration_matrix,
                                    planar_metric_points, ruler_axis_positions)
from ui.scale_fit import ScaleFitInputs, evaluate_scale_draft, orient_restricted_plane, rebase_scale_axes


def scale_inputs(angle, *, opposite=False, reverse=False):
    radians = np.deg2rad(angle)
    endpoints = np.array([300., 300.]) + np.outer([0., 90., 165.], [np.cos(radians), np.sin(radians)])
    points = endpoints[::-1] if opposite else endpoints
    line = dict(id='L1', points=points.tolist(), segments_cm=[5., 5.], reference_frame=1)
    options = dict(area_policy='manual', click_sigma_px=4., length_rel_tol=.01,
                   angle_deg_tol=.5, model_disagreement_rel=.01, direction=int(reverse))
    return ScaleFitInputs('restricted', options, (line,), (), (), '', {}, (0., 0., 600., 600.))


def reference(point=(300., 300.)):
    return dict(policy='reference_x', source='image_center', reference_frame=1,
                reference_px=point, positive_x_px=(1., 0.))


def candidate(inputs):
    outcome = evaluate_scale_draft(inputs)
    assert outcome.state in ('accepted', 'conditional'), outcome
    return outcome.calibration


@pytest.mark.parametrize('angle', (25., 115., 205., 295.))
@pytest.mark.parametrize('opposite', (False, True))
def test_reference_axes_use_proper_rotation_for_every_bar_direction(angle, opposite):
    inputs = scale_inputs(angle, opposite=opposite, reverse=opposite)
    old = candidate(inputs)
    new = candidate(replace(inputs, axis_reference=reference()))
    m = planar_calibration_matrix(old)
    h = planar_calibration_matrix(new)
    rotation = h @ np.linalg.inv(m)
    np.testing.assert_allclose(rotation[:2, :2].T @ rotation[:2, :2], np.eye(2), atol=1e-12)
    np.testing.assert_allclose(np.linalg.det(rotation), 1., atol=1e-12)
    p = np.array([[300., 300.], [300.01, 300.], [330., 390.], [420., 260.], [0., 600.]])
    xy = planar_metric_points(new, p, p[0])
    assert xy[1, 0] > 0 and abs(xy[1, 1]) < 1e-12
    for origin in (p[0], p[3]):
        delta = planar_metric_points(old, p, origin)
        mapped = planar_metric_points(new, p, origin)
        np.testing.assert_allclose(mapped, delta @ rotation[:2, :2].T, atol=1e-11)
        np.testing.assert_allclose(np.linalg.norm(np.diff(mapped, axis=0), axis=1),
                                   np.linalg.norm(np.diff(delta, axis=0), axis=1), atol=1e-11)
        np.testing.assert_allclose(np.linalg.det(mapped[2:4] - mapped[1]),
                                   np.linalg.det(delta[2:4] - delta[1]), atol=1e-9)
    assert old['lines'] == new['lines']
    assert old['diagnostics'] == new['diagnostics']


def test_reference_axes_check_projection_and_rebase_the_reference_tangent():
    old = candidate(scale_inputs(34.))
    matrix = planar_calibration_matrix(old)
    horizon_x = -(matrix[2, 1] * 300. + matrix[2, 2]) / matrix[2, 0]
    with pytest.raises(ValueError, match='valid projection branch'):
        orient_restricted_plane(old, reference((horizon_x, 300.)))
    pose = np.array([[.98, -.2, 17.], [.2, .98, -5.], [.0001, -.0002, 1.]])
    axes = rebase_scale_axes(reference(), pose, 2)
    nearest = transform_points_homography([[300., 300.], [300.001, 300.]], pose)
    displacement = nearest[1] - nearest[0]
    np.testing.assert_allclose(axes['reference_px'], nearest[0])
    np.testing.assert_allclose(axes['positive_x_px'], displacement / np.linalg.norm(displacement), atol=1e-9)
    assert axes['reference_frame'] == 2


def test_explicit_along_bar_one_dimensional_sign_is_unchanged():
    inputs = replace(scale_inputs(37.), mode='ruler_1d')
    old = candidate(inputs)
    new = candidate(replace(inputs, axis_reference=reference()))
    assert calibration_to_json_value(old) == calibration_to_json_value(new)
    assert ruler_axis_positions(new, new['lines'][0]['points'])[-1] > 0


def test_final_axes_survive_no_fit_reads_with_motion_and_two_markers():
    inputs = scale_inputs(38.)
    old = candidate(inputs)
    new = candidate(replace(inputs, axis_reference=reference()))
    saved = json.loads(json.dumps(calibration_to_json_value(new)))
    assert saved['plane_axes']['reference_frame'] == 1
    assert saved['plane_axes']['reference_px'] == [300., 300.]
    camera = freeze_camera_solution(
        dict(enabled=True, model='translation', anchor_count=1, geometry_engine_version=CAMERA_ENGINE_V2,
             geometry_reference_frame=1, keyframes={'1': [[90., 100.]], '2': [[118., 87.]]}), 2)
    points = np.array([[300., 300.], [348., 369.]])
    rows = pd.DataFrame(dict(frame=[1, 2], x=[300., 376.], y=[300., 356.]))
    metadata = dict(scale_calibration=saved, camera_anchor_keyframes=camera,
                    info_video=dict(width=600, height=600, total_frames=2, fps=25),
                    info_points=dict(markers=dict(origin=dict(x=300., y=300., frame=1),
                                                 beacon=dict(x=328., y=287., frame=2))))
    with patch('core.scale_calibration.fit_ruler_line', side_effect=AssertionError('refitted saved Scale')):
        actual, contract = registered_export_coordinates(rows, metadata)
        before, _ = registered_export_coordinates(rows, dict(metadata, scale_calibration=calibration_to_json_value(old)))
    np.testing.assert_allclose(actual, planar_metric_points(new, points, points[0]), atol=1e-11)
    np.testing.assert_allclose(np.linalg.norm(actual[1]), np.linalg.norm(before[1]), atol=1e-11)
    assert not np.allclose(actual[1], before[1])
    np.testing.assert_allclose(contract['markers']['beacon']['position_cm'], [0., 0.], atol=1e-11)
