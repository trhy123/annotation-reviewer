from __future__ import annotations
from collections import OrderedDict
from pathlib import Path
from core.reviewer_core import safe_int
from typing import Callable
import cv2
import numpy as np
import threading
from media.color import color_settings
from media.decoding import open_video_capture
from media.video_frame_reader import OrdinalVideoCapture


class ExactPausedFrameDecoder:
    """Coalescing frame-accurate decoder used only for paused navigation.

    The worker owns its VideoCapture. New requests replace queued obsolete
    requests, so slider scrubbing cannot build an unbounded decode backlog.
    Results are returned through a Qt signal supplied by MainWindow.
    """

    def __init__(self, result_callback: Callable[[int, int, object, str], None]):
        self._result_callback = result_callback
        self._condition = threading.Condition()
        self._pending: tuple[int, str, int] | None = None
        self._prefetch: tuple[int, str, int] | None = None
        self._closed = False
        self._reset_requested = False
        self._capture: cv2.VideoCapture | None = None
        self._capture_path = ""
        self._last_frame = 0
        self._serial = 0
        self._active = False
        self._active_request = None
        self._cancel_serial = 0
        self._cache: OrderedDict[tuple[str, int], np.ndarray] = OrderedDict()
        self._cache_limit = 12
        self._cache_bytes = 0
        self._cache_limit_bytes = 96*1024*1024
        self._thread = threading.Thread(
            target=self._run,
            name="annotation-reviewer-exact-paused-decode",
            daemon=True,
        )
        self._thread.start()

    def request(self, generation: int, video_path: Path | str, frame_id: int) -> None:
        with self._condition:
            self._serial += 1
            # A completed read leaves a useful sequential pipe open. Killing
            # that idle pipe here made every one-frame step start FFmpeg again.
            nearby = bool(self._active_request is not None
                          and self._active_request[0] == str(video_path)
                          and abs(int(frame_id)-self._active_request[1]) <= 32)
            if self._active and not nearby:
                self._cancel_serial += 1
                self._interrupt_decode()
            self._prefetch = None
            self._pending = (int(generation), str(video_path), int(frame_id))
            self._condition.notify()

    def prefetch(self, video_path: Path | str, frame_id: int) -> None:
        """Read at most one following picture while the GUI presents this one."""
        with self._condition:
            if self._closed or self._pending is not None:
                return
            self._prefetch = (0, str(video_path), int(frame_id))
            self._condition.notify()

    def take_sequential_capture(self, video_path, next_frame, ffmpeg, input_args, *, cancelled=None):
        """Transfer an idle FFmpeg reader already positioned at the playback start."""
        with self._condition:
            capture = self._capture
            if (self._closed or self._active or self._reset_requested or self._pending or self._prefetch
                    or self._capture_path != str(video_path) or not isinstance(capture, OrdinalVideoCapture)
                    or capture._pipe_preview or capture.pipe_position != int(next_frame) - 1 or capture.process is None
                    or capture.process.poll() is not None or capture.ffmpeg != ffmpeg
                    or capture.input_args != input_args or capture.color_settings != color_settings()):
                return None
            self._capture = None
            self._capture_path = ""
            self._last_frame = 0
            capture.cancelled = cancelled
            return capture

    def reset(self) -> None:
        with self._condition:
            self._serial += 1
            self._cancel_serial += 1
            self._interrupt_decode()
            self._pending = None
            self._prefetch = None
            self._reset_requested = True
            self._condition.notify()

    def cancel(self) -> None:
        with self._condition:
            self._serial += 1
            self._cancel_serial += 1
            self._pending = None
            self._prefetch = None
            if self._active:
                self._interrupt_decode()
            self._condition.notify()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._serial += 1
            self._cancel_serial += 1
            self._interrupt_decode()
            self._pending = None
            self._prefetch = None
            self._condition.notify_all()
        self._thread.join(timeout=1.0)

    def _interrupt_decode(self):
        process = getattr(self._capture, 'process', None)
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass

    def _release_capture(self) -> None:
        capture = self._capture
        self._capture = None
        self._capture_path = ""
        self._last_frame = 0
        if capture is not None:
            try:
                capture.release()
            except Exception:
                pass

    def _open_capture(self, path: str) -> cv2.VideoCapture:
        if self._capture is not None and self._capture_path == path:
            return self._capture
        self._release_capture()
        capture = open_video_capture(path)
        if not capture.isOpened():
            capture.release()
            raise RuntimeError(f"Could not open video for exact frame decoding: {path}")
        self._capture = capture
        self._capture_path = path
        return capture

    def _decode(self, path: str, frame_id: int) -> np.ndarray:
        key = (path, int(frame_id))
        cached = self._cache.pop(key, None)
        if cached is not None:
            self._cache[key] = cached
            return cached
        capture = self._open_capture(path)
        if self._last_frame + 1 != int(frame_id):
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(frame_id) - 1)
        ok, frame = capture.read()
        if not ok or frame is None:
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(frame_id) - 1)
            ok, frame = capture.read()
        if not ok or frame is None:
            raise RuntimeError(f"Could not decode exact frame {int(frame_id)}.")
        reported_next = safe_int(round(capture.get(cv2.CAP_PROP_POS_FRAMES)), None)
        if reported_next is not None and int(reported_next) != int(frame_id):
            capture.set(cv2.CAP_PROP_POS_FRAMES, int(frame_id) - 1)
            ok, retry = capture.read()
            if not ok or retry is None:
                raise RuntimeError(f"Could not verify exact frame {int(frame_id)}.")
            frame = retry
        self._last_frame = int(frame_id)
        result = np.ascontiguousarray(frame)
        self._cache[key] = result
        self._cache_bytes += result.nbytes
        while len(self._cache) > 1 and (len(self._cache) > self._cache_limit
                                       or self._cache_bytes > self._cache_limit_bytes):
            _, removed = self._cache.popitem(last=False)
            self._cache_bytes -= removed.nbytes
        return result

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._pending is None and self._prefetch is None and not self._closed and not self._reset_requested:
                    self._condition.wait()
                if self._closed:
                    self._release_capture()
                    return
                if self._reset_requested:
                    self._reset_requested = False
                    self._cache.clear()
                    self._cache_bytes = 0
                    self._release_capture()
                if self._pending is None and self._prefetch is None:
                    continue
                prefetch = self._pending is None
                generation, path, frame_id = self._prefetch if prefetch else self._pending
                serial = self._serial
                if prefetch:
                    self._prefetch = None
                else:
                    self._pending = None
                self._active = True
                self._active_request = (path, frame_id)
                cancel_serial = self._cancel_serial
            try:
                capture = self._open_capture(path)
                if hasattr(capture, 'cancelled'):
                    capture.cancelled = lambda: self._closed or self._cancel_serial != cancel_serial
                frame = self._decode(path, frame_id)
                error = ""
            except InterruptedError:
                self._release_capture()
                with self._condition:
                    self._active = False
                    self._active_request = None
                continue
            except Exception as exc:
                frame = None
                error = str(exc)
            with self._condition:
                self._active = False
                self._active_request = None
                if not prefetch and not self._closed and not self._reset_requested and serial == self._serial:
                    self._result_callback(int(generation), int(frame_id), frame, error)
