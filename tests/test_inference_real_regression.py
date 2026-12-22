"""Opt-in, bounded real-video Default regression; run with unittest, not pytest.

Set INFERENCE_REAL_REGRESSION=1. All generated artifacts stay in a new directory
under tests/.real-regression; the source video and historical engine are read-only.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VIDEO = ROOT / "tests" / ".real-regression" / "video.mp4"
DEFAULT_MODEL = ROOT / "tests" / ".real-regression" / "model.pt"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def canonical(value):
    """Preserve every output field and row order; normalize NaN/NumPy only."""
    if isinstance(value, dict):
        return {str(k): canonical(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [canonical(v) for v in value]
    if hasattr(value, "tolist"):
        return canonical(value.tolist())
    if isinstance(value, float) and math.isnan(value):
        return "<NaN>"
    return value


class RecordingModel:
    def __init__(self, model, engine):
        self.wrapped, self.engine = model, engine
        self.payloads, self.frame_hashes = [], []

    def __getattr__(self, name):
        # Expose YOLO's real model hierarchy for detection-head inspection.
        return getattr(self.wrapped, name)

    @property
    def predictor(self):
        return self.wrapped.predictor

    @predictor.setter
    def predictor(self, value):
        self.wrapped.predictor = value

    def track(self, source, **kwargs):
        frames = source if isinstance(source, list) else [source]
        results = self.wrapped.track(source, **kwargs)
        if len(results) != len(frames):
            raise AssertionError("YOLO result/frame count mismatch")
        self.frame_hashes.extend(hashlib.sha256(f.tobytes()).hexdigest() for f in frames)
        self.payloads.extend(self.engine._result_to_payload(r) for r in results)
        return results


class KnownSequenceModel:
    """Return actual captured YOLO boxes, checking decoded image content/order."""
    def __init__(self, engine, payloads, frame_hashes):
        self.engine, self.payloads, self.frame_hashes = engine, payloads, frame_hashes
        self.position = 0
        self.predictor = None

    def track(self, source, **kwargs):
        frames = source if isinstance(source, list) else [source]
        results = []
        for frame in frames:
            if self.position >= len(self.payloads):
                raise AssertionError("Engine requested more frames than the known sequence")
            actual = hashlib.sha256(frame.tobytes()).hexdigest()
            if actual != self.frame_hashes[self.position]:
                raise AssertionError(f"Decoded frame/order mismatch at {self.position + 1}")
            results.append(self.engine._ResultProxy(self.payloads[self.position]))
            self.position += 1
        return results


@unittest.skipUnless(os.environ.get("INFERENCE_REAL_REGRESSION", os.environ.get("DETECTION_REAL_REGRESSION")) == "1",
                     "Set INFERENCE_REAL_REGRESSION=1 to run local real-video inference")
class RealDefaultRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import cv2
        import inference.inference_engine as engine
        from inference.raw_inference_cache import RawCacheWriter
        import torch
        import ultralytics

        cls.engine = engine
        cls.video = Path(os.environ.get("INFERENCE_TEST_VIDEO", os.environ.get("DETECTION_TEST_VIDEO", str(DEFAULT_VIDEO))))
        cls.model_path = Path(os.environ.get("INFERENCE_TEST_MODEL", os.environ.get("DETECTION_TEST_MODEL", str(DEFAULT_MODEL))))
        cls.count = int(os.environ.get("INFERENCE_TEST_FRAMES", os.environ.get("DETECTION_TEST_FRAMES", "24")))
        cls.start = int(os.environ.get("INFERENCE_TEST_START", os.environ.get("DETECTION_TEST_START", "100")))
        if not 15 <= cls.count <= 40 or cls.start < 0:
            raise ValueError("Require 15..40 frames and a nonnegative zero-based start")
        for path in (cls.video, cls.model_path):
            if not path.is_file():
                raise FileNotFoundError(path)
        cls.source_stat = cls.video.stat()
        parent = ROOT / "tests" / ".real-regression"
        parent.mkdir(exist_ok=True)
        cls.work = Path(tempfile.mkdtemp(prefix="Default-", dir=parent))
        cls.clip = cls.work / "sample.mp4"
        cls.cache = cls.work / "normal.sqlite"
        cls.source_hashes = {str(p.relative_to(ROOT)): digest(p) for p in (
            ROOT / "inference/inference_engine.py", ROOT / "inference/inference_config.py",
            ROOT / "inference/raw_inference_cache.py", ROOT / "presets_inference/postprocess_schema.json", ROOT / "tests/fixtures/legacy_postprocess.json", *(ROOT / "inference/postprocess").glob("*.py"))}
        historical_source = subprocess.check_output(
            ["git", "show", "50ebf75:detection_engine.py"], cwd=ROOT).decode("utf-8-sig")
        cls.baseline = types.ModuleType("Default_50ebf75")
        cls.baseline.__file__ = str(ROOT / "inference_engine.py")
        exec(compile(historical_source, "50ebf75:detection_engine.py", "exec"), cls.baseline.__dict__)

        cap = cv2.VideoCapture(str(cls.video))
        if not cap.isOpened():
            raise RuntimeError("Cannot open the source video")
        fps = cap.get(cv2.CAP_PROP_FPS)
        width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        source_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        writer = None
        try:
            if not cap.set(cv2.CAP_PROP_POS_FRAMES, cls.start):
                raise RuntimeError("Cannot seek to the requested short sequence")
            if int(cap.get(cv2.CAP_PROP_POS_FRAMES)) != cls.start:
                raise AssertionError("Video seek returned an unexpected frame index")
            writer = cv2.VideoWriter(str(cls.clip), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
            if not writer.isOpened():
                raise RuntimeError("Cannot encode workspace sample with OpenCV mp4v")
            for _ in range(cls.count):
                ok, image = cap.read()
                if not ok:
                    raise AssertionError("Source ended before the requested sample")
                writer.write(image)
        finally:
            cap.release()
            if writer is not None:
                writer.release()

        cls.legacy_config = json.loads((ROOT / 'tests/fixtures/legacy_postprocess.json').read_text(encoding='utf-8'))
        analyzer = engine.BeeBehaviorAnalyzer(str(cls.model_path), {}, load_model=True, postprocess_config=cls.legacy_config)
        recorder = RecordingModel(analyzer.model, engine)
        analyzer.model = recorder
        cache_writer = RawCacheWriter(cls.cache)
        try:
            cls.normal = cls.run_engine(engine, analyzer, batch=1, raw_cache_writer=cache_writer)
        finally:
            cache_writer.close()
            analyzer.close()
        cls.payloads, cls.frame_hashes = recorder.payloads, recorder.frame_hashes
        if len(cls.payloads) != cls.count or not cls.normal[0]:
            raise AssertionError("Real inference must cover the entire sample and produce nonempty output")
        cls.report = {
            "source_video": str(cls.video), "source_total_frames": source_frames,
            "source_start_zero_based": cls.start, "source_end_zero_based_inclusive": cls.start + cls.count - 1,
            "frames": cls.count, "fps": fps, "resolution": [width, height],
            "sample": str(cls.clip), "sample_sha256": digest(cls.clip),
            "model": str(cls.model_path), "model_sha256": digest(cls.model_path),
            "baseline_ref": "50ebf75", "baseline_source_sha256": hashlib.sha256(historical_source.encode()).hexdigest(),
            "current_sources_sha256": cls.source_hashes, "torch": torch.__version__,
            "ultralytics": ultralytics.__version__, "opencv": cv2.__version__,
            "device": "cuda:0" if torch.cuda.is_available() else "cpu",
            "upstream_detections": sum(len(p["conf"]) for p in cls.payloads),
            "raw_classes": sorted({int(c) for p in cls.payloads for c in p["cls"]}),
            "all_data_rows": len(cls.normal[0]), "all_data_fields": sorted(cls.normal[0][0]),
            "all_data_sha256": hashlib.sha256(json.dumps(canonical(cls.normal[0]), sort_keys=True).encode()).hexdigest(),
            "frame_hashes": cls.frame_hashes, "comparisons": {},
        }
        print(f"REAL_REGRESSION_ARTIFACTS={cls.work}", flush=True)

    @classmethod
    def run_engine(cls, module, analyzer, batch, **kwargs):
        import torch
        random.seed(20260925)
        # Disable early batch flushing: the historical reader shares frame_id
        # with the consumer. One whole-sequence batch completes decode first.
        with patch.object(module, "DEBUG_FRAME_START", 1), patch.object(module, "DEBUG_FRAME_END", 0):
            return analyzer.process_video(
                str(cls.clip), scale_value=None, show_progress=False,
                device=0 if torch.cuda.is_available() else "cpu", half=False,
                yolo_batch_size=batch, yolo_batch_wait_s=0, yolo_pipeline="track_batch",
                decode_backend="opencv", **kwargs)

    def known_run(self, module, count=None, **kwargs):
        count = self.count if count is None else count
        options = {'postprocess_config': self.legacy_config} if module is self.engine else {}
        analyzer = module.BeeBehaviorAnalyzer(str(self.model_path), {}, load_model=False, **options)
        model = KnownSequenceModel(module, self.payloads[:count], self.frame_hashes[:count])
        analyzer.model = model
        try:
            output = self.run_engine(module, analyzer, batch=self.count, **kwargs)
            self.assertEqual(model.position, count)
            return output
        finally:
            analyzer.close()

    def replay(self, cache, **kwargs):
        analyzer = self.engine.BeeBehaviorAnalyzer(str(self.model_path), {}, load_model=False, postprocess_config=self.legacy_config)
        try:
            # Fail if replay attempts to load a model; analyzer.model stays None.
            with patch.object(self.engine, "YOLO", side_effect=AssertionError("Replay loaded YOLO")):
                return self.run_engine(self.engine, analyzer, batch=1, replay_cache=cache, **kwargs)
        finally:
            analyzer.close()

    def assert_output_equal(self, left, right, label, count=None):
        import pandas as pd
        count = self.count if count is None else count
        self.assertEqual(sorted(left[1]), list(range(1, count + 1)))
        self.assertEqual(sorted(right[1]), list(range(1, count + 1)))
        pd.testing.assert_frame_equal(pd.DataFrame(left[0]), pd.DataFrame(right[0]), check_exact=True)
        self.assertEqual(canonical(left[1]), canonical(right[1]), "frame_details differ")
        self.report["comparisons"][label] = {"exact": True, "rows": len(left[0]), "frames": count}

    def test_Default_matches_prechange_known_real_sequence(self):
        baseline = self.known_run(self.baseline)
        current = self.known_run(self.engine)
        self.assert_output_equal(baseline, current, "baseline_vs_current_known_sequence")
        self.assert_output_equal(baseline, self.normal, "baseline_vs_normal_real_yolo")

    def test_normal_raw_cache_replay_exactly_matches_normal_Default(self):
        from inference.raw_inference_cache import RawCacheReader
        reader = RawCacheReader(self.cache)
        try:
            entries = list(reader.frames())
            self.assertTrue(reader.metadata["complete"])
            self.assertEqual([f for f, _ in entries], list(range(1, self.count + 1)))
            self.assertEqual(canonical([p for _, p in entries]), canonical(self.payloads))
        finally:
            reader.close()
        self.assert_output_equal(self.normal, self.replay(self.cache), "normal_vs_cache_replay")

    def test_raw_only_known_sequence_cache_replays_to_normal_Default(self):
        from inference.raw_inference_cache import RawCacheWriter
        cache = self.work / "raw-only.sqlite"
        writer = RawCacheWriter(cache)
        try:
            output = self.known_run(self.engine, raw_cache_writer=writer, raw_only=True)
            self.assertEqual(output[0], [])
            self.assertEqual(output[1], {})
            self.assertTrue(writer.metadata["complete"])
        finally:
            writer.close()
        self.assert_output_equal(self.normal, self.replay(cache), "raw_only_replay_vs_normal")

    def test_worker_cli_three_modes_and_final_sqlite_replay(self):
        import pandas as pd
        from inference.raw_inference_cache import read_metadata

        def worker(mode, cache=None):
            command = [sys.executable, str(ROOT / "inference" / "inference_worker.py"), "--mode", mode,
                       "--video", str(self.clip), "--output-dir", str(self.work / "cli"),
                       "--postprocess-config", str(ROOT / "tests/fixtures/legacy_postprocess.json"), "--device", "cuda:0", "--batch-wait", "0"]
            command += ["--raw-cache", str(cache)] if cache else ["--model", str(self.model_path)]
            result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
            self.assertEqual(events[-1]["event"], "done", result.stdout)
            return events[-1]

        normal = worker("raw-postprocess")
        replay = worker("replay", normal["raw_cache"])
        from core.annotation_store import load_annotations
        pd.testing.assert_frame_equal(load_annotations(normal['result'])[0], load_annotations(replay['result'])[0], check_exact=True)
        raw = worker("raw-only")
        self.assertFalse(raw['result'])
        metadata = read_metadata(raw["raw_cache"])
        self.assertTrue(metadata["complete"])
        self.assertEqual(metadata["last_frame"], self.count)
        self.assertTrue(metadata["provenance"]["model"]["sha256"])
        self.report["worker_cli"] = {"all_modes_passed": True, "normal_replay_sqlite_exact": True,
                                    "final_rows": normal["rows"], "raw_detections": raw["rows"]}

    @classmethod
    def tearDownClass(cls):
        current_stat = cls.video.stat()
        cls.report["source_unchanged_size_mtime"] = (
            cls.source_stat.st_size == current_stat.st_size and cls.source_stat.st_mtime_ns == current_stat.st_mtime_ns)
        cls.report["engine_sources_unchanged_during_run"] = all(
            digest(ROOT / name) == sha for name, sha in cls.source_hashes.items())
        (cls.work / "report.json").write_text(json.dumps(cls.report, ensure_ascii=False, indent=2), encoding="utf-8")
        if not cls.report["source_unchanged_size_mtime"]:
            raise AssertionError("Original video size/mtime changed during the test")
        if not cls.report["engine_sources_unchanged_during_run"]:
            raise AssertionError("Engine/config/cache sources changed during the test; rerun on a stable revision")


if __name__ == "__main__":
    unittest.main(verbosity=2)
