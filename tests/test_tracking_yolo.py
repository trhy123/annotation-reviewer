import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import io
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from PySide6.QtCore import QProcess
from PySide6.QtWidgets import QApplication

from tracking.yolo_roi import refine_roi, serve_roi
from tracking.yolo_client import YoloROIClient
from tracking.tracking_worker import TrackingWorker
from tracking.tracking_models import TrackingBuffer
from ui.window import MainWindow


def tensor(data):
    return SimpleNamespace(cpu=lambda: SimpleNamespace(numpy=lambda: np.asarray(data)))


def fake_model(bounds=(), labels=(), scores=()):
    boxes = SimpleNamespace(xyxy=tensor(bounds), cls=tensor(labels), conf=tensor(scores))
    return SimpleNamespace(names={0: "bee", 1: "hornet"}, predict=Mock(return_value=[SimpleNamespace(boxes=boxes)]))


class RoiInferenceTests(unittest.TestCase):
    def setUp(self):
        self.image = np.zeros((100, 120, 3), np.uint8)
        self.box = dict(x=50, y=50, w=10, h=10)  # crop starts at (20, 20)

    def test_selects_near_same_class_and_restores_source_coordinates(self):
        model = fake_model([[27, 26, 37, 34], [26, 26, 34, 34], [1, 1, 5, 5]], [0, 1, 0], [.7, .99, .95])
        result = refine_roi(model, self.image, self.box, "Bee", device="cpu")
        self.assertEqual(result, dict(x=52., y=50., w=10., h=8., assist_confidence=.7))
        self.assertEqual(model.predict.call_args.kwargs["classes"], [0])
        self.assertEqual(model.predict.call_args.args[0].shape, (61, 61, 3))

    def test_assist_uses_mapped_crop_point_before_ranking_and_masks_pixels(self):
        from core.inference_roi import Region
        from core.pose import encode, make_pose
        cfg = dict(schema='annotation-reviewer.roi', version=1, video=dict(width=120,height=100),
                   shapes=[dict(type='circle',op='include',center=[57,50],radius=2)],
                   apply=dict(input='mask',filter='keypoint',keypoint='antenna/L'))
        region = Region(cfg,120,100,{'["0","1"]':dict(roles=['antenna/L','head'], labels=['L','H'])})
        model = fake_model([[25,25,35,35],[28,25,38,35]], [0,0], [.99,.75])
        model.task, model.kpt_names = 'pose', {0:['0','1']}
        item = model.predict.return_value[0]
        pts = [[[32,30,1],[29,31,1]], [[37,30,1],[32,30,1]]]
        self.image.fill(255)
        item.keypoints = SimpleNamespace(data=tensor(pts))
        result = refine_roi(model,self.image,self.box,'bee',device='cpu',region=region)
        self.assertEqual((result['x'],result['y'],result['roi_point']),(53,50,[57.,50.]))
        cropped = model.predict.call_args.args[0]
        self.assertTrue(cropped[30,37].all())
        self.assertFalse(cropped[30,30].any())
        self.assertTrue(self.image.all())
        item.keypoints = None
        item.pose_json = [encode(make_pose(p)) for p in pts]
        self.assertEqual(refine_roi(model,self.image,self.box,'bee',device='cpu',region=region), result)
        item.pose_json = None
        self.assertIsNone(refine_roi(model,self.image,self.box,'bee',device='cpu',region=region))

    def test_unknown_class_and_no_detection_preserve_original(self):
        model = fake_model()
        self.assertIsNone(refine_roi(model, self.image, self.box, "custom insect", device="cpu"))
        model.predict.assert_not_called()
        self.assertIsNone(refine_roi(model, self.image, self.box, "bee", device="cpu"))

    def test_far_same_class_does_not_snap_to_another_insect(self):
        self.assertIsNone(refine_roi(fake_model([[0, 0, 4, 4]], [0], [.99]), self.image, self.box, "bee", device="cpu"))

    def test_edge_crop_and_detected_box_are_clipped(self):
        result = refine_roi(fake_model([[-4, -3, 8, 7]], [0], [.9]), self.image,
                            dict(x=2, y=3, w=9, h=9), "bee", device="cpu")
        self.assertEqual((result["x"], result["y"], result["w"], result["h"]), (4, 3.5, 8, 7))

    def test_invalid_seed_rejected(self):
        for value in (-1, float("nan"), 999):
            with self.assertRaises(ValueError):
                refine_roi(fake_model(), self.image, dict(self.box, x=value), "bee", device="cpu")

    def test_server_reuses_model_and_decoder_and_recovers_from_bad_request(self):
        requests = ["[]\n", "bad json\n"] + [json.dumps(dict(action="refine", request_id=i,
            path="test.avi", frame=i, box=self.box, class_name="bee")) + "\n" for i in (1, 2)]
        requests.append('{"action":"shutdown"}\n')
        capture = Mock()
        capture.read.return_value = True, self.image
        model = fake_model()
        events = []
        with patch("tracking.yolo_roi.cv2.VideoCapture", return_value=capture) as decoder:
            serve_roi(model, requests, lambda event, **data: events.append(dict(event=event, **data)), device="cpu")
        decoder.assert_called_once_with("test.avi")
        self.assertEqual(model.predict.call_count, 2)
        self.assertEqual([event.get("request_id") for event in events[3:]], [1, 2])
        self.assertEqual(events[0]["event"], "roi_ready")
        capture.release.assert_called_once()


FAKE_WORKER = '''import json, os, sys, time
print(json.dumps(dict(event="roi_ready", protocol=1)), flush=True)
count = 0
for line in sys.stdin:
    request = json.loads(line)
    time.sleep(.10)
    count += 1
    print(json.dumps(dict(event="roi_result", request_id=request["request_id"],
        box=dict(x=request["frame"], y=10, w=9, h=9, calls=count, pid=os.getpid()))), flush=True)
'''


class QtWait:
    def pump(self, predicate, timeout=6):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(predicate(), "Qt operation timed out")


class RoiClientTests(QtWait, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.worker = Path(self.temp.name) / "worker.py"
        self.worker.write_text(FAKE_WORKER, encoding="utf-8")
        self.spec = (sys.executable, (str(self.worker),), "0")
        self.client = YoloROIClient()
        self.results, self.messages = [], []
        self.client.completed.connect(self.results.append)
        self.client.status.connect(self.messages.append)

    def tearDown(self):
        self.client.stop_then()
        self.pump(lambda: self.client.process is None)
        self.temp.cleanup()

    def submit(self, frame):
        self.client.submit(dict(action="refine", path="test.avi", frame=frame,
            box=dict(x=10, y=10, w=9, h=9), class_name="bee"))

    def test_latest_only_and_persistent_process(self):
        self.client.configure(self.spec)
        self.pump(lambda: self.client.ready)
        self.submit(1)
        for frame in range(2, 21):
            self.submit(frame)
        self.pump(lambda: len(self.results) == 1)
        self.assertEqual(self.results[0]["frame"], 20)
        self.assertEqual(self.results[0]["box"]["calls"], 2)
        pid = self.results[0]["box"]["pid"]
        self.client.configure(self.spec)
        self.submit(21)
        self.pump(lambda: len(self.results) == 2)
        self.assertEqual(self.results[-1]["box"]["pid"], pid)
        self.assertEqual(self.results[-1]["box"]["calls"], 3)

    def test_cancel_discards_inflight_and_waiting_results(self):
        self.client.configure(self.spec)
        self.pump(lambda: self.client.ready)
        self.submit(1)
        self.submit(2)
        self.client.cancel_pending()
        self.pump(lambda: self.client.inflight is None)
        self.assertEqual(self.results, [])
        self.assertIsNone(self.client.pending)

    def test_stop_callback_runs_after_process_exit(self):
        self.client.configure(self.spec)
        self.pump(lambda: self.client.ready)
        proc = self.client.process
        stopped = []
        self.client.stop_then(lambda: stopped.append(proc.state()))
        self.pump(lambda: bool(stopped))
        self.assertEqual(stopped, [QProcess.ProcessState.NotRunning])

    def test_reconfigure_preserves_latest_request_for_new_worker(self):
        self.client.configure(self.spec)
        self.pump(lambda: self.client.ready)
        self.submit(1)
        self.client.configure((self.spec[0], (*self.spec[1], "new-model"), "0"))
        self.submit(2)
        self.pump(lambda: bool(self.results))
        self.assertEqual([r["frame"] for r in self.results], [2])
        self.assertEqual(self.results[0]["box"]["calls"], 1)

    def test_failed_launch_and_timeout_release_worker(self):
        self.client.configure((str(Path(self.temp.name) / "missing.exe"), (), "0"))
        self.pump(lambda: self.client.process is None)
        self.assertTrue(any("unavailable" in message for message in self.messages))
        self.client.configure(self.spec)
        self.pump(lambda: self.client.ready)
        self.client.timed_out()
        self.pump(lambda: self.client.process is None)
        self.assertTrue(any("timed out" in message for message in self.messages))

    def test_split_utf8_model_class_is_preserved(self):
        data = (json.dumps(dict(event="roi_ready", protocol=1, classes=["蜜蜂"]), ensure_ascii=False) + "\n").encode("utf-8")
        split = data.index("蜜".encode("utf-8")) + 1
        self.worker.write_text(f"import sys,time\ndata={data!r}\nsys.stdout.buffer.write(data[:{split}]);sys.stdout.flush()\ntime.sleep(.05)\nsys.stdout.buffer.write(data[{split}:]);sys.stdout.flush()\nfor line in sys.stdin: pass\n", encoding="utf-8")
        self.client.configure(self.spec)
        self.pump(lambda: self.client.ready)
        self.assertEqual(self.client.classes, {"蜜蜂"})
        self.submit(1)  # test helper requests 'bee', absent from this model
        self.assertIn("not present", self.results[-1]["error"])

    def test_edge_worker_also_drops_superseded_work(self):
        from threading import Event
        started, release = Event(), Event()
        calls = []
        def refine(image, box):
            calls.append(box["x"])
            if box["x"] == 1:
                started.set()
                release.wait(3)
            return box
        capture = Mock()
        capture.read.return_value = True, np.zeros((30, 30, 3), np.uint8)
        worker = TrackingWorker()
        worker.providers["Edge"] = SimpleNamespace(refine=refine)
        results = []
        worker.completed.connect(results.append)
        with patch("tracking.tracking_worker.cv2.VideoCapture", return_value=capture):
            try:
                request = dict(action="refine", path="fake.avi", assist="Edge")
                worker.submit(dict(request, frame=1, box=dict(x=1)))
                self.assertTrue(started.wait(2))
                worker.submit(dict(request, frame=2, box=dict(x=2)))
                worker.submit(dict(request, frame=3, box=dict(x=3)))
                release.set()
                self.pump(lambda: bool(results))
                self.assertEqual(calls, [1, 3])
                self.assertEqual([result["frame"] for result in results], [3])
            finally:
                release.set()
                worker.close()
                worker.thread.join(3)


class RoiGuiTests(QtWait, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MainWindow()
        from tracking_test_support import accept_tracking_setup
        accept_tracking_setup(self)
        self.window._recovery_enabled = False
        self.window.session.set_video_info("test.avi", fps=25, total_frames=30, width=180, height=140)
        self.ctrl = self.window.tracking_controller
        self.panel = self.ctrl.panel
        self.window.command_mode_tabs.setCurrentWidget(self.panel)
        self.panel.auto_next.setChecked(False)
        self.panel.assist.setCurrentText("YOLO")
        self.prepare = patch.object(self.ctrl, "prepare_yolo", return_value=True)
        self.prepare.start()
        self.submit = patch.object(self.ctrl.yolo, "submit")
        self.request = self.submit.start()
        self.ctrl.start_manual()

    def tearDown(self):
        self.submit.stop()
        self.prepare.stop()
        self.window.idle_layer_cache_check.blockSignals(True)
        self.window.idle_layer_cache_check.setChecked(False)
        self.ctrl.cancel()
        self.window.session.dirty = False
        self.window.recovery_timer.stop()
        self.window.recovery_debounce_timer.stop()
        self.window.close()
        self.app.processEvents()

    def click(self):
        self.ctrl.manual_point(40, 50)
        return self.request.call_args.args[0]

    def result(self, request):
        return dict(request, box=dict(x=42., y=51., w=14., h=12., assist_confidence=.85))

    def test_automatic_assist_uses_point_and_rejects_results_from_a_previous_mask(self):
        roi = dict(schema='annotation-reviewer.roi', version=1, enabled=True, video=dict(width=180,height=140),
                   shapes=[dict(type='circle',op='include',center=[48,50],radius=2)],
                   apply=dict(input='mask',filter='keypoint',keypoint='head'))
        self.window.region_panel.commit(roi)
        first = self.click()
        self.assertEqual(first['inference_roi'],roi)
        result = self.result(first)
        result['box']['roi_point'] = [48.,50.]
        self.ctrl.accept_refine(result)
        row = self.ctrl.buffer.rows[1]
        self.assertEqual(row['x'],42)
        self.assertNotIn('roi_point',row)
        self.assertNotIn('pose_json',row)
        second = self.result(self.click())
        second['box']['roi_point'] = [48.,50.]
        self.window.region_panel.commit(dict(roi,enabled=False))
        self.ctrl.accept_refine(second)
        self.assertEqual(self.ctrl.buffer.rows[1]['x'],40)

    def test_immediate_fixed_box_then_async_refine_and_single_undo(self):
        self.panel.auto_next.setChecked(True)
        order = []
        with patch.object(self.ctrl, "request", side_effect=lambda *a, **k: order.append("next")), \
             patch.object(self.ctrl.yolo, "submit", side_effect=lambda r: order.append("refine")), \
             patch.object(self.window.session, "rebuild", side_effect=AssertionError("rebuild per click")):
            self.ctrl.manual_point(40, 50)
        self.assertEqual(order, ["next", "refine"])
        self.panel.auto_next.setChecked(False)
        request = self.click()
        self.assertEqual(self.ctrl.buffer.rows[1]["position_source"], "manual_point")
        self.ctrl.accept_refine(self.result(request))
        self.assertEqual(self.ctrl.buffer.rows[1]["position_source"], "yolo_assist")
        with patch.object(self.window, "after_model_changed"):
            self.ctrl.finish()
        self.assertEqual(len(self.window.session.commands), 1)
        self.assertEqual(self.window.session.frame_rows(1).iloc[0]["assist_confidence"], .85)
        self.window.session.undo()
        self.assertTrue(self.window.session.working_df.empty)
        self.window.session.redo()
        self.assertEqual(self.window.session.frame_rows(1).iloc[0]["w"], self.panel.manual_width.value())

    def test_no_detection_or_error_keeps_fixed_box(self):
        request = self.click()
        self.ctrl.accept_refine(dict(request, box=None))
        self.ctrl.accept_refine(dict(request, box=None, error="decode failed"))
        self.assertEqual(self.ctrl.buffer.rows[1]["x"], 40)
        self.assertEqual(self.ctrl.buffer.rows[1]["position_source"], "manual_point")

    def test_repeated_frame_revision_rejects_older_result(self):
        first = self.click()
        for _ in range(20):
            self.click()
        self.ctrl.accept_refine(self.result(first))
        self.assertEqual(self.ctrl.buffer.rows[1]["x"], 40)
        self.ctrl.accept_refine(self.result(self.request.call_args.args[0]))
        self.assertEqual(self.ctrl.buffer.rows[1]["x"], 42)

    def test_navigation_commit_cancel_and_assist_change_discard_late_results(self):
        for action in (self.ctrl.navigation, self.ctrl.finish, self.ctrl.cancel,
                       lambda: self.panel.assist.setCurrentText("None")):
            with self.subTest(action=action), patch.object(self.window, "after_model_changed"):
                request = self.click()
                action()
                self.ctrl.accept_refine(self.result(request))
                if self.ctrl.buffer:
                    self.assertEqual(self.ctrl.buffer.rows[1]["x"], 40)
                self.ctrl.cancel()
                self.panel.track_id.setText(str(self.window.session.max_numeric_track_id + 1))
                self.panel.assist.setCurrentText("YOLO")
                self.ctrl.start_manual()

    def test_full_detection_pending_prevents_a_second_model(self):
        proc = QProcess(self.window)
        proc.setProperty("inference_job", True)
        proc.setProperty("launch_pending", True)
        self.assertIsNone(self.window.tracking_yolo_launch_spec())
        self.assertIn("full-video inference", self.panel.status.text())

    def test_launch_spec_uses_detection_model_and_environment(self):
        with tempfile.NamedTemporaryFile(suffix=".pt") as file, patch.object(self.window, "inference_worker_command", return_value=("python", ["worker.py"])):
            self.window.inference_model_edit.setText(file.name)
            self.window.inference_device_combo.setCurrentText("cpu")
            self.window.inference_half_check.setChecked(True)
            program, args, tf32 = self.window.tracking_yolo_launch_spec()
        self.assertEqual(program, "python")
        self.assertIn("--roi-server", args)
        self.assertEqual(args[args.index("--model") + 1], file.name)
        self.assertEqual(args[args.index("--device") + 1], "cpu")
        self.assertIn("--half", args)

    def test_full_detection_starts_only_after_roi_exit_and_can_be_canceled_before_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            roi = root / "roi.py"
            job = root / "job.py"
            roi.write_text(FAKE_WORKER, encoding="utf-8")
            job.write_text("import time; time.sleep(.15)", encoding="utf-8")
            for cancel in (False, True):
                self.ctrl.yolo.configure((sys.executable, (str(roi),), "0"))
                self.pump(lambda: self.ctrl.yolo.ready)
                with patch.object(self.window, "inference_worker_command", return_value=(sys.executable, [str(job)])), \
                     patch.object(self.window, "resolve_inference_device_for_launch", return_value="cpu"):
                    proc = self.window.start_inference_process(root / "test.avi", root)
                self.assertTrue(proc.property("launch_pending"))
                self.assertIsNone(self.window.tracking_yolo_launch_spec())
                started = []
                proc.started.connect(lambda: started.append(self.ctrl.yolo.process is None))
                if cancel:
                    self.window.stop_inference_process()
                self.pump(lambda: self.window.inference_process is None)
                self.assertEqual(started, [] if cancel else [True])

    def test_refinement_schedules_recovery_and_survives_csv(self):
        request = self.click()
        with patch.object(self.window, "schedule_recovery_snapshot") as recovery:
            self.ctrl.accept_refine(self.result(request))
        recovery.assert_called_once_with("tracking-refined")
        snapshot = self.ctrl.recovery_session()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "refined.csv"
            snapshot.working_df.to_csv(path, index=False)
            import pandas as pd
            row = pd.read_csv(path).iloc[0]
        self.assertEqual(row["position_source"], "yolo_assist")
        self.assertEqual(row["assist_confidence"], .85)

    def test_new_manual_correction_clears_old_assist_confidence(self):
        request = self.click()
        self.ctrl.accept_refine(self.result(request))
        track_id = self.ctrl.buffer.track_id
        with patch.object(self.window, "after_model_changed"):
            self.ctrl.finish()
        buffer = TrackingBuffer(self.window.session, track_id, "bee", "Manual")
        row = buffer.put(1, dict(x=70, y=60, w=9, h=9), "manual_point")
        self.assertTrue(np.isnan(row["assist_confidence"]))


if __name__ == "__main__":
    unittest.main()
