"""Committed Scale solutions must be evaluated without any downstream fitting."""
import copy
import json
from contextlib import ExitStack
from unittest.mock import patch

import numpy as np
import pytest

from core import scale_calibration as scale


FORBIDDEN = ('fit_planar_calibration', 'fit_directional_scale', 'fit_ruler_line',
             '_fit_line_run', '_lm_fit', 'derive_calibration', 'fixed_local_field')
ROI = [[0., 0.], [240., 0.], [240., 180.], [0., 180.]]
LINE = dict(id='L1', points=[[10., 20.], [110., 20.], [180., 20.]], segments_cm=[10., 10.], reference_frame=1)


def freeze(calibration):
    return json.loads(json.dumps(scale.calibration_to_json_value(calibration), allow_nan=False))


def disable_fitting():
    context = ExitStack()
    for name in FORBIDDEN:
        context.enter_context(patch.object(scale, name, side_effect=AssertionError(f'Forbidden analysis fit: {name}')))
    return context


@pytest.mark.parametrize('kind', ['uniform', 'affine', 'homography', 'restricted', 'ruler_1d', 'local_field'])
def test_final_parameters_roundtrip_without_fit(kind):
    if kind in ('affine', 'homography'):
        matrix = [[.1, .015, -1.], [0., .08, -2.], [0. if kind == 'affine' else .0005, 0., 1.]]
        cal = scale.normalize_calibration(dict(type=kind, matrix_px_to_cm=matrix,
            geometry_engine_version='plane-v2', measurement_roi_px=ROI, lines=[], diagnostics=dict(fit_status='accepted')))
    elif kind == 'uniform':
        cal = scale.normalize_calibration(dict(type='uniform', mean=10., geometry_engine_version='uniform-v2', lines=[]))
    elif kind == 'ruler_1d':
        cal = scale.ruler_line_calibration(LINE, positive_direction_px=[1., 0.])
        cal['dimension_intent'] = '1d_only'
    elif kind == 'restricted':
        lines, measured = scale.prepare_ruler_evidence([LINE], [])
        cal, _ = scale.fit_directional_scale(lines, measured, [], pixel_corners=ROI, requested='restricted')
    else:
        raw = dict(type='local_field', lines=[LINE, dict(id='L2', points=[[20., 10.], [20., 160.]], length_cm=12.)])
        cal = scale.fixed_local_field(raw, anchor_px=[0., 0.], domain_px=[0., 0., 240., 180.])
    stored = freeze(cal)
    points = np.array([[40., 20.], [80., 20.]])
    expected = (scale.ruler_axis_positions(cal, points) if kind == 'ruler_1d'
                else scale.pixels_to_metric(cal, points))
    with disable_fitting():
        loaded, status = scale.resolve_effective_scale_calibration(stored, image_size=(240, 180))
        assert status['status'] == 'saved_model'
        actual = (scale.ruler_axis_positions(loaded, points) if kind == 'ruler_1d'
                  else scale.pixels_to_metric(loaded, points))
        np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)
        assert freeze(loaded) == stored


def test_analysis_refuses_raw_directional_fit_and_upgrade_is_explicit():
    raw = dict(type='projective_1d', lines=[LINE])
    before = copy.deepcopy(raw)
    with disable_fitting():
        loaded, status = scale.resolve_effective_scale_calibration(raw, image_size=(240, 180))
        assert loaded is None
        assert status['status'] == 'needs_scale_upgrade'
    fitted, status = scale.resolve_effective_scale_calibration(raw, image_size=(240, 180), mode='upgrade_candidate')
    assert status['status'] == 'derived_directional_scale'
    stored = freeze(fitted)
    with disable_fitting():
        loaded, status = scale.resolve_effective_scale_calibration(stored, image_size=(240, 180))
        assert status['status'] == 'saved_model'
        assert np.isfinite(scale.pixels_to_metric(loaded, np.array([[50., 25.]]))).all()
    assert raw == before


def test_complete_legacy_field_replays_stored_line_coefficients_without_fit():
    # Deliberately not equal to the endpoint ratio: saved coefficients are authoritative.
    legacy = dict(type='local_field', mean=11., lines=[
        dict(id='A', points=[[0., 0.], [100., 0.]], lengths_cm=[dict(segment=0, cm=10.)],
             fit=dict(type='uniform_1d', scale_px_per_cm=11.)),
        dict(id='B', points=[[0., 0.], [0., 100.]], lengths_cm=[dict(segment=0, cm=10.)],
             fit=dict(type='uniform_1d', scale_px_per_cm=11.))])
    with disable_fitting():
        loaded, status = scale.resolve_effective_scale_calibration(legacy)
        assert status['status'] == 'saved_model'
        mapped = scale.pixels_to_metric(loaded, np.array([[11., 22.]]))
        np.testing.assert_allclose(mapped, [[1., 2.]], atol=1e-12)
        serialized = freeze(loaded)
        assert serialized['fitted_field_runs'][0]['coeff'] == [11., 0., 0.]


def test_missing_final_field_parameters_requires_upgrade_instead_of_fitting():
    legacy = dict(type='local_field', mean=10., lines=[
        dict(id='A', points=[[0., 0.], [100., 0.]], length_cm=10.),
        dict(id='B', points=[[0., 0.], [0., 100.]], length_cm=10.)])
    with disable_fitting():
        cal, report = scale.resolve_effective_scale_calibration(legacy)
        assert cal is None
        assert report['status'] == 'needs_scale_upgrade'


def test_saved_ruler_parameters_are_not_refitted_from_modified_evidence():
    ruler = scale.ruler_line_calibration(LINE, positive_direction_px=[1., 0.])
    ruler['dimension_intent'] = '1d_only'
    stored = freeze(ruler)
    stored['lines'][0]['points'][1][0] += 2.
    with disable_fitting():
        loaded = scale.load_saved_calibration(stored)
        assert loaded['ruler_fit']['coeff'] == stored['ruler_fit']['coeff']
        assert freeze(loaded)['lines'][0]['points'][1][0] == stored['lines'][0]['points'][1][0]


def test_empty_legacy_payload_can_use_explicit_scalar_but_invalid_model_cannot():
    with disable_fitting():
        assert scale.load_saved_calibration({}, 20.) == 20.
        assert scale.load_saved_calibration(None, 20.) == 20.
        assert scale.load_saved_calibration(dict(type='homography', matrix_px_to_cm=[[0.] * 3] * 3), 20.) is None
