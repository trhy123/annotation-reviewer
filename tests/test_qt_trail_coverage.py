"""Image-array regression tests: no GUI/OpenGL context or OpenCV required."""
from __future__ import annotations

import ast
import math
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from rendering.trail_ribbon import make_ribbon, ribbons_from_trails
import rendering.qt_trail_raster as raster


def batch(points, *, width=4., alpha=.5, color=(1., 0., 0.), key=('one', 'before'), ages=None, style=0):
    points = np.asarray(points, dtype=float)
    n = len(points) - 1
    widths = np.broadcast_to(np.asarray(width, dtype=float), (n + 1,)).copy()
    alphas = np.broadcast_to(np.asarray(alpha, dtype=float), (n + 1,)).copy()
    colors = np.broadcast_to(np.asarray(color, dtype=float), (n + 1, 3)).copy()
    rgba = np.column_stack((colors, alphas))
    times = np.arange(n, -1, -1, dtype=float) if ages is None else np.asarray(ages, dtype=float)
    lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
    return make_ribbon(key, np.column_stack((points[:-1], points[1:])), rgba[:-1], rgba[1:],
        np.column_stack((widths[:-1], widths[1:])), np.column_stack((times[:-1], times[1:])),
        np.r_[0., np.cumsum(lengths)[:-1]], np.full(n, style))


def legacy_functions(*names):
    """Exercise the real compatibility functions without importing GUI modules."""
    root = Path(__file__).resolve().parents[1]
    render = ast.parse((root / 'rendering/reviewer_render.py').read_text(encoding='utf-8'))
    core = ast.parse((root / 'core/reviewer_core.py').read_text(encoding='utf-8'))
    safe = next(node for node in core.body if isinstance(node, ast.FunctionDef) and node.name == 'safe_float')
    functions = [node for node in render.body if isinstance(node, ast.FunctionDef) and node.name in names]
    if len(functions) != len(names):
        raise AssertionError('Compatibility function name changed; update this source extraction.')
    tree = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0),
                           safe, *functions], type_ignores=[])
    namespace = dict(np=np, math=math, ribbons_from_trails=ribbons_from_trails,
        rasterize_ribbons_roi=raster.rasterize_ribbons_roi,
        composite_bgr_inplace=raster.composite_bgr_inplace,
        TRAIL_ALPHA_BUCKET_STEP=16)
    exec(compile(ast.fix_missing_locations(tree), '<compatibility-source>', 'exec'), namespace)
    return namespace


class TrailCoverageImages(unittest.TestCase):
    def test_wave_caps_connect_at_an_acute_turn_without_stacking_alpha(self):
        trail = batch([(16, 48), (38, 48), (49, 67.05256)], width=1.5, style=4)
        image = raster.rasterize_ribbons([trail], (96, 88))
        covered = set(map(tuple, np.argwhere(image[..., 3] > 0)))
        remaining = covered.copy()
        frontier = [remaining.pop()]
        while frontier:
            y, x = frontier.pop()
            for yy in range(y-1, y+2):
                for xx in range(x-1, x+2):
                    if (yy, xx) in remaining:
                        remaining.remove((yy, xx))
                        frontier.append((yy, xx))
        self.assertFalse(remaining)
        self.assertLessEqual(float(image[..., 3].max()), .5)

    def test_straight_line_subdivision_does_not_make_beads_or_holes(self):
        expected = raster.rasterize_ribbons([batch([(8, 16), (120, 16)], width=6)], (128, 32))
        for count in (2, 20, 200):
            points = np.column_stack((np.linspace(8, 120, count + 1), np.full(count + 1, 16.)))
            actual = raster.rasterize_ribbons([batch(points, width=6)], (128, 32))
            np.testing.assert_allclose(actual, expected, atol=1e-7)
            np.testing.assert_allclose(actual[16, 10:118, 3], .5)

    def test_pattern_phase_survives_collinear_subdivision(self):
        for style in (1, 2, 3):
            expected = raster.rasterize_ribbons([batch([(8, 16), (120, 16)], width=6, style=style)], (128, 32))
            for count in (2, 20, 200):
                points = np.column_stack((np.linspace(8, 120, count + 1), np.full(count + 1, 16.)))
                actual = raster.rasterize_ribbons([batch(points, width=6, style=style)], (128, 32))
                np.testing.assert_allclose(actual, expected, atol=1e-7)

    def test_same_entity_coverage_never_stacks_alpha_at_a_join(self):
        trail = batch([(8, 8), (24, 8), (24, 24), (8, 24), (8, 8)], width=7)
        image = raster.rasterize_ribbons([trail], (32, 32))
        self.assertLessEqual(float(image[..., 3].max()), .5)
        self.assertAlmostEqual(float(image[8, 24, 3]), .5)

    def test_blocks_of_one_entity_share_coverage_ownership(self):
        a = batch([(4, 16), (28, 16)], ages=[10, 8], color=(1, 0, 0), width=8)
        b = batch([(16, 4), (16, 28)], ages=[2, 0], color=(0, 0, 1), width=8)
        image = raster.rasterize_ribbons([a, b], (32, 32))
        np.testing.assert_allclose(image[16, 16], [0, 0, .5, .5])

    def test_distinct_entities_composite_source_over(self):
        a = batch([(4, 16), (28, 16)], color=(1, 0, 0), width=8)
        b = batch([(16, 4), (16, 28)], key=('two', 'before'), color=(0, 0, 1), width=8)
        image = raster.rasterize_ribbons([a, b], (32, 32))
        np.testing.assert_allclose(image[16, 16], [.25, 0, .5, .75])

    def test_zero_and_one_byte_alpha_remain_zero_and_one_byte(self):
        for value in (0, 1, 2, 255):
            ribbons = ribbons_from_trails([{'track_id': 1, 'points': [(2, 8), (18, 8)],
                'thickness': 4, 'alpha': value, 'color': (255, 0, 0)}])
            image = raster.rasterize_ribbons(ribbons, (24, 16))
            self.assertAlmostEqual(float(image[8, 8, 3]), value / 255., places=7)
            self.assertLessEqual(float(image[..., 3].max()), value / 255. + 1e-7)

    def test_fractional_widths_have_coverage_and_zero_width_has_none(self):
        previous = 0.
        for width in (0., .25, .49, .5, .75, 1., 1.5):
            image = raster.rasterize_ribbons([batch([(2, 8), (22, 8)], width=width, alpha=1.)], (24, 16))
            integrated = float(image[:, 12, 3].sum())
            self.assertGreaterEqual(integrated, previous)
            if width:
                self.assertGreater(integrated, 0.)
                self.assertAlmostEqual(integrated, width, delta=.13)
            else:
                self.assertEqual(integrated, 0.)
            previous = integrated

    def test_rgb_and_alpha_interpolate_before_premultiplication(self):
        trail = batch([(2, 8), (18, 8)], width=4, alpha=[0., 1.],
                      color=[[1., 0., 0.], [0., 0., 1.]])
        image = raster.rasterize_ribbons([trail], (24, 16))
        t = np.array([(10.25 - 2) / 16, (10.75 - 2) / 16])
        expected = [np.mean(t * (1 - t)), 0., np.mean(t * t), np.mean(t)]
        np.testing.assert_allclose(image[8, 10], expected, atol=1e-7)

    def test_stationary_taper_preserves_older_wider_annulus(self):
        trail = batch([(16, 16), (16, 16)], width=[12, 4], ages=[10, 0],
                      color=[[1., 0., 0.], [0., 0., 1.]])
        image = raster.rasterize_ribbons([trail], (32, 32))
        np.testing.assert_allclose(image[16, 16], [0, 0, .5, .5])
        self.assertAlmostEqual(float(image[16, 20, 3]), .5)
        self.assertGreater(float(image[16, 20, 0]), float(image[16, 20, 2]))
        self.assertEqual(float(image[16, 24, 3]), 0.)

    def test_repeated_stationary_points_exercise_batched_ownership(self):
        parts = [batch([(16, 16), (16, 16)], width=12 - index, ages=[10 - index, 9 - index],
                       color=(index / 8, 0, 1 - index / 8)) for index in range(9)]
        image = raster.rasterize_ribbons(parts, (32, 32))
        np.testing.assert_allclose(image[16, 16], [.5, 0, 0, .5])
        self.assertGreater(float(image[16, 20, 3]), 0.)

    def test_real_gap_is_not_bridged(self):
        a = batch([(4, 16), (18, 16)])
        b = batch([(42, 16), (58, 16)])
        image = raster.rasterize_ribbons([a, b], (64, 32))
        self.assertFalse(np.any(image[:, 24:36]))

    def test_tile_boundaries_do_not_change_pixels(self):
        u = np.linspace(0., 1., 180)
        points = np.column_stack((5 + 118 * u, 32 + 20 * np.sin(u * 6)))
        trail = batch(points, width=5, alpha=.3)
        expected = raster.rasterize_ribbons([trail], (128, 64))
        with patch.object(raster, 'TILE_SIZE', 19):
            actual = raster.rasterize_ribbons([trail], (128, 64))
        np.testing.assert_allclose(actual, expected, atol=1e-7)

    def test_transform_and_dpr_scale_width_exactly_once(self):
        trail = batch([(8, 16), (56, 16)], width=3)
        base = raster.rasterize_ribbons([trail], (64, 32))
        large = raster.rasterize_ribbons([trail], (128, 64),
            transform=np.diag([2., 2., 1.]), width_scale=2.)
        self.assertAlmostEqual(float(large[:, 64, 3].sum()), 2 * float(base[:, 32, 3].sum()))

    def test_clipped_roi_and_nonfinite_inputs(self):
        invalid = batch([(math.nan, 2), (4, 2)])
        outside = batch([(-100000, -100000), (-99999, -99999)])
        self.assertTrue(raster.rasterize_ribbons_roi([invalid, outside], (32, 32)).empty)
        trail = batch([(-10, 16), (10, 16)], width=4)
        layer = raster.rasterize_ribbons_roi([trail], (32, 32))
        self.assertEqual(layer.bounds[0], 0)
        self.assertLess(layer.rgba.shape[1], 32)

    def test_homography_horizon_does_not_create_a_bridge(self):
        trail = batch([(-2, 8), (2, 8)], width=4)
        # w=x: both endpoints project to finite screen coordinates but the
        # path between them crosses infinity and cannot be drawn as a chord.
        horizon = np.array([[1., 0., 0.], [0., 1., 0.], [1., 0., 0.]])
        layer = raster.rasterize_ribbons_roi([trail], (32, 32), transform=horizon)
        self.assertTrue(layer.empty)

    def test_premultiplied_bgr_composition_applies_alpha_once(self):
        trail = batch([(2, 8), (18, 8)], width=4)
        layer = raster.rasterize_ribbons_roi([trail], (24, 16))
        frame = np.full((16, 24, 3), [64, 128, 192], dtype=np.uint8)
        raster.composite_bgr_inplace(frame, layer)
        np.testing.assert_array_equal(frame[8, 8], [32, 64, 224])

    def test_legacy_layers_are_single_and_do_not_reinflate_low_alpha(self):
        api = legacy_functions('rasterize_vector_trails_to_layers')
        trails = [{'track_id': 1, 'points': [(2, 8), (18, 8)],
                   'thickness': .5, 'alpha': 128, 'color': (255, 0, 0)}]
        layers = api['rasterize_vector_trails_to_layers']((16, 24, 3), trails, workers=8, use_gpu_raster=True)
        self.assertEqual(len(layers), 1)
        self.assertEqual(layers[0][2], 1.)
        self.assertLessEqual(int(layers[0][1].max()), 64)
        # A thick one-byte stroke must survive final uint8 quantization.
        trails[0]['thickness'] = 4
        trails[0]['alpha'] = 1
        layers = api['rasterize_vector_trails_to_layers']((16, 24, 3), trails)
        self.assertEqual(int(layers[0][1][8, 8]), 1)

    def test_legacy_configured_groups_keep_zero_alpha_and_endpoint_widths(self):
        api = legacy_functions('_append_legacy_trail_group')
        trails = []
        api['_append_legacy_trail_group'](trails, [(0, 2, 8), (1, 18, 8)],
            track_key=1, frame_id=1, mode='before',
            mode_options=dict(gradient_colors=True, start_alpha=0, end_alpha=2,
                              start_width=.25, end_width=.75),
            fade_distance=1, span_start=0, span_den=1, color_fn=lambda t: (255, 0, 0))
        self.assertEqual(trails[0]['alpha'], 2.)
        self.assertEqual(trails[0]['alpha_end'], 0.)
        self.assertEqual(trails[0]['thickness'], .75)
        self.assertEqual(trails[0]['thickness_end'], .25)


if __name__ == '__main__':
    unittest.main()
