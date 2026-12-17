"""Regression of saved/draft provenance and model-choice explanations (no Qt)."""
from unittest.mock import patch
from types import SimpleNamespace
import copy
import numpy as np
from core.scale_calibration import (fit_directional_scale, prepare_ruler_evidence,
    calibration_diagnostics, calibration_to_json_value, normalize_calibration, planar_calibration_matrix)
from ui.scale_fit import ScaleFitInputs, evaluate_scale_draft
from ui.scale_review_state import (scale_point_display, compatible_plane_choices,
    saved_ruler_highlights, scale_rank_progress, saved_scale_click_sigma, scale_click_sigma,
    scale_absolute_available)


def test_legacy_reference_is_not_a_source_observation():
    bar = dict(id='L1', points=[[12., 20.], [20., 30.]], reference_frame=1, placement_frame=3)
    before = copy.deepcopy(bar)
    assert scale_point_display(bar, 1) == ((20., 30., 1), 'reference')
    bar.pop('reference_frame')
    assert scale_point_display(bar, 1) == ((20., 30., None), 'unknown')
    bar = copy.deepcopy(before)
    bar['raw_observations'] = [None, dict(source_px=[21.25, 31.], frame=9)]
    before = copy.deepcopy(bar)
    assert scale_point_display(bar, 1) == ((21.25, 31., 9), 'source')
    assert bar == before


def test_saved_sigma_distinguishes_unrecorded_from_new_default():
    assert saved_scale_click_sigma(23.645) is None
    assert saved_scale_click_sigma({'type':'local_field'}) is None
    assert scale_click_sigma({'type':'local_field'}) == 4.
    assert saved_scale_click_sigma({'fit_tolerances':{'click_sigma_px':1.}}) == 1.


def test_model_choice_prefers_validation_not_minimum_training_residual():
    candidates = {k:dict(rank=n,required_rank=n,rejection_reasons=[],domain_valid=True,
                         validation_status='held_out' if k=='uniform' else 'uncertain_prediction')
                  for k,n in [('uniform',1),('affine',3),('homography',5)]}
    result = dict(status='model_ambiguous', candidates=candidates)
    assert compatible_plane_choices(result) == ['uniform','affine','homography']
    candidates['uniform']['rejection_reasons']=['maximum_length_residual']
    candidates['affine']['domain_valid']=False
    assert compatible_plane_choices(result) == ['homography']
    inp=SimpleNamespace(area=(0,0,100,100),coverage=None,mode='auto')
    with patch('ui.scale_fit.solve_scale_snapshot',return_value=(None,result)):
        outcome=evaluate_scale_draft(inp)
    assert outcome.state=='choice' and outcome.calibration is None


def test_rejected_uniform_trial_uses_its_matrix_without_refitting_the_bars():
    lines = (dict(id='L1', points=[[0, 0], [200, 0]], segments_cm=[10.]),
             dict(id='L2', points=[[0, 0], [0, 200]], segments_cm=[16.]))
    options = dict(direction=0, length_rel_tol=.01, angle_deg_tol=.5, click_sigma_px=1.,
                   model_disagreement_rel=.01, area_policy='canvas')
    result = evaluate_scale_draft(ScaleFitInputs('uniform', options, lines, (), (), 'x', {}, (0, 0, 200, 200)))
    assert result.state == 'conflict' and result.calibration is None
    expected = result.diagnostics['candidates']['uniform']['matrix_px_to_cm']
    np.testing.assert_allclose(result.display_calibration['matrix_px_to_cm'], expected)


def test_missing_rank_and_domain_cannot_bypass_conditional_confirmation():
    inp=SimpleNamespace(area=(0,0,100,100),coverage=None,mode='homography',annotation_points=None)
    cal=dict(type='homography',diagnostics=dict(validation_level='conditional_minimum_constraints'))
    with patch('ui.scale_fit.solve_scale_snapshot',return_value=(cal,dict(status='constraints_compatible'))), \
         patch('ui.scale_fit.calibration_type',return_value='homography'):
        assert evaluate_scale_draft(inp).state=='conditional'


def test_cv_uncertainty_alone_does_not_accuse_bar():
    cal=dict(type='homography',diagnostics=dict(selected_model='homography',candidates={
        'homography':dict(cv_uncertain_rulers=['L1','L2'],length_residuals=[dict(line='L2',severity='warning')])}))
    assert saved_ruler_highlights(cal)=={'L2':'warning'}


def test_rank_progress_distinguishes_evidence_from_a_complete_solution():
    assert scale_rank_progress(23.645,calibration_diagnostics(23.645))==('✓','0','0')
    assert not scale_absolute_available({'type':'scale_evidence'}, {'absolute_scale':True})
    assert scale_rank_progress(23.645,{},pending=True)==('—','—','—')
    result=dict(candidates=dict(affine=dict(rank=3),homography=dict(rank=4)))
    assert scale_rank_progress(None,{},result=result,has_bars=True)==('—','3','4')


def test_directional_worker_supplies_rank_without_changing_metric():
    line=dict(id='L1',points=[[100.,100.],[100.,450.],[100.,700.]],segments_cm=[15.,15.])
    opts=dict(area_policy='manual',click_sigma_px=4.,length_rel_tol=.01,angle_deg_tol=.5,
              model_disagreement_rel=.01,direction=0,cross_axis_equal_first_tick=True)
    inp=ScaleFitInputs('auto',opts,(line,),(),(),'x',{},(0.,0.,800.,800.))
    outcome=evaluate_scale_draft(inp)
    assert outcome.state in ('accepted','conditional')
    assert outcome.calibration['geometry_engine_version']=='restricted-ruler-v2'
    assert 'affine_rank' in outcome.diagnostics and 'homography_rank' in outcome.diagnostics
    normalized,measured=prepare_ruler_evidence([line],[])
    reference,_=fit_directional_scale(normalized,measured,[],pixel_corners=[[0,0],[800,0],[800,800],[0,800]],click_sigma_px=4.)
    np.testing.assert_array_equal(planar_calibration_matrix(outcome.calibration),planar_calibration_matrix(reference))


def test_saved_direction_only_role_not_a_metric_bar():
    from ui.scale_review_state import scale_bar_role
    bar = dict(id='L3', points=[[1.,2.],[2.,3.]])
    c = [dict(line_a='L3',line_b='L4',deg=90.)]
    assert scale_bar_role(bar,c)=='direction_only'
    assert scale_bar_role(dict(bar,lengths_cm=[]),c)=='direction_only'
    assert scale_bar_role(dict(bar,lengths_cm=[None]),c)=='metric_ruler'
    assert scale_bar_role(dict(bar,role='metric_ruler'),c)=='metric_ruler'
    assert 'role' not in bar
