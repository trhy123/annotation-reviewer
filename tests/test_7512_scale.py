"""Independent 75.12 click-noise, saved-result and safety boundary regressions."""
import copy
import json
from unittest.mock import patch

import numpy as np
import pytest

from core import scale_calibration as scale

ROI = [[0., 0.], [1920., 0.], [1920., 1080.], [0., 1080.]]
RULER_442 = dict(id='L1', points=[[924.970414,64.733728],[920.433031,392.721684],
    [915.920301,718.927587],[911.715976,1022.840237]], segments_cm=[15.,15.,15.], reference_frame=1)


def noisy_ruler(count, sigma, seed=0):
    s = np.linspace(0., 45., count)
    points = np.column_stack((np.full(count,500.), 100. + 25.*s/(1.+.003*s)))
    points += np.random.default_rng(seed).normal(0.,sigma,points.shape)
    return dict(id='L1',points=points.tolist(),segments_cm=np.diff(s).tolist())


def test_many_valid_noisy_ticks_do_not_multiply_false_rejections():
    accepted = []
    for seed in range(40):
        line = noisy_ruler(40, 4., seed)
        try:
            fit = scale.fit_ruler_line(line,positive_direction_px=[0,1],click_sigma_px=4.)
        except scale.RulerObservationError:
            continue
        real = np.linspace(0.,45.,10)
        probes = np.column_stack((np.full(10,500.),100. + 25.*real/(1.+.003*real)))
        q = (probes-fit['origin_px']) @ fit['unit_px']
        a,b,c = fit['coeff']
        recovered = (q-b)/(a-c*q)
        # Accuracy uses independent true pixel positions, not fitted observations.
        accepted.append(np.max(np.abs(np.diff(recovered)/5.-1.)))
    assert len(accepted) >= 38
    assert np.quantile(accepted,.95) < .025


def test_saved_442_observations_produce_conditional_candidate_without_mutation():
    source = dict(type='projective_1d',lines=[RULER_442],mean=21.)
    original = copy.deepcopy(source)
    candidate, decision = scale.resolve_effective_scale_calibration(source,
        image_size=(1920,1080),mode='upgrade_candidate')
    assert source == original
    assert decision['status'] == 'derived_directional_scale'
    assert candidate['geometry_engine_version'] == 'restricted-ruler-v2'
    assert candidate['diagnostics']['validation_level'] == 'conditional_ruler_observations'
    assert 'shared_ruler_interval_tolerance' in decision['review_reasons']
    review = candidate['diagnostics']['ruler_observation_reviews'][0]
    assert review['max_normalized_error'] < 1.
    assert [row['point_index'] for row in review['points'] if row['severity']=='warning'] == [1,2]
    interval = candidate['diagnostics']['length_residuals'][1]
    assert 15.25 < interval['predicted_cm'] < 15.35
    assert interval['base_limit_cm'] < abs(interval['error_cm']) < interval['limit_cm']
    assert interval['severity'] == 'warning'
    json.dumps(scale.calibration_to_json_value(candidate),allow_nan=False)


def test_new_geometric_ruler_fit_reduces_algebraic_weighting_error():
    s = np.linspace(0.,45.,20)
    rng = np.random.default_rng(18)
    line = dict(id='L1',points=np.column_stack((np.zeros(20),25*s/(1+.02*s)+rng.normal(0,2.,20))).tolist(),
                segments_cm=np.diff(s).tolist())
    normalized = scale.normalize_line(line)
    initial = scale.line_metric_fits(normalized)[0]
    points = np.array(normalized['points'])
    q = (points-points[0]) @ initial['unit_px']
    old = np.array(initial['coeff']); new = np.array(scale.fit_ruler_line(line,
        positive_direction_px=[0,1],click_sigma_px=2.)['coeff'])
    old_error = np.sum((q-(old[0]*s+old[1])/(1+old[2]*s))**2)
    new_error = np.sum((q-(new[0]*s+new[1])/(1+new[2]*s))**2)
    assert new_error < old_error-.001


@pytest.mark.parametrize('offset,passes',[(3.,True),(15.,False)])
def test_directional_angle_review_propagates_short_bar_click_error(offset,passes):
    bars = [dict(id='metric',points=[[100,100],[1100,100]],length_cm=50.),
            dict(id='vertical',points=[[100,100],[100+offset,300]],role='direction_only')]
    angles=[dict(type='angle',line_a='metric',line_b='vertical',deg=90.,dir_a=1,dir_b=1)]
    lines, measured = scale.prepare_ruler_evidence(bars,angles)
    if not passes:
        with pytest.raises(scale.RulerAngleConflict,match='recorded angle') as hit:
            scale.fit_directional_scale(lines,measured,angles,pixel_corners=ROI)
        assert (hit.value.line_a,hit.value.line_b)==('metric','vertical')
        assert abs(hit.value.predicted_deg-hit.value.expected_deg)>hit.value.limit_deg
        return
    candidate,mode=scale.fit_directional_scale(lines,measured,angles,pixel_corners=ROI)
    assert mode == 'uniform'
    row=candidate['diagnostics']['angle_residuals'][0]
    assert .5 < abs(row['error_deg']) < row['limit_deg']
    assert row['severity']=='warning'


@pytest.mark.parametrize('kind',['large_tick','wrong_length','reversed','missing_length','missing_tick'])
def test_real_defects_are_not_rescued_by_the_noise_policy(kind):
    line=noisy_ruler(8,0.)
    if kind=='large_tick':line['points'][4][0]+=30.
    elif kind=='wrong_length':line['segments_cm'][3]*=1.5
    elif kind=='reversed':line['points'][3],line['points'][4]=line['points'][4],line['points'][3]
    elif kind=='missing_length':line['segments_cm'][3]=None
    else:line['points'][3]=None
    with pytest.raises(ValueError):
        scale.fit_ruler_line(line,positive_direction_px=[0,1],click_sigma_px=1.)


def test_fitted_main_ruler_budget_cannot_hide_an_inconsistent_other_ruler():
    rulers=[dict(id='main',points=[[100,100],[100,600],[100,1100]],segments_cm=[25.,25.]),
            dict(id='contradiction',points=[[300,100],[300,1100]],length_cm=65.)]
    lines,measured=scale.prepare_ruler_evidence(rulers,[])
    with pytest.raises(scale.RulerLengthConflict) as error:
        scale.fit_directional_scale(lines,measured,[],pixel_corners=ROI)
    assert error.value.ruler_id=='contradiction'


def test_saved_conditional_fit_loads_and_transforms_when_all_fitters_are_disabled():
    candidate,_=scale.resolve_effective_scale_calibration(dict(type='projective_1d',lines=[RULER_442]),
        image_size=(1920,1080),mode='upgrade_candidate')
    stored=scale.calibration_to_json_value(candidate)
    probes=np.array([[700.,300.],[1100.,700.],[1400.,950.]])
    expected=scale.pixels_to_metric(candidate,probes)
    fitters=['_fit_line_run','_refine_ruler_coefficients','fit_ruler_line','fit_directional_scale',
             'fit_planar_calibration','derive_calibration','_lm_fit','line_metric_fits']
    from contextlib import ExitStack
    with ExitStack() as stack:
        for name in fitters:
            stack.enter_context(patch.object(scale,name,side_effect=AssertionError('analysis must not fit')))
        loaded,report=scale.resolve_effective_scale_calibration(json.loads(json.dumps(stored)),mode='saved')
        assert report['status']=='saved_model'
        np.testing.assert_array_equal(scale.pixels_to_metric(loaded,probes),expected)
        assert loaded['diagnostics']['validation_level']=='conditional_ruler_observations'


def test_historical_complete_ruler_coefficients_are_not_rejudged_by_current_noise_gate():
    # An intentionally poor old observation may be reviewed for a new fit, but its
    # complete stored result still replays exactly in explicit historical mode.
    line=copy.deepcopy(RULER_442)
    line['fit']=dict(type='projective_1d',coeff=[22.571910207285,-1.031170887673,.001283836731])
    line['points'][1][0]+=12.
    legacy=dict(type='projective_1d',mean=21.338772694856,range=[20.17479429022,22.573234062347],lines=[line])
    with patch.object(scale,'_fit_line_run',side_effect=AssertionError('old coefficients must be used')):
        loaded,report=scale.resolve_effective_scale_calibration(legacy,mode='saved')
    assert report['status']=='saved_model'
    assert loaded['fitted_line_runs'][0]['coeff']==line['fit']['coeff']


def test_default_cross_axis_is_isotropic_at_the_clicked_reference_after_noisy_fit():
    calibration,_=scale.resolve_effective_scale_calibration(dict(type='projective_1d',lines=[RULER_442]),
        image_size=(1920,1080),mode='upgrade_candidate')
    ref=np.array(calibration['cross_scale_reference_px'])
    axis=scale.line_direction(calibration['lines'][0])
    perpendicular=np.array([axis[1],-axis[0]])
    jac=scale._matrix_jacobian_px_to_cm(np.array(calibration['matrix_px_to_cm']),*ref)
    assert np.linalg.norm(jac @ axis)==pytest.approx(np.linalg.norm(jac @ perpendicular),rel=1e-12)
    preset=scale.ruler_cross_axis_preset(RULER_442)
    assert preset['scale_px_per_cm']==pytest.approx(calibration['cross_scale_px_per_cm'],rel=1e-12)


def test_new_ruler_support_contains_clicked_endpoints_without_clipping_the_solution():
    line=noisy_ruler(4,1.,seed=0)
    calibration=scale.ruler_line_calibration(line,positive_direction_px=[0,1])
    points=np.array(line['points'])[[0,-1]]
    values=scale.ruler_axis_positions(calibration,points)
    assert np.isfinite(values).all()
    # A least-squares endpoint can be just outside [0,total length]; do not
    # substitute the measured endpoint's label for the fitted result.
    fit=calibration['ruler_fit'];q=(points-fit['origin_px']) @ fit['unit_px']
    a,b,c=fit['coeff'];np.testing.assert_allclose(values,(q-b)/(a-c*q)*fit['axis_sign'])
    assert values[0]<0. and values[-1]>45.
    historical=copy.deepcopy(calibration)
    historical['ruler_fit'].pop('observation_review')
    assert np.isnan(scale.ruler_axis_positions(historical,points)[-1])
