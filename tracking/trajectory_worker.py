"""Latest-only background curve fitting, independent of widget state."""
from threading import Condition, Thread
from PySide6.QtCore import QObject, Signal
from .trajectory_edit import smooth_positions, transform_positions, redistribute_positions, redraw_positions


class TrajectoryWorker(QObject):
    completed = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.condition = Condition()
        self.pending = None
        self.serial = 0
        self.closed = False
        self.thread = None

    def submit(self, request):
        with self.condition:
            self.serial += 1
            self.pending = (self.serial, request)
            if self.thread is None:
                self.thread = Thread(target=self.run, daemon=True, name="trajectory-fit")
                self.thread.start()
            self.condition.notify()

    def cancel(self):
        with self.condition:
            self.serial += 1
            self.pending = None

    def close(self):
        with self.condition:
            self.closed = True
            self.pending = None
            self.condition.notify()

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.pending is not None)
                if self.closed:
                    return
                serial, request = self.pending
                self.pending = None
            result = dict(request, fit_serial=serial)
            try:
                compute={'transform': transform_positions, 'redistribute': redistribute_positions,
                         'draw': redraw_positions}.get(request.get('kind'), smooth_positions)
                result["xy"] = compute(**request["settings"])
            except Exception as exc:
                result["error"] = str(exc)
            with self.condition:
                if not self.closed and serial == self.serial:
                    self.completed.emit(result)
