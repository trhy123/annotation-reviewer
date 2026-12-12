"""UI policy tests independent of Qt; real widget integration needs native tests."""
import math
import pytest
from core.scale_calibration import normalize_calibration, calibration_diagnostics, ruler_line_calibration, single_ruler_auto_mode
from ui.scale_fit import calculate_coverage
from ui.scale_review_state import (scale_absolute_available, scale_click_sigma,
                                   scale_selection_target, proportional_button_rows)


def test_numeric_uniform_dictionary_has_absolute_scale_even_without_bars():
    cal = normalize_calibration(dict(type='uniform', geometry_engine_version='uniform-v2', mean=23.645, lines=[]))
    assert cal is not None
    assert scale_absolute_available(cal, calibration_diagnostics(cal))
    assert scale_absolute_available(cal, {'absolute_scale': False})
    assert not scale_absolute_available(None, {'absolute_scale': True})
    assert not scale_absolute_available({'type': 'uniform','mean': math.nan}, {})


def test_new_ui_uncertainty_does_not_override_saved_values():
    assert scale_click_sigma(None) == 4.
    assert scale_click_sigma({'click_sigma_px':1.}) == 1.
    assert scale_click_sigma({'fit_tolerances':{'click_sigma_px':2.},'click_sigma_px':1.}) == 2.
    assert scale_click_sigma({'ruler_fit':{'click_sigma_px':.5}}) == .5
    assert scale_click_sigma({'fit_tolerances':{'click_sigma_px':float('nan')}, 'click_sigma_px':2.}) == 2.


def test_delete_dispatch_point_over_bar_and_empty_selection():
    assert scale_selection_target((1,0),[0,1]) == 'point'
    assert scale_selection_target(None,[0,1]) == 'bars'
    assert scale_selection_target(None,[]) is None


def test_common_panel_button_width_multiplier_and_narrow_fallback():
    rows = [[50,100,75],[40,60,70]]
    # Second row constrains the common multiplier; preserve all width ratios.
    assert proportional_button_rows(rows,[450,340]) == [[100,200,150],[80,120,140]]
    assert proportional_button_rows(rows,[675,510]) == [[150,300,225],[120,180,210]]
    assert proportional_button_rows(rows,[225,170]) == rows
    assert proportional_button_rows(rows,[224,170]) is None
    result = proportional_button_rows(rows,[301,239])
    assert all(sum(row)<=budget for row,budget in zip(result,[301,239]))
    assert all(w>=natural for row,base in zip(result,rows) for w,natural in zip(row,base))
    with pytest.raises(ValueError):proportional_button_rows([[0]], [100])


def test_three_point_auto_uniform_or_complete_restricted_not_1d():
    for middle,expected in [(300.,'uniform'),(400.,'restricted')]:
        ruler = ruler_line_calibration(dict(id='L1',points=[[0.,0.],[middle,0.],[600.,0.]], segments_cm=[15.,15.]),positive_direction_px=[1,0],click_sigma_px=4.)
        assert single_ruler_auto_mode(ruler)==expected



def test_video_coverage_uses_imported_camera_matrices_within_the_video():
    motions = {
        1: {'active': False},
        3: {'homography': [[1., 0., 20.], [0., 1., 5.], [0., 0., 1.]]},
        5: {'active': True, 'dx': 100.},
    }
    assert calculate_coverage(None, motions, (100, 80), 1, 4, 'coverage') == (-20., -5., 100., 80.)
    with pytest.raises(ValueError, match='No registered Camera coverage'):
        calculate_coverage(None, motions, (100, 80), 2, 4, 'coverage')
