"""Debounce Scale fitting and publish only the latest result for this project."""
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

from PySide6.QtCore import QObject, QTimer

from ui.scale_fit import evaluate_scale_draft, scale_fit_error


def _evaluate(inputs):
    start = perf_counter()
    return evaluate_scale_draft(inputs), (perf_counter() - start) * 1000.


class ScaleDraftController(QObject):
    def __init__(self, reviewer):
        super().__init__(reviewer)
        self.reviewer = reviewer
        self.generation = 0
        self.result = None
        self.last_valid = None
        self._result_key = None
        self._requested = False
        self._future = None
        self._executor = None
        self.timings = []
        self.debounce = QTimer(self, singleShot=True, interval=150)
        self.debounce.timeout.connect(self._start)
        self.poll = QTimer(self, interval=20)
        self.poll.timeout.connect(self._finished)

    @property
    def pending(self):
        return self._requested

    def invalidate(self, *, keep_preview=True):
        self.generation += 1
        self.result = None
        if not keep_preview:
            self.last_valid = None
        self._requested = True
        self.debounce.start()

    def clear(self):
        self.generation += 1
        self._requested = False
        self.debounce.stop()
        self.result = self.last_valid = self._result_key = None

    def close(self):
        self.clear()
        self.poll.stop()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)

    def request_now(self):
        """Process an explicit request without waiting for any running fit."""
        key = self.reviewer.scale_draft_key()
        if self._result_key == key and self.result is not None:
            return self.result
        if not self._requested:
            self.invalidate()
        self.debounce.stop()
        self._start()
        return self.result

    def validated(self):
        if self.result is not None and self._result_key == self.reviewer.scale_draft_key():
            return self.result
        return None

    def preview_during_drag(self):
        w = self.reviewer
        # Keep this path independent of Camera registration and the planar comparison.
        bars = w.scale_pending_bars
        if len(bars) != 1 or len(bars[0]['points']) > 8 or w.camera_motion_enable_check.isChecked():
            return
        self._start(simple_only=True)

    def _start(self, *, simple_only=False):
        w = self.reviewer
        if self._future is not None or not self._requested or w._closing or not w.scale_edit_active:
            return
        generation = self.generation
        key = w.scale_draft_key()
        try:
            inputs = w.capture_scale_fit(w.scale_model_combo.currentData(), w.scale_draft_options,
                                         use_draft=True)
        except (ValueError, ArithmeticError) as exc:
            self._publish(generation, key, scale_fit_error(exc), 0., False)
            return
        simple = (not inputs.coverage and inputs.mode not in ('local_field', 'affine', 'homography')
                  and len(inputs.lines) <= 1 and sum(len(bar['points']) for bar in inputs.lines) <= 8)
        if simple:
            result, elapsed = _evaluate(inputs)
            self._publish(generation, key, result, elapsed, False)
        elif not simple_only:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='scale-fit')
            self._future = self._executor.submit(_evaluate, inputs)
            self._submitted = (generation, key)
            self.poll.start()

    def _finished(self):
        if self._future is None or not self._future.done():
            return
        future, self._future = self._future, None
        self.poll.stop()
        try:
            result, elapsed = future.result()
        except Exception as exc:
            result, elapsed = scale_fit_error(exc), 0.
        self._publish(*self._submitted, result, elapsed, True)
        if self._requested and not self.debounce.isActive():
            self._start()

    def _publish(self, generation, key, result, elapsed, background):
        w = self.reviewer
        current = (w.scale_edit_active and not w._closing and generation == self.generation
                   and key == w.scale_draft_key())
        self.timings.append((generation, elapsed, background, current))
        if len(self.timings) > 512:
            del self.timings[:-512]
        if not current:
            if generation == self.generation:
                self._requested = False
            return
        self._result_key = key
        self._requested = False
        self.result = result
        if result.state in ('accepted', 'conditional'):
            self.last_valid = result.calibration
        elif result.state == 'conflict':
            # A transient fit during a drag must not survive a rejected draft.
            self.last_valid = None
        w.scale_draft_completed(result)
