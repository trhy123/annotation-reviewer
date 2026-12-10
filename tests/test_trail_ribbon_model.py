"""Headless behavioural checks for the continuous trail contract."""
import ast
from pathlib import Path
import unittest
from types import SimpleNamespace

import numpy as np

from rendering.trail_ribbon import (ribbons_from_trails, ribbons_from_shader_batches,
    ribbons_from_packet, transform_ribbons, ribbon_signature, shader_group_key)
from rendering.trail_shader import TrailShaderBatch


def temporal(vertices, mode="before", **kwargs):
    options = dict(simple=False, near_alpha=255., far_alpha=0., near_width=10.,
                   far_width=2., line_style="solid", frame_limit=None, far_at=10.)
    options.update(kwargs)
    spec = SimpleNamespace(**options)
    color = SimpleNamespace(near_rgb=(255, 255, 0), far_rgb=(255, 0, 0))
    return TrailShaderBatch(("geometry", 1), np.asarray(vertices, float), spec, color,
                            0, 100, mode, ("entity", mode))


class RibbonModelTests(unittest.TestCase):
    def test_byte_alpha_zero_and_one_are_not_full_opacity(self):
        for alpha in (0, 1, 2, 255):
            batch, = ribbons_from_trails([dict(track_id=1, points=[(0, 0), (10, 0)],
                                               color=(255, 128, 0), alpha=alpha, thickness=.49)])
            self.assertAlmostEqual(float(batch.rgba0[0, 3]), alpha / 255., places=7)
            self.assertAlmostEqual(float(batch.widths[0, 0]), .49, places=7)
            self.assertEqual(len(batch.segments), 1)  # Transparent geometry still owns its samples.

    def test_width_zero_is_not_a_cosmetic_hairline(self):
        batch, = ribbons_from_trails([dict(points=[(0, 0), (10, 0)], thickness=0)])
        self.assertEqual(len(batch.segments), 0)

    def test_endpoint_styles_meet_and_attributes_are_immutable(self):
        batch = temporal([[0, 0, 10, 0, 0, 5, 0], [10, 0, 20, 0, 5, 10, 10]])
        ribbon, = ribbons_from_shader_batches((batch,), 10)
        np.testing.assert_array_equal(ribbon.rgba1[0], ribbon.rgba0[1])
        self.assertEqual(ribbon.widths[0, 1], ribbon.widths[1, 0])
        self.assertFalse(ribbon.segments.flags.writeable)

    def test_current_and_duration_clip_positions_and_styles(self):
        ribbon, = ribbons_from_shader_batches((temporal([[0, 0, 100, 0, 0, 10, 0]], frame_limit=4),), 7)
        np.testing.assert_allclose(ribbon.segments[0], [30, 0, 70, 0])
        np.testing.assert_allclose(ribbon.ages[0], [4, 0])
        self.assertAlmostEqual(ribbon.offsets[0], 30)
        self.assertAlmostEqual(ribbon.phase_lengths[0], 40)
        self.assertAlmostEqual(ribbon.widths[0, 1], 10)

    def test_after_clips_without_drawing_an_extra_before_segment(self):
        ribbon, = ribbons_from_shader_batches((temporal([[0, 0, 100, 0, 0, 10, 0]], mode="after", frame_limit=4),), 3)
        np.testing.assert_allclose(ribbon.segments[0], [30, 0, 70, 0])
        np.testing.assert_allclose(ribbon.ages[0], [0, 4])

    def test_far_at_kink_is_split_and_does_not_clamp_ownership_age(self):
        ribbon, = ribbons_from_shader_batches((temporal([[0, 0, 100, 0, 0, 100, 0]], far_at=20),), 100)
        self.assertEqual(len(ribbon.segments), 2)
        np.testing.assert_allclose(ribbon.segments[:, [0, 2]], [[0, 80], [80, 100]])
        np.testing.assert_allclose(ribbon.widths, [[2, 2], [2, 10]])
        np.testing.assert_allclose(ribbon.offsets, [0, 80])
        np.testing.assert_allclose(ribbon.phase_lengths, [80, 20])
        self.assertEqual(ribbon.ages[0, 0], 100)

    def test_gaps_and_distinct_entities_are_not_bridged(self):
        trails = [dict(track_id=1, points=[(0, 0), (10, 0)], alpha=100),
                  dict(track_id=1, points=[(100, 0), (110, 0)], alpha=100),
                  dict(track_id=2, points=[(10, 0), (100, 0)], alpha=100)]
        first, second = ribbons_from_trails(trails)
        self.assertEqual(len(first.segments), 2)
        self.assertNotEqual(first.key, second.key)
        np.testing.assert_array_equal(first.segments[:, 0], [0, 100])

    def test_transform_moves_centerline_but_keeps_source_phase_and_cosmetic_width(self):
        ribbon, = ribbons_from_trails([dict(points=[(1, 2), (11, 2)], offset=5, thickness=2.5)])
        mapped, = transform_ribbons((ribbon,), np.diag([2, 2, 1]))
        np.testing.assert_array_equal(mapped.segments, [[2, 4, 22, 4]])
        np.testing.assert_array_equal(mapped.widths, ribbon.widths)
        np.testing.assert_array_equal(mapped.offsets, [5])
        np.testing.assert_array_equal(mapped.phase_lengths, [10])

    def test_nonuniform_transform_keeps_source_arc_phase_continuous(self):
        ribbon, = ribbons_from_trails([dict(points=[(0, 0), (10, 0), (10, 10)],
            offset=5, thickness=2.5, style="dash")])
        mapped, = transform_ribbons((ribbon,), np.diag([2, 1, 1]))
        np.testing.assert_array_equal(mapped.segments, [[0, 0, 20, 0], [20, 0, 20, 10]])
        np.testing.assert_array_equal(mapped.offsets, [5, 15])
        np.testing.assert_array_equal(mapped.phase_lengths, [10, 10])
        self.assertEqual(mapped.offsets[0] + mapped.phase_lengths[0], mapped.offsets[1])

    def test_legacy_camera_mapping_preserves_phase_through_multiple_transforms(self):
        # These NumPy-only helpers are tested from source without importing the
        # module's unrelated optional OpenCV camera-fitting dependency.
        path = Path(__file__).resolve().parents[1] / "core" / "camera_geometry.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        helpers = {"transform_points_homography", "transform_trail_polylines"}
        module = ast.Module(body=[node for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name in helpers], type_ignores=[])
        namespace = {"np": np}
        exec(compile(module, str(path), "exec"), namespace)
        transform_trail_polylines = namespace["transform_trail_polylines"]
        trails = [dict(points=[(0, 0), (10, 0), (10, 10)], offset=5, style="dot")]
        mapped = transform_trail_polylines(trails, np.diag([2, 1, 1]))
        mapped = transform_trail_polylines(mapped, np.diag([1, 3, 1]))
        ribbon, = ribbons_from_trails(mapped)
        np.testing.assert_array_equal(ribbon.segments, [[0, 0, 20, 0], [20, 0, 20, 30]])
        np.testing.assert_array_equal(ribbon.offsets, [5, 15])
        np.testing.assert_array_equal(ribbon.phase_lengths, [10, 10])

    def test_packet_adapter_applies_camera_only_to_temporal_geometry(self):
        old, = ribbons_from_trails([dict(points=[(0, 0), (10, 0)], thickness=2)])
        packet = SimpleNamespace(ribbon_batches=(old,), shader_trails=(temporal([[0, 0, 10, 0, 0, 10, 0]]),),
            frame_id=10, shader_trail_to_source=np.array([[1, 0, 20], [0, 1, 0], [0, 0, 1]]))
        first, second = ribbons_from_packet(packet)
        self.assertEqual(first.segments[0, 0], 0)
        self.assertEqual(second.segments[0, 0], 20)

    def test_cache_signature_changes_with_alpha_and_time(self):
        make = lambda alpha: ribbons_from_trails([dict(points=[(0, 0), (10, 0)], alpha=alpha)])
        self.assertNotEqual(ribbon_signature(make(1)), ribbon_signature(make(2)))
        batch = temporal([[0, 0, 100, 0, 0, 100, 0]])
        self.assertNotEqual(ribbon_signature(ribbons_from_shader_batches((batch,), 20)),
                            ribbon_signature(ribbons_from_shader_batches((batch,), 21)))

    def test_cache_signature_includes_source_phase_lengths(self):
        a = ribbons_from_trails([dict(points=[(0, 0), (10, 0)], phase_lengths=[10])])
        b = ribbons_from_trails([dict(points=[(0, 0), (10, 0)], phase_lengths=[5])])
        self.assertNotEqual(ribbon_signature(a), ribbon_signature(b))

    def test_explicit_group_identity_joins_incremental_blocks(self):
        a = temporal([[0, 0, 10, 0, 255, 256, 0]])
        b = temporal([[10, 0, 20, 0, 256, 257, 10]])
        self.assertEqual(shader_group_key(a), shader_group_key(b))


if __name__ == "__main__":
    unittest.main()
