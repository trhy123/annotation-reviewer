"""Qt IPC client. Models are owned solely by the external InferenceWorker."""
import json

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Signal


class YoloROIClient(QObject):
    completed = Signal(object)
    status = Signal(str)
    busyChanged = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = None
        self.spec = None
        self.ready = False
        self.classes = None
        self.pending = self.inflight = None
        self.serial = 0
        self.output = b""
        self.errors = ""
        self.stopping = False
        self.callbacks = []
        self.restart_spec = None
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.timed_out)

    def configure(self, spec):
        if self.process is not None:
            if self.spec != spec or self.stopping:
                self.stop_then()
                if self.process is None:
                    self.configure(spec)
                else:
                    self.restart_spec = spec
            return
        self.spec = spec
        self.ready = False
        self.output = b""
        self.errors = ""
        proc = QProcess(self)
        self.process = proc
        proc.setProgram(spec[0])
        proc.setArguments(list(spec[1]))
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("PYTHONIOENCODING", "utf-8")
        environment.insert("PYTHONUTF8", "1")
        environment.insert("ANNOTATION_REVIEWER_ALLOW_TF32", spec[2])
        proc.setProcessEnvironment(environment)
        proc.readyReadStandardOutput.connect(self.read_output)
        proc.readyReadStandardError.connect(self.read_errors)
        proc.finished.connect(self.exited)
        proc.errorOccurred.connect(self.process_error)
        self.timeout.start(120000)
        self.status.emit("YOLO loading in InferenceWorker; manual clicks remain available.")
        self.busyChanged.emit(True)
        proc.start()

    def submit(self, request):
        self.serial += 1
        self.pending = dict(request, request_id=self.serial)
        self.busyChanged.emit(True)
        self.send_latest()

    def cancel_pending(self):
        self.serial += 1
        self.pending = None
        self.busyChanged.emit(self.process is not None and not self.ready and not self.stopping)

    def send_latest(self):
        if not self.ready or self.stopping or self.inflight is not None or self.pending is None:
            return
        self.inflight, self.pending = self.pending, None
        request = self.inflight
        if request.get('pose_target') and self.classes == {'instance'}:
            # SLEAP has a single generic model class. Keep the user's class on the track.
            request['class_name'] = 'instance'
        if self.classes is not None and request["class_name"].strip().casefold() not in self.classes:
            self.inflight = None
            self.completed.emit(dict(request, box=None, error="Selected class is not present in the loaded model"))
            self.busyChanged.emit(False)
            return
        payload = {key: request[key] for key in ("action", "path", "frame", "box", "class_name", "request_id")}
        for key in ('picture_seconds', 'inference_roi', 'pose_profiles', 'pose_target'):
            if key in request:
                payload[key] = request[key]
        # Metadata stays in this process; the worker only receives source-frame input.
        self.process.write((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        self.timeout.start(60000)

    def read_output(self):
        self.output += bytes(self.process.readAllStandardOutput())
        while b"\n" in self.output:
            line, self.output = self.output.split(b"\n", 1)
            try:
                payload = json.loads(line)
            except ValueError:
                continue  # Ultralytics may print startup information.
            if not isinstance(payload, dict) or self.stopping:
                continue
            event = payload.get("event")
            if event == "roi_ready":
                if payload.get("protocol") != 1:
                    self.fail("Unsupported InferenceWorker ROI protocol; update the worker.")
                    return
                self.timeout.stop()
                self.ready = True
                self.classes = {str(name).casefold() for name in payload["classes"]} if "classes" in payload else None
                self.status.emit(f"YOLO ready ({payload.get('device', 'worker device')}). Click targets to refine boxes asynchronously.")
                self.send_latest()
                self.busyChanged.emit(self.inflight is not None or self.pending is not None)
            elif event == "roi_result" and self.inflight is not None:
                if payload.get("request_id") != self.inflight["request_id"]:
                    continue
                request, self.inflight = self.inflight, None
                self.timeout.stop()
                if request["request_id"] == self.serial:
                    self.completed.emit(dict(request, box=payload.get("box"), error=payload.get("error")))
                self.send_latest()
                self.busyChanged.emit(self.inflight is not None or self.pending is not None)
            elif event == "error":
                self.fail(str(payload.get("error", "InferenceWorker failed")))
                return

    def read_errors(self):
        self.errors = (self.errors + bytes(self.process.readAllStandardError()).decode("utf-8", errors="replace"))[-4000:]

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.fail(self.process.errorString())

    def timed_out(self):
        self.fail("InferenceWorker ROI request timed out; fixed boxes retained.")

    def fail(self, message):
        request = self.pending or self.inflight
        if request and request.get('pose_target') and request['request_id'] == self.serial:
            self.completed.emit(dict(request, box=None, error=message))
        self.status.emit("YOLO unavailable: " + message)
        self.stop_then()

    def stop_then(self, callback=None):
        """Release the model before another inference job starts; never block Qt."""
        self.cancel_pending()
        self.restart_spec = None
        self.ready = False
        self.timeout.stop()
        if callback is not None:
            self.callbacks.append(callback)
        self.stopping = True
        self.busyChanged.emit(False)
        if self.process is None or self.process.state() == QProcess.ProcessState.NotRunning:
            self.exited()
        else:
            self.process.kill()

    def exited(self, *_):
        expected = self.stopping
        restart, pending = self.restart_spec, self.pending
        self.restart_spec = None
        proc, self.process = self.process, None
        self.timeout.stop()
        self.ready = False
        self.pending = self.inflight = None
        self.stopping = False
        self.busyChanged.emit(False)
        if proc is not None:
            proc.deleteLater()
            if not expected:
                self.status.emit("YOLO worker exited; fixed boxes retained. " + self.errors[-500:])
        callbacks, self.callbacks = self.callbacks, []
        for callback in callbacks:
            callback()
        if restart is not None:
            self.configure(restart)
            self.pending = pending
