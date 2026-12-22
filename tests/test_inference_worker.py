from __future__ import annotations

import argparse
import csv
import pandas as pd
from core.annotation_store import load_annotations, metadata as result_metadata
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import types
import unittest
from unittest.mock import Mock, patch

import inference.inference_worker as worker
from inference.inference_config import load_config
from inference.raw_inference_cache import RawCacheReader, RawCacheWriter, read_metadata


COLUMNS = ["frame", "track_id", "class", "detected", "is_first_frame", "is_last_frame"]
PAYLOAD = {"xywh": [[10, 20, 4, 6], [80, 30, 3, 5]], "cls": [0, 1],
           "conf": [0.9, 0.7], "id": [17, 99]}
EMPTY = {"xywh": [], "cls": [], "conf": [], "id": None}


class InferenceWorkerTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.video = self.root / "source.mp4"
        self.video.write_bytes(b"mock source video")
        self.model = self.root / "model.pt"
        self.model.write_bytes(b"model weights")
        self.args = argparse.Namespace(
            video=self.video, model=self.model, output_dir=self.root / "output",
            mode="raw-postprocess", raw_cache=None, preset="Default", postprocess_config=None,
            preview_end=0, scale=None, device="cpu", half=False, motion_max_dim=480, reid="0",
            control_file="", progress_interval=0, emit_progress_rows=True,
            yolo_batch_size=1, batch_wait=0.35, predict_workers=1, pipeline="track_batch",
            decode_backend="opencv", ffmpeg_path="ffmpeg", ffprobe_path="ffprobe",
            ffmpeg_hwaccel="none", ffmpeg_video_codec="auto", ffmpeg_threads=0,
        )
        self.events = []
        self.event_hook = None
        self.failure = None
        self.empty_final = False
        self.empty_progress = False
        self.process_kwargs = {}
        self.constructor_kwargs = {}
        self.instances = []
        self.final_rows = None
        test = self

        class FakeAnalyzer:
            def __init__(self, **kwargs):
                test.constructor_kwargs = kwargs
                self.closed = False
                test.instances.append(self)

            def process_video(self, video_path, **kwargs):
                test.process_kwargs = kwargs
                test.engine_environment = {
                    name: os.environ.get(name) for name in ("INFERENCE_REID", "INFERENCE_MOTION_MAX_DIM")
                }
                writer = kwargs["raw_cache_writer"]
                if writer is not None:
                    writer.update_metadata({"total_frames": 2, "width": 100, "height": 80,
                                            "bee_class_id": 0, "hornet_class_id": 1})
                    frames = [(1, PAYLOAD), (2, EMPTY)]
                else:
                    reader = RawCacheReader(kwargs["replay_cache"])
                    try:
                        frames = list(reader.frames(kwargs["preview_end"]))
                    finally:
                        reader.close()
                provisional = []
                for frame_id, payload in frames:
                    if kwargs["stop_callback"]():
                        raise KeyboardInterrupt("stop callback")
                    if writer is not None:
                        writer.add_frame(frame_id, payload)
                    rows = ([{"frame": 1, "track_id": 17, "class": "bee", "detected": 1},
                             {"frame": 1, "track_id": 99, "class": "bee", "detected": 1}]
                            if frame_id == 1 else
                            [{"frame": 2, "track_id": 99, "class": "bee", "detected": 0}])
                    if kwargs["raw_only"] or test.empty_progress:
                        rows = []
                    provisional.extend(dict(row) for row in rows)
                    kwargs["progress_callback"](frame_id, 2, rows, {})
                    if test.failure == "inference":
                        raise RuntimeError("inference failed")
                    if test.failure == "interrupt":
                        raise KeyboardInterrupt("interrupted")
                    if kwargs["preview_end"] and frame_id >= kwargs["preview_end"]:
                        break
                if writer is not None:
                    writer.finish("complete")
                if test.failure == "postprocess":
                    raise RuntimeError("postpass failed")
                # A real change in the final pass: remove a ghost and its
                # interpolation, merge IDs, correct the class, and set windows.
                result = []
                if not test.empty_final:
                    for row in provisional:
                        if row["track_id"] != 99:
                            result.append(dict(row, track_id=7, **{"class": "hornet"},
                                               is_first_frame=1, is_last_frame=1))
                test.final_rows = result
                return result, {}, {"width": 100, "height": 80, "total_frames": 2}

            def close(self):
                self.closed = True

        def save_csv(rows, target):
            # Serialize only; tests assert that the worker supplies final-pass
            # rows rather than its previously emitted provisional rows.
            with Path(target).open("w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=COLUMNS)
                writer.writeheader()
                writer.writerows(rows)

        self.save_csv = Mock(side_effect=save_csv)
        module = types.ModuleType("inference.inference_engine")
        module.BeeBehaviorAnalyzer = FakeAnalyzer
        module.CSV_COLUMN_ORDER = COLUMNS
        self.save_csv = Mock(side_effect=lambda rows, include_diagnostics=False: pd.DataFrame(rows, columns=COLUMNS))
        module._csv_dataframe = self.save_csv
        for patcher in (
            patch.dict(sys.modules, {"inference.inference_engine": module, "inference.inference_engine": module}),
            patch.dict(os.environ),
            patch.object(worker, "torch", None),
            patch.object(worker, "collect_provenance", return_value={"code": {"commit": "test-commit"},
                                                                    "model": {"sha256": "test-hash"}}),
            patch.object(worker, "emit", side_effect=self.on_event),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def on_event(self, event, **payload):
        self.events.append(dict(event=event, **payload))
        if self.event_hook is not None:
            self.event_hook(event, payload)

    def run_worker(self):
        return worker.run_once(self.args, "cpu", False)

    def event(self, name):
        return next(event for event in reversed(self.events) if event["event"] == name)

    def csv_rows(self, path):
        data,_ = load_annotations(path)
        return [{col: '' if pd.isna(row[col]) else str(int(row[col])) if col != 'class' else str(row[col])
                 for col in COLUMNS} for row in data.to_dict('records')]

    def metadata(self):
        path = Path(self.event("started")["metadata"])
        return result_metadata(path)

    def test_named_run_artifacts_match_enclosing_directory(self):
        self.args.output_dir = self.root / "source_detections_20260926_160000"
        self.args.run_name = self.args.output_dir.name
        result = self.run_worker()
        self.assertEqual(result, self.args.output_dir / (self.args.run_name + ".sqlite"))
        self.assertEqual(list(self.args.output_dir.glob('*.sqlite')), [result])
        self.assertEqual(Path(self.event('done')['raw_cache']),result)

    def test_final_result_reconciles_postpasses_in_same_database(self):
        original = self.save_csv.side_effect
        def inspect(rows, include_diagnostics=False):
            self.assertEqual(rows, self.final_rows)
            path = self.event('started')['result']
            provisional = self.csv_rows(path)
            self.assertEqual([r['track_id'] for r in provisional], ['17','99','99'])
            self.assertEqual(self.metadata()['state'], 'running')
            return original(rows, include_diagnostics)
        self.save_csv.side_effect = inspect
        result = self.run_worker()
        done = self.event('done')
        self.assertEqual(result, Path(done['result']))
        result_rows = self.csv_rows(result)
        self.assertEqual(len(result_rows), 1)
        self.assertEqual(result_rows[0]['track_id'], '7')
        self.assertEqual(result_rows[0]['class'], 'hornet')
        self.assertEqual(self.metadata()['state'], 'complete')
        self.assertEqual(done['partial_result'], '')
        self.assertEqual(done['raw_state'], 'complete')
        self.assertTrue(self.instances[0].closed)
        self.assertFalse(list(self.args.output_dir.glob('*.csv')))
        self.assertFalse(list(self.args.output_dir.glob('*.metadata.json')))

    def test_throttled_progress_keeps_all_preview_frames_and_reports_rate(self):
        self.args.progress_interval = 1e12
        self.run_worker()
        progress = self.event("progress")
        self.assertEqual([item["frame"] for item in progress["preview_frames"]], [1, 2])
        self.assertEqual([len(item["rows"]) for item in progress["preview_frames"]], [2, 1])
        self.assertGreater(progress["rate"], 0)
        self.assertEqual(progress["rows"], progress["preview_frames"][-1]["rows"])

    def test_stopped_progress_flushes_buffered_preview_frames(self):
        self.args.progress_interval = 1e12
        self.failure = "interrupt"
        self.run_worker()
        self.assertEqual([item["frame"] for item in self.event("stopped")["preview_frames"]], [1])

    def test_empty_final_still_replaces_nonempty_provisional_result(self):
        self.empty_final = True
        result = self.run_worker()
        self.assertEqual(self.csv_rows(result), [])
        self.assertEqual(self.event("done")["partial_result"], '')
        self.assertEqual(self.event("done")["rows"], 0)
        self.save_csv.assert_called_once()

    def test_no_detections_still_publishes_csv_header(self):
        self.empty_progress = True
        result = self.run_worker()
        self.assertEqual(self.csv_rows(result), [])
        self.assertEqual(self.event("done")["partial_result"], "")

    def test_raw_only_has_cache_sidecar_and_stats_but_no_csv(self):
        self.args.mode = "raw-only"
        result = self.run_worker()
        done = self.event("done")
        self.assertEqual(result, Path(done["raw_cache"]))
        self.assertEqual(done["rows"], 2)
        self.assertEqual(done["raw_frames"], 2)
        self.assertTrue(all(event["result"] == "" for event in self.events))
        self.assertEqual(list(self.args.output_dir.glob("*.csv")), [])
        self.save_csv.assert_not_called()
        self.assertEqual(self.metadata()["state"], "complete")
        self.assertEqual(read_metadata(result)["provenance"]["model"]["sha256"], "test-hash")

    def test_pause_commits_before_event_and_resume_marks_running(self):
        control = ["pause"]
        checked = []

        def inspect(event, payload):
            if event in ("paused", "resumed"):
                expected = "paused" if event == "paused" else "running"
                self.assertEqual(read_metadata(payload["raw_cache"])["state"], expected)
                reader = RawCacheReader(payload["raw_cache"])
                try:
                    self.assertEqual(list(reader.frames()), [(1, PAYLOAD)])
                finally:
                    reader.close()
                self.assertEqual(self.metadata()["state"], expected)
                checked.append(event)

        self.event_hook = inspect
        with patch.object(worker, "read_control", side_effect=lambda _: control[0]), \
                patch.object(worker.time, "sleep", side_effect=lambda _: control.__setitem__(0, "run")):
            self.run_worker()
        self.assertEqual(checked, ["paused", "resumed"])
        self.assertEqual(self.event("done")["raw_state"], "complete")

    def test_stop_while_paused_flushes_readable_interrupted_cache(self):
        control = ["pause"]

        def inspect(event, payload):
            if event == "stopped":
                metadata = read_metadata(payload["raw_cache"])
                self.assertEqual(metadata["state"], "interrupted")
                self.assertEqual(metadata["last_frame"], 1)
                reader = RawCacheReader(payload["raw_cache"])
                try:
                    self.assertEqual(list(reader.frames()), [(1, PAYLOAD)])
                finally:
                    reader.close()

        self.event_hook = inspect
        with patch.object(worker, "read_control", side_effect=lambda _: control[0]), \
                patch.object(worker.time, "sleep", side_effect=lambda _: control.__setitem__(0, "stop")):
            result = self.run_worker()
        stopped = self.event("stopped")
        self.assertEqual(stopped["result"], stopped["partial_result"])
        self.assertTrue(stopped["result"].endswith(".sqlite"))
        self.assertEqual(result, Path(stopped["partial_result"]))
        self.assertEqual(self.metadata()["state"], "interrupted")
        self.assertNotIn("done", [item["event"] for item in self.events])
        self.save_csv.assert_not_called()

    def test_keyboard_interrupt_flushes_pending_frame(self):
        self.failure = "interrupt"
        self.run_worker()
        metadata = read_metadata(self.event("stopped")["raw_cache"])
        self.assertEqual(metadata["state"], "interrupted")
        self.assertEqual(metadata["frame_count"], 1)

    def test_inference_failure_marks_raw_and_sidecar_failed(self):
        self.failure = "inference"
        with self.assertRaisesRegex(RuntimeError, "inference failed"):
            self.run_worker()
        metadata = read_metadata(self.event("started")["raw_cache"])
        self.assertEqual(metadata["state"], "failed")
        self.assertEqual(metadata["last_frame"], 1)
        self.assertEqual(self.metadata()["state"], "failed")
        self.assertEqual(self.metadata()["result"], self.metadata()["partial_result"])
        self.assertTrue(self.instances[0].closed)

    def test_postprocess_failure_preserves_complete_raw(self):
        self.failure = "postprocess"
        with self.assertRaisesRegex(RuntimeError, "postpass failed"):
            self.run_worker()
        metadata = self.metadata()
        self.assertEqual(metadata["state"], "failed")
        self.assertEqual(metadata["raw_state"], "complete")
        self.assertTrue(metadata["raw_complete"])
        self.assertEqual(read_metadata(self.args.output_dir / metadata["raw_cache"])["state"], "complete")
        self.assertIn("postpass failed", metadata["error"])
        self.assertTrue(metadata["result"].endswith(".sqlite"))

    def test_csv_failure_has_no_final_file_and_preserves_complete_raw(self):
        self.save_csv.side_effect = OSError("disk full")
        with self.assertRaisesRegex(OSError, "disk full"):
            self.run_worker()
        metadata = self.metadata()
        self.assertEqual(metadata["state"], "failed")
        self.assertEqual(metadata["raw_state"], "complete")
        self.assertTrue(metadata["result"].endswith(".sqlite"))
        self.assertEqual(list(self.args.output_dir.glob("*.final.tmp.csv")), [])

    def test_preview_is_not_advertised_as_complete_raw(self):
        self.args.preview_end = 1
        self.run_worker()
        done = self.event("done")
        self.assertEqual(done["raw_state"], "incomplete")
        self.assertFalse(done["raw_complete"])
        self.assertEqual(self.metadata()["preview_end"], 1)

    def test_repeated_runs_get_distinct_artifacts(self):
        self.run_worker()
        first = dict(self.event("done"))
        before = {key: Path(first[key]).read_bytes() for key in ("result", "raw_cache", "metadata")}
        self.run_worker()
        second = self.event("done")
        for key, contents in before.items():
            self.assertNotEqual(first[key], second[key])
            self.assertEqual(Path(first[key]).read_bytes(), contents)

    def test_result_creation_refuses_existing_database(self):
        self.args.output_dir = self.root / 'fixed_run'
        self.args.run_name = 'fixed_run'
        result = self.run_worker()
        before = result.read_bytes()
        with self.assertRaises(FileExistsError): self.run_worker()
        self.assertEqual(result.read_bytes(), before)

    def test_replay_restores_engine_settings_classes_and_leaves_input_untouched(self):
        cache = self.root / "source.raw.sqlite"
        recorded = {"total_frames": 2, "decode_backend": "ffmpeg", "ffmpeg_path": "recorded-ffmpeg",
                    "ffprobe_path": "recorded-ffprobe", "ffmpeg_hwaccel": "none",
                    "ffmpeg_video_codec": "h264", "ffmpeg_threads": 3, "reid": "1", "motion_max_dim": "720",
                    "bee_class_id": 4, "hornet_class_id": 8, "scale": 12.5, "has_scale": True,
                    "worker_settings": {"decode_backend": "opencv", "scale": 1.0}}
        writer = RawCacheWriter(cache, recorded)
        writer.add_frame(1, PAYLOAD)
        writer.add_frame(2, EMPTY)
        writer.finish()
        writer.close()
        before = read_metadata(cache)
        self.args.mode = "replay"
        self.args.raw_cache = cache
        self.args.model = self.root / "nonexistent.pt"
        self.args.preview_end = 1
        self.run_worker()
        self.assertFalse(self.constructor_kwargs["load_model"])
        self.assertEqual(self.constructor_kwargs["bee_class_id"], 4)
        self.assertEqual(self.constructor_kwargs["hornet_class_id"], 8)
        self.assertEqual(self.constructor_kwargs["model_path"], "")
        for key in ("decode_backend", "ffmpeg_path", "ffprobe_path", "ffmpeg_hwaccel", "ffmpeg_video_codec", "ffmpeg_threads"):
            self.assertEqual(self.process_kwargs[key], recorded[key])
        self.assertEqual(self.engine_environment, {"INFERENCE_REID": "1", "INFERENCE_MOTION_MAX_DIM": "720"})
        self.assertEqual(self.process_kwargs["scale_value"], 12.5)
        self.assertEqual(self.process_kwargs["preview_end"], 1)
        self.assertIsNone(self.process_kwargs["raw_cache_writer"])
        self.assertEqual(read_metadata(cache), before)
        self.assertEqual(self.metadata()["source_metadata"], before)
        self.assertEqual(list(self.args.output_dir.glob("*.raw.sqlite")), [])

    def test_replay_prefers_project_mappings_but_keeps_raw_provenance(self):
        from core.annotation_store import ResultStore
        cache = self.run_worker()
        raw = read_metadata(cache)
        profiles = {'["0","1"]': dict(roles=['head','thorax'], labels=['头','胸'])}
        with ResultStore(cache) as store:
            store.set_metadata(dict(pose_profiles=profiles))
            store.db.commit()
        self.args.mode, self.args.raw_cache = 'replay', cache
        result = self.run_worker()
        self.assertEqual(self.instances[-1].pose_profiles, profiles)
        self.assertEqual(result_metadata(result)['pose_profiles'], profiles)
        self.assertEqual(read_metadata(result), raw)
        self.assertEqual(result_metadata(result)['source_metadata'], raw)

    def test_cli_replay_skips_model_and_device_validation(self):
        cache = self.root / "input.sqlite"
        writer = RawCacheWriter(cache, {"total_frames": 2})
        writer.add_frame(1, PAYLOAD)
        writer.add_frame(2, EMPTY)
        writer.finish()
        writer.close()
        argv = ["inference.inference_worker", "--mode", "replay", "--raw-cache", str(cache),
                "--video", str(self.video), "--output-dir", str(self.args.output_dir),
                "--model", str(self.root / "missing.pt"), "--device", "cuda:999"]
        with patch.object(sys, "argv", argv), \
                patch.object(worker, "resolve_device", side_effect=AssertionError("device validation forbidden")):
            self.assertEqual(worker.main(), 0)
        self.assertEqual(self.event("done")["mode"], "replay")
        self.assertEqual((self.process_kwargs["device"], self.process_kwargs["half"]), ("cpu", False))
        self.assertFalse(self.constructor_kwargs["load_model"])
        self.assertEqual(Path(self.process_kwargs["replay_cache"]).resolve(), Path(self.event('done')['result']).resolve())

    def test_cli_accepts_both_revised_preset_spellings(self):
        for preset in ("bee_hornet_revised", "bee-hornet-revised"):
            with self.subTest(preset=preset):
                argv = ["inference.inference_worker", "--video", str(self.video), "--output-dir", str(self.args.output_dir),
                        "--model", str(self.model), "--device", "cpu", "--preset", preset]
                with patch.object(sys, "argv", argv):
                    self.assertEqual(worker.main(), 0)
                self.assertEqual(self.constructor_kwargs["postprocess_config"], load_config("bee_hornet_revised"))

    def test_cli_rejects_unknown_preset_through_real_config_loader(self):
        argv = ["inference.inference_worker", "--video", str(self.video), "--output-dir", str(self.args.output_dir),
                "--model", str(self.model), "--device", "cpu", "--preset", "not-a-preset"]
        with patch.object(sys, "argv", argv):
            self.assertEqual(worker.main(), 1)
        self.assertIn("Unknown inference preset", self.event("error")["error"])
        self.assertEqual(self.instances, [])

    def test_long_video_stem_is_shortened_for_artifact_names(self):
        self.args.video = self.root / (("long-name-" * 18) + ".mp4")
        self.args.video.write_bytes(b"mock source video")
        self.run_worker()
        for key in ("result", "raw_cache", "metadata"):
            self.assertLess(len(Path(self.event("done")[key]).name), 120)

    def test_cli_defaults_and_config_override(self):
        overrides = {"modules": {next(iter(load_config()["modules"])): False}}
        override_path = self.root / "overrides.json"
        override_path.write_text(json.dumps(overrides), encoding="utf-8-sig")
        argv = ["inference.inference_worker", "--video", str(self.video), "--output-dir", str(self.args.output_dir),
                "--model", str(self.model), "--device", "cpu", "--postprocess-config", str(override_path)]
        with patch.object(sys, "argv", argv):
            self.assertEqual(worker.main(), 0)
        self.assertEqual(self.event("done")["mode"], "raw-postprocess")
        self.assertEqual(self.constructor_kwargs["postprocess_config"], load_config(overrides=overrides))
        self.assertEqual(self.metadata()["postprocess_config"], load_config(overrides=overrides))

    def test_cli_reports_failure_with_complete_raw_and_failed_sidecar(self):
        self.failure = "postprocess"
        argv = ["inference.inference_worker", "--video", str(self.video), "--output-dir", str(self.args.output_dir),
                "--model", str(self.model), "--device", "cpu"]
        with patch.object(sys, "argv", argv):
            self.assertEqual(worker.main(), 1)
        error = self.event("error")
        self.assertTrue(error["result"].endswith(".sqlite"))
        self.assertEqual(error["raw_state"], "complete")
        self.assertTrue(Path(error["metadata"]).is_file())

    def test_started_reports_runtime_source_and_compilation(self):
        self.run_worker()
        runtime = self.event("started")["worker"]
        self.assertEqual(runtime["source"], str(Path(worker.__file__).resolve()))
        self.assertIsInstance(runtime["compiled"], bool)
        self.assertIsInstance(runtime["frozen"], bool)


class ProvenanceTests(unittest.TestCase):
    def test_provenance_hashes_model_and_records_git_and_versions(self):
        with TemporaryDirectory() as directory:
            model = Path(directory) / "weights.pt"
            model.write_bytes(b"weights")
            result = types.SimpleNamespace(returncode=0, stdout="verified-git-value\n")
            with patch.object(worker.subprocess, "run", return_value=result), \
                    patch.object(worker.package_metadata, "version", return_value="1.2.3"):
                provenance = worker.collect_provenance(model)
            self.assertEqual(provenance["model"]["sha256"], hashlib.sha256(b"weights").hexdigest())
            self.assertEqual(provenance["model"]["size_bytes"], 7)
            self.assertEqual(provenance["code"]["commit"], "verified-git-value")
            self.assertEqual(provenance["packages"]["ultralytics"], "1.2.3")
        self.assertIn("inference/inference_worker.py", provenance["code"]["source_sha256"])


if __name__ == "__main__":
    unittest.main()
