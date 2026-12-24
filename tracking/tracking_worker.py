import copy
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Condition, Thread

import cv2
from media.video_frame_reader import OrdinalVideoCapture
from PySide6.QtCore import QObject, Signal

from .tracking_engine import TrackingEngine
from .local_refine import EdgeAssist


class TrackingWorker(QObject):
    completed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.condition = Condition()
        self.pending = None
        self.serial = 0
        self.closed = False
        self.thread = None
        self.providers = {"Edge": EdgeAssist()}

    def submit(self, request):
        with self.condition:
            if self.closed:
                return
            self.pending = request  # one latest queued request; one in flight
            self.serial += 1
            if self.thread is None:
                self.thread = Thread(target=self.run, daemon=True, name="annotation-tracking")
                self.thread.start()
            self.condition.notify()

    def close(self):
        with self.condition:
            self.closed = True
            self.pending = None
            self.condition.notify()

    def cancel_pending(self):
        with self.condition:
            self.pending = None
            self.serial += 1

    def run(self):
        capture, path = None, None
        executor = None
        workers = 0
        decoder = ThreadPoolExecutor(max_workers=1, thread_name_prefix="track-decode")
        prefetched = None
        try:
            while True:
                with self.condition:
                    self.condition.wait_for(lambda: self.closed or self.pending is not None)
                    if self.closed:
                        return
                    request, self.pending = self.pending, None
                    serial = self.serial
                result = dict(request)
                try:
                    if path != request["path"]:
                        if prefetched is not None:
                            prefetched[1].result()
                            prefetched = None
                        if capture is not None:
                            capture.release()
                        capture = OrdinalVideoCapture(request["path"], preview=True)
                        path = request["path"]
                    frame = request["frame"]
                    started = time.perf_counter()
                    if prefetched is not None:
                        value = prefetched[1].result()
                        image = value if prefetched[0] == frame and prefetched[2] == getattr(capture.timeline, "epoch", 0) else None
                        prefetched = None
                    else:
                        image = None
                    if image is None:
                        image = decoder.submit(capture.read_frame, frame).result()
                    result['decode_wait_ms'] = (time.perf_counter()-started)*1000
                    if image is None:
                        raise RuntimeError(f"Cannot decode frame {frame}")
                    result["image"] = image
                    action = request["action"]
                    wanted = min(16, max(1, int(getattr(request.get('settings'),'match_workers',1))))
                    if wanted != workers:
                        if executor is not None:executor.shutdown(wait=True)
                        executor = ThreadPoolExecutor(max_workers=wanted, thread_name_prefix="track-template") if wanted > 1 else None
                        workers = wanted
                    following = frame + request.get('direction', 1)
                    if action in ('match', 'keyframe') and request['settings'].prefetch and following >= 1:
                        prefetched = (following, decoder.submit(capture.read_frame, following), getattr(capture.timeline, "epoch", 0))
                    started = time.perf_counter()
                    if action == "keyframe":
                        engine = copy.deepcopy(request.get("engine"))
                        if engine is None:
                            engine = TrackingEngine(image, frame, request["box"], request["settings"])
                        else:
                            engine.settings = request["settings"]
                            engine.add_template(image, frame, request["box"])
                        result["engine"] = engine
                        result["box"] = engine.marked_box(image.shape[1], image.shape[0])
                    elif action == "match":
                        if request.get("engine") is None:
                            raise RuntimeError("Set a keyframe first")
                        # A canceled result must not evolve the accepted template.
                        engine = copy.deepcopy(request["engine"])
                        engine.settings = request["settings"]
                        # Independent templates and poses share the worker pool.
                        # Accepted frame state still evolves in order.
                        result["box"], result["match"], result["stop"] = engine.step(image, frame, request.get("cursor"), executor)
                        result["engine"] = engine
                    elif action in ('pose_seed', 'pose_step'):
                        from tracking.pose_tracking import template_step
                        result['point_engines'],result['observations'] = template_step(
                            request['point_engines'],image,frame,request['settings'],request['pose'],
                            request['keys'],request['size'],request['linked'],seed=action=='pose_seed',
                            executor=executor)
                    elif action == "refine":
                        provider = self.providers.get(request["assist"])
                        result["box"] = provider.refine(image, request["box"]) if provider else None
                    elif action == 'weights':
                        engine = copy.deepcopy(request['engine'])
                        engine.settings = request['settings']
                        engine.calibrate_weights(image,frame)
                        result['engine'] = engine
                    result['compute_ms'] = (time.perf_counter()-started)*1000
                except Exception as exc:
                    result["error"] = str(exc)
                with self.condition:
                    if not self.closed and serial == self.serial:
                        self.completed.emit(result)
        finally:
            if executor is not None:executor.shutdown(wait=True, cancel_futures=True)
            decoder.shutdown(wait=True, cancel_futures=True)
            if capture is not None:
                capture.release()
