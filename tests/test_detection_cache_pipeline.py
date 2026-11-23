from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np
import pandas as pd

import detection.detection_engine as engine
from detection.raw_detection_cache import RawCacheWriter, RawCacheReader, read_metadata


class SequenceModel:
    names = {0: "bee", 1: "hornet"}

    def __init__(self, sequence):
        self.sequence = sequence
        self.index = 0

    def track(self, source, **kwargs):
        count = len(source) if isinstance(source, list) else 1
        results = []
        for _ in range(count):
            boxes = self.sequence[self.index]
            self.index += 1
            results.append(engine._ResultProxy({
                "xywh": np.asarray([b[0] for b in boxes], np.float32),
                "id": np.asarray([b[1] for b in boxes], np.int64),
                "cls": np.asarray([b[2] for b in boxes], np.float32),
                "conf": np.asarray([b[3] for b in boxes], np.float32),
            }))
        return results


class CachePipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.video = self.root / "sequence.avi"
        writer = cv2.VideoWriter(str(self.video), cv2.VideoWriter_fourcc(*"MJPG"), 25, (160, 120))
        self.assertTrue(writer.isOpened())
        rng = np.random.default_rng(42)
        image = rng.integers(0, 256, (120, 160, 3), np.uint8)
        for _ in range(12):
            writer.write(image)
        writer.release()
        self.sequence = [[([70 + (f % 2), 65, 12, 16], 10, 0, .9),
                          ([130, 85, 14, 19], 30, 1, .85),
                          ([90, 40, 11, 13], 99, 0, .12)] if f not in (5, 6) else []
                         for f in range(12)]
        self.cache = self.root / "raw.sqlite"

    def analyzer(self, sequence=True):
        config = engine.load_config()
        config['modules']['dual_confidence'] = getattr(self, 'dual_confidence', False)
        analyzer = engine.BeeBehaviorAnalyzer("", {}, load_model=False, postprocess_config=config)
        if sequence:
            analyzer.model = SequenceModel(self.sequence)
        return analyzer

    def run_capture(self, **kwargs):
        writer = RawCacheWriter(self.cache)
        try:
            rows, details, info = self.analyzer().process_video(
                str(self.video), raw_cache_writer=writer, show_progress=False,
                yolo_batch_size=3, **kwargs)
            return rows, details, info
        finally:
            writer.close()

    def test_Default_capture_and_replay_equal_and_cache_contains_filtered_rows(self):
        self.dual_confidence = True
        rows, _, _ = self.run_capture()
        replay, _, _ = self.analyzer(False).process_video(str(self.video), replay_cache=self.cache, show_progress=False)
        pd.testing.assert_frame_equal(pd.DataFrame(rows), pd.DataFrame(replay), check_exact=True)
        self.assertTrue(read_metadata(self.cache)["complete"])
        reader = RawCacheReader(self.cache)
        try:
            frames = list(reader.frames())
            self.assertEqual([f for f, _ in frames], list(range(1, 13)))
            self.assertEqual(len(frames[4][1]["xywh"]), 3)
            self.assertEqual(frames[5][1]["xywh"], [])
        finally:
            reader.close()
        self.assertFalse(any(row["raw_track_id"] == 99 for row in rows))

    def test_pose_uses_checkpoint_labels_during_capture_and_replay(self):
        model = SequenceModel(self.sequence)
        model.task = 'pose'
        model.names = {0: 'person', 1: 'cyclist'}
        with patch.object(engine, 'YOLO', return_value=model):
            analyzer = engine.BeeBehaviorAnalyzer('pose.pt', {}, class_names={0: 'bee', 1: 'hornet'})
        with patch.object(self, 'analyzer', return_value=analyzer):
            rows, _, _ = self.run_capture()
        self.assertEqual({row['class'] for row in rows}, {'person', 'cyclist'})
        self.assertEqual(read_metadata(self.cache)['model_task'], 'pose')
        replay, _, _ = self.analyzer(False).process_video(
            str(self.video), replay_cache=self.cache, show_progress=False)
        pd.testing.assert_frame_equal(pd.DataFrame(rows), pd.DataFrame(replay), check_exact=True)

    def test_low_confidence_chain_capture_equals_replay(self):
        self.dual_confidence = True
        self.sequence = [[([70,65,12,16], 10,0, .15 if 4 <= f < 8 else .9)] for f in range(12)]
        rows, _, _ = self.run_capture()
        replay, _, _ = self.analyzer(False).process_video(str(self.video), replay_cache=self.cache, show_progress=False)
        pd.testing.assert_frame_equal(pd.DataFrame(rows), pd.DataFrame(replay), check_exact=True)
        observed = [row for row in rows if row['detected'] == 1]
        self.assertEqual(len(observed), 12)
        self.assertEqual(len({row['track_id'] for row in observed}), 1)

    def test_raw_only_bypasses_custom_postprocessing(self):
        with patch.object(engine.BeeBehaviorAnalyzer, "custom_nms", side_effect=AssertionError("postprocess called")):
            rows, details, _ = self.run_capture(raw_only=True)
        self.assertEqual(rows, [])
        self.assertEqual(details, {})
        self.assertEqual(read_metadata(self.cache)["frame_count"], 12)

    def test_yolo_inputs_reach_model_and_cache(self):
        captured = []
        original = SequenceModel.track
        def track(model, source, **kwargs):
            captured.append(kwargs)
            return original(model, source, **kwargs)
        with patch.object(SequenceModel, 'track', track):
            self.run_capture(yolo_conf=.23, yolo_iou=.67, yolo_imgsz=960, yolo_max_det=750)
        self.assertTrue(captured)
        for call in captured:
            self.assertEqual([call[k] for k in ('conf', 'iou', 'imgsz', 'max_det')], [.23, .67, 960, 750])
        metadata = read_metadata(self.cache)
        self.assertEqual([metadata['upstream_' + k] for k in ('conf', 'iou', 'imgsz', 'max_det')], [.23, .67, 960, 750])

    def test_stop_flushes_processed_prefix_for_repeated_replay(self):
        def progress(frame, total, rows, camera):
            if frame == 5:
                raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_capture(progress_callback=progress)
        self.assertEqual(read_metadata(self.cache)["last_frame"], 5)
        self.assertEqual(read_metadata(self.cache)["state"], "interrupted")
        for _ in range(2):
            rows, _, info = self.analyzer(False).process_video(str(self.video), replay_cache=self.cache, show_progress=False)
            self.assertEqual(info["total_frames"], 5)
            self.assertLessEqual(max(r["frame"] for r in rows), 5)

    def test_preview_is_prefix_and_changed_source_rejected(self):
        self.run_capture()
        rows, _, info = self.analyzer(False).process_video(str(self.video), replay_cache=self.cache,
                                                        preview_end=4, show_progress=False)
        self.assertEqual(info["total_frames"], 4)
        self.assertEqual(max(r["frame"] for r in rows), 4)
        import os
        stat = self.video.stat()
        os.utime(self.video, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
        with self.assertRaisesRegex(ValueError, "changed since inference"):
            self.analyzer(False).process_video(str(self.video), replay_cache=self.cache, show_progress=False)


if __name__ == "__main__":
    unittest.main()
