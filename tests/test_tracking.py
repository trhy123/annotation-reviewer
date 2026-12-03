from dataclasses import replace
from pathlib import Path
import copy
import tempfile
import unittest
from unittest.mock import patch as mocked_patch

import numpy as np
import pandas as pd
from core.annotation_store import load_annotations, metadata as project_metadata, read_history

from core.reviewer_core import V5AnnotationSession, EditCommand
from tracking.tracking_models import TrackingBuffer, TrackingSettings, centered_box
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_matcher import Match, match_template
from tracking.tracking_predictor import KalmanPredictor
from tracking.local_refine import EdgeAssist


def scene(x=60, y=50, duplicate=False):
    image = np.full((140, 180, 3), 35, np.uint8)
    patch = np.random.default_rng(18).integers(0, 255, (15, 15, 3), dtype=np.uint8)
    image[y:y + 15, x:x + 15] = patch
    if duplicate:
        image[y:y + 15, x + 35:x + 50] = patch
    return image, patch


class TrackingDataTests(unittest.TestCase):
    def session(self, populated=False):
        session = V5AnnotationSession()
        session.set_video_info("test.avi", fps=25, total_frames=600, width=180, height=140)
        if populated:
            session.base_df = pd.DataFrame([dict(frame=100, track_id=7, **{"class": "bee"},
                detected=1, confidence=.9, x=40, y=40, w=11, h=13,
                _review_uid="original", _bind_derived=True, _bind_transaction_id="preserved")])
            session.rebuild()
        return session

    def test_401_clicks_are_one_command_and_replay_on_empty_base(self):
        session = self.session()
        buffer = TrackingBuffer(session, 8, "custom wasp", "Manual")
        for frame in range(100, 501):
            buffer.put(frame, dict(x=60, y=60, w=9, h=9), "manual_point")
        self.assertTrue(session.working_df.empty)
        self.assertFalse(session.commands)
        command = buffer.command()
        session.add_command(command)
        self.assertEqual(len(session.commands), 1)
        self.assertEqual(len(session.working_df), 401)
        self.assertEqual(session.max_numeric_track_id, 8)
        session.undo()
        self.assertTrue(session.working_df.empty)
        session.redo()
        self.assertEqual(len(session.frame_rows(250)), 1)
        self.assertEqual(session.working_df["class"].unique().tolist(), ["custom wasp"])
        self.assertLess(len(command.describe()), 150)

    def test_replace_preserves_uid_binding_and_undo_restores_exact_position(self):
        session = self.session(True)
        buffer = TrackingBuffer(session, 7, "bee", "Auto")
        buffer.put(100, dict(x=80, y=80, w=9, h=9), "template_track", best_score=.95, second_score=.2, margin=.75)
        buffer.put(101, dict(x=81, y=80, w=9, h=9), "template_track")
        command = buffer.command()
        self.assertEqual(len(command.params["modified_rows"]), 1)
        session.add_command(command)
        row = session.row_by_uid("original")
        self.assertEqual(row["_bind_transaction_id"], "preserved")
        self.assertTrue(row["_bind_modified"])
        self.assertEqual(row["x"], 80)
        self.assertTrue(pd.isna(session.frame_rows(101).iloc[0].get("_bind_transaction_id")))
        session.undo()
        self.assertEqual(session.row_by_uid("original")["x"], 40)
        self.assertEqual(len(session.working_df), 1)
        session.redo()
        self.assertEqual(len(session.working_df), 2)

    def test_repeated_frame_overwrites_pending_without_duplicates(self):
        session = self.session()
        buffer = TrackingBuffer(session, 1, "bee", "Manual")
        for x in (20, 30, 40):
            buffer.put(5, dict(x=x, y=50, w=9, h=9), "manual_point")
        session.add_command(buffer.command())
        self.assertEqual(len(session.working_df), 1)
        self.assertEqual(session.frame_rows(5).iloc[0]["x"], 40)

    def test_export_reload_retains_custom_class_scores_and_source(self):
        session = self.session()
        buffer = TrackingBuffer(session, 25, "dragonfly", "Auto")
        buffer.put(3, dict(x=60, y=50, w=15, h=15), "guided_track", best_score=.91, second_score=.2, margin=.71)
        session.add_command(buffer.command())
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "track.sqlite"
            session.save_edited_as(path)
            loaded = V5AnnotationSession()
            loaded.load_annotation(path)
            row = loaded.frame_rows(3).iloc[0]
            self.assertEqual(row["class"], "dragonfly")
            self.assertEqual(row["position_source"], "guided_track")
            self.assertAlmostEqual(row["margin"], .71)

    def test_tracking_then_normal_edit_replays(self):
        session = self.session()
        buffer = TrackingBuffer(session, 1, "bee", "Manual")
        buffer.put(1, dict(x=30, y=30, w=9, h=9), "manual_point")
        session.add_command(buffer.command())
        session.add_command(EditCommand("class", {"track_id": 1, "ranges": [(1, 1)], "class": "moth"}))
        session.undo()
        self.assertEqual(session.frame_rows(1).iloc[0]["class"], "bee")
        session.redo()
        self.assertEqual(session.frame_rows(1).iloc[0]["class"], "moth")

    def test_centered_box_clips_at_image_edges(self):
        box = centered_box(0, 200, 19, 300, 180, 140)
        self.assertEqual(box, dict(x=9.5, y=70, w=19., h=140.))


class TrackingAlgorithmTests(unittest.TestCase):
    def test_multifeature_match_localizes_translation(self):
        image, patch = scene(70, 55)
        result = match_template(image, patch, (65, 55), TrackingSettings())
        self.assertAlmostEqual(result.x, 77.5)
        self.assertAlmostEqual(result.y, 62.5)
        self.assertGreater(result.best_score, .8)
        self.assertGreater(result.margin, .06)

    def test_automatic_tracking_retains_the_full_rectangle_at_video_boundary(self):
        patch = np.random.default_rng(10).integers(0, 255, (20, 24, 3), dtype=np.uint8)
        original = np.zeros((80, 100, 3), dtype=np.uint8)
        original[25:45, 3:27] = patch
        crossed = np.zeros_like(original)
        crossed[25:45, :17] = patch[:, 7:]
        settings = TrackingSettings(search_mode='Follow', weight_mode='Fixed', evolution=1, tether=0)
        engine = TrackingEngine(original, 1, dict(x=15, y=35, w=24, h=20), settings)
        box, _, stop = engine.step(crossed, 2)
        self.assertFalse(stop)
        self.assertEqual(box, dict(x=5, y=35, w=24, h=20))
        np.testing.assert_array_equal(engine.template, patch)
        mostly_outside = np.zeros_like(original)
        mostly_outside[25:45, :11] = patch[:, 13:]
        outside, _, stop = engine.step(mostly_outside, 3)
        self.assertFalse(stop)
        self.assertEqual(outside, dict(x=-1, y=35, w=24, h=20))

        cropped_key = TrackingEngine(crossed, 2, box, settings)
        recovered, _, stop = cropped_key.step(original, 3)
        self.assertFalse(stop)
        self.assertEqual(recovered, dict(x=15, y=35, w=24, h=20))
        # A full-window candidate can clear the score while failing the margin.
        engine = TrackingEngine(original, 1, dict(x=15, y=35, w=24, h=20), replace(settings, threshold=.7))
        ambiguous = Match(35., 35., .7, .69, .01)
        with mocked_patch('tracking.tracking_engine.match_templates', return_value=[ambiguous]):
            clipped, match, stop = engine.step(crossed, 2)
        self.assertFalse(stop)
        self.assertEqual(clipped, box)
        self.assertGreaterEqual(match.second_score, ambiguous.best_score)

    def test_ambiguous_identical_targets_fail_margin(self):
        image, patch = scene(40, 50, duplicate=True)
        result = match_template(image, patch, (65, 57.5), TrackingSettings(search_width=120))
        self.assertLess(result.margin, .06)
        self.assertGreater(result.second_score, .8)

    def test_flat_template_and_small_roi_are_no_match(self):
        image, patch = scene()
        self.assertIsNone(match_template(image, np.zeros_like(patch), (60, 50), TrackingSettings()))
        self.assertIsNone(match_template(image[:5, :5], patch, (1, 1), TrackingSettings()))

    def test_predictor_learns_velocity_and_handles_frame_delta(self):
        predictor = KalmanPredictor(10, 20, 1)
        for frame in range(2, 15):
            predictor.update(10 + 3 * (frame - 1), 20 + 2 * (frame - 1), frame)
        predicted = predictor.predict(17)[0]
        np.testing.assert_allclose(predicted[:2], [58, 52], atol=1)

    def test_follow_predict_fixed_and_cursor_find_target(self):
        original, _ = scene()
        moved, _ = scene(65, 52)
        for mode in ("Follow", "Predict", "Fixed", "Cursor"):
            with self.subTest(mode=mode):
                engine = TrackingEngine(original, 1, dict(x=67.5, y=57.5, w=15, h=15), TrackingSettings(search_mode=mode))
                box, result, stop = engine.step(moved, 2, cursor=(73, 60) if mode == "Cursor" else None)
                self.assertIsNotNone(box)
                self.assertFalse(stop)
                self.assertAlmostEqual(box["x"], 72.5)

    def test_rejected_match_does_not_evolve_template_or_position(self):
        original, _ = scene()
        engine = TrackingEngine(original, 1, dict(x=67.5, y=57.5, w=15, h=15), TrackingSettings())
        before = engine.template.copy()
        box, _, stop = engine.step(np.full_like(original, 35), 2)
        self.assertIsNone(box)
        self.assertTrue(stop)
        np.testing.assert_array_equal(before, engine.template)
        self.assertEqual(engine.predictor.frame, 1)

    def test_never_keeps_advancing_without_inventing_rows(self):
        original, _ = scene()
        engine = TrackingEngine(original, 1, dict(x=67.5, y=57.5, w=15, h=15), TrackingSettings(stop="Never"))
        box, _, stop = engine.step(np.full_like(original, 35), 2)
        self.assertIsNone(box)
        self.assertFalse(stop)

    def test_evolution_and_tether_extremes(self):
        original, _ = scene()
        altered = np.clip(original.astype(float) * .9 + 10, 0, 255).astype(np.uint8)
        engine = TrackingEngine(original, 1, dict(x=67.5, y=57.5, w=15, h=15), TrackingSettings(evolution=1, tether=1))
        engine.step(altered, 2)
        np.testing.assert_array_equal(engine.template, engine.original)
        engine.settings = replace(engine.settings, tether=0)
        box, _, _ = engine.step(altered, 3)
        self.assertIsNotNone(box)
        self.assertFalse(np.array_equal(engine.template, engine.original))

    def test_edge_refine_preserves_seed_component_and_rejects_blank(self):
        image = np.zeros((70, 70, 3), np.uint8)
        image[28:42, 28:42] = 230
        box = dict(x=35, y=35, w=9, h=9)
        refined = EdgeAssist().refine(image, box)
        self.assertIsNotNone(refined)
        self.assertLess(abs(refined["x"] - 35), 2)
        self.assertIsNone(EdgeAssist().refine(np.zeros_like(image), box))


if __name__ == "__main__":
    unittest.main()
