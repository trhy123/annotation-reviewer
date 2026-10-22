from __future__ import annotations
from app.constants import PERFORMANCE_DEFAULTS
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from media.video_frame_reader import OrdinalVideoCapture
import cv2
import math
import numpy as np
import queue
import threading
from media.decoding import auto_ffmpeg_codec, auto_ffmpeg_hwaccel, ffmpeg_hwaccel_args, ffmpeg_rawvideo_format_args, open_video_capture, resolve_ffmpeg_executable, resolve_ffprobe_executable


class Playback_DecodeMixin:
    def read_video_frame(self, frame_id: int, *, sequential_skip: bool = False) -> np.ndarray | None:
        frame_id = self.navigation_frame(frame_id)
        if frame_id in self.frame_cache:
            frame = self.frame_cache.pop(frame_id)
            self.frame_cache[frame_id] = frame
            return frame
        if self.cap is None or self.session.video_path is None:
            return None
        if sequential_skip and self.last_cap_frame < frame_id:
            frame = None
            while self.last_cap_frame < frame_id:
                if self.last_cap_frame + 1 < frame_id:
                    ret = self.cap.grab()
                    if not ret:
                        frame = None
                        break
                    self.last_cap_frame += 1
                else:
                    ret, frame = self.cap.read()
                    if not ret:
                        frame = None
                        break
                    self.last_cap_frame += 1
            if frame is None:
                return None
            self.frame_cache[frame_id] = frame
            while len(self.frame_cache) > self.frame_cache_limit:
                self.frame_cache.popitem(last=False)
            return frame
        if self.last_cap_frame + 1 != frame_id:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, frame_id - 1)
        ret, frame = self.cap.read()
        if not ret:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, frame_id - 1)
            ret, frame = self.cap.read()
        if not ret:
            return None
        self.last_cap_frame = frame_id
        self.frame_cache[frame_id] = frame
        while len(self.frame_cache) > self.frame_cache_limit:
            self.frame_cache.popitem(last=False)
        return frame

    def clear_decode_queue(self) -> None:
        self.decoded_frame_buffer.clear()
        slots = getattr(self.decode_queue, 'reverse_slots', None)
        if slots is not None and self.decode_queue.reverse_block_active:
            self.decode_queue.reverse_block_active = False
            slots.release()
        while True:
            try:
                self.decode_queue.get_nowait()
                if slots is not None:
                    slots.release()
            except queue.Empty:
                break

    def stop_decode_worker(self) -> None:
        self.decode_stop.set()
        capture = getattr(self, 'decode_capture', None)
        process = getattr(capture, 'process', None)
        if process is not None and process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        thread = self.decode_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=0.05)
        self.decode_thread = None
        self.clear_decode_queue()

    def ffmpeg_decode_worker_loop(self, video_path: str, start_frame: int, max_frame: int, stop=None, output=None, direction=1) -> None:
        stop = self.decode_stop if stop is None else stop
        output = self.decode_queue if output is None else output
        if stop.is_set():
            return
        width = int(self.session.width or 0)
        height = int(self.session.height or 0)
        fps = safe_float(self.session.fps, 25.0)
        if width <= 0 or height <= 0 or not math.isfinite(fps) or fps <= 0:
            self.decode_error_message = "FFmpeg decoder needs known video width, height, and FPS. Select OpenCV backend explicitly if you want OpenCV decoding."
            return
        ffmpeg_text = self.decoder_ffmpeg_edit.text().strip() if hasattr(self, "decoder_ffmpeg_edit") else str(self.settings.value("decoder/ffmpeg_path", "ffmpeg"))
        ffmpeg = resolve_ffmpeg_executable(ffmpeg_text)
        if not ffmpeg:
            self.decode_error_message = "FFmpeg executable was not found. Select OpenCV backend or configure decoder/ffmpeg_path."
            return
        start_frame = max(1, int(start_frame))
        start_sec = self.frame_to_video_pts(start_frame)
        threads = int(self.decoder_threads_spin.value()) if hasattr(self, "decoder_threads_spin") else (safe_int(self.settings.value("decoder/threads", PERFORMANCE_DEFAULTS["decoder/threads"]), PERFORMANCE_DEFAULTS["decoder/threads"]) or 0)
        hwaccel = self.decoder_hwaccel_combo.currentText().strip().lower() if hasattr(self, "decoder_hwaccel_combo") else str(self.settings.value("decoder/hwaccel", "none")).strip().lower()
        requested_codec = self.decoder_codec_combo.currentText().strip().lower() if hasattr(self, "decoder_codec_combo") else str(self.settings.value("decoder/video_codec", "auto")).strip().lower()
        ffprobe_text = self.decoder_ffprobe_edit.text().strip() if hasattr(self, "decoder_ffprobe_edit") else str(self.settings.value("decoder/ffprobe_path", "ffprobe"))
        codec, source_codec = auto_ffmpeg_codec(video_path, requested_codec, hwaccel, ffmpeg, ffprobe_text)
        effective_hwaccel = auto_ffmpeg_hwaccel(hwaccel, source_codec)
        input_args = ffmpeg_hwaccel_args(effective_hwaccel)
        if codec:
            input_args += ['-c:v', codec]
        if threads > 0:
            input_args += ['-threads', str(threads)]
        format_args = ffmpeg_rawvideo_format_args(effective_hwaccel)
        output_filter = format_args[1]+',' if format_args[0] == '-vf' else ''
        capture = OrdinalVideoCapture(video_path, ffmpeg=ffmpeg,
            ffprobe=resolve_ffprobe_executable(ffprobe_text, ffmpeg),
            input_args=input_args, output_filter=output_filter, prefer_ffmpeg=True, preview=True,
            cache_limit_bytes=0, cancelled=stop.is_set)
        capture.runtime_request = (str(video_path), hwaccel, requested_codec)
        if not stop.is_set():
            self.decode_capture = capture
        try:
            self.stream_decoded_frames(capture, start_frame, max_frame, stop, output, direction)
        except Exception as exc:
            if not stop.is_set():
                self.decode_error_message = str(exc)
        finally:
            if getattr(self, 'decode_capture', None) is capture:
                self.decode_capture = None
            capture.release()

    def decode_worker_loop(self, video_path: str, start_frame: int, max_frame: int, stop=None, output=None, direction=1) -> None:
        backend = self.decoder_backend_combo.currentText().strip().lower() if hasattr(self, "decoder_backend_combo") else str(self.settings.value("decoder/backend", "ffmpeg")).strip().lower()
        if backend == "ffmpeg":
            self.ffmpeg_decode_worker_loop(video_path, start_frame, max_frame, stop, output, direction)
            return
        self.decode_worker_loop_opencv(video_path, start_frame, max_frame, stop, output, direction)

    def decode_worker_loop_opencv(self, video_path: str, start_frame: int, max_frame: int, stop=None, output=None, direction=1) -> None:
        stop = self.decode_stop if stop is None else stop
        output = self.decode_queue if output is None else output
        if stop.is_set():
            return
        cap = open_video_capture(video_path)
        if isinstance(cap, OrdinalVideoCapture):
            cap.cache_limit_bytes = 0
        if not stop.is_set():
            self.decode_capture = cap
        try:
            if not cap.isOpened():
                return
            if hasattr(cap, 'cancelled'):
                cap.cancelled = stop.is_set
            self.stream_decoded_frames(cap, start_frame, max_frame, stop, output, direction)
        except Exception as exc:
            if not stop.is_set():
                self.decode_error_message = str(exc)
        finally:
            if getattr(self, 'decode_capture', None) is cap:
                self.decode_capture = None
            cap.release()

    def stream_decoded_frames(self, capture, start_frame, max_frame, stop, output, direction=1):
        """Publish complete reverse blocks so the next block can decode immediately."""
        end = min(int(max_frame), max(1, int(start_frame)))
        while not stop.is_set():
            begin = max(1, end-int(self.decode_reverse_chunk_frames)+1) if direction < 0 else end
            limit = end if direction < 0 else int(max_frame)
            slots = getattr(output, 'reverse_slots', None) if direction < 0 else None
            reserved = False
            if slots is not None:
                while not stop.is_set():
                    if slots.acquire(timeout=.02):
                        reserved = True
                        break
                if not reserved:
                    return
            try:
                capture.set(cv2.CAP_PROP_POS_FRAMES, begin-1)
                block = []
                for frame_id in range(begin, limit+1):
                    if stop.is_set():
                        return
                    ok, frame = capture.read()
                    if not ok or stop.is_set():
                        return
                    if output is self.decode_queue and hasattr(capture, 'runtime_request'):
                        self.decoder_runtime_info = (capture.runtime_request, dict(capture.decoder_info))
                    if direction < 0:
                        block.append((frame_id, frame))
                    else:
                        self.put_decoded_frame(output, stop, frame_id, frame)
                if direction > 0:
                    return
                block.reverse()
                if not self.put_decoded_block(output, stop, block):
                    return
                reserved = False  # The GUI releases the slot after consuming the block.
                del block, frame
            finally:
                if reserved:
                    slots.release()
            if begin == 1:
                return
            end = begin-1

    def put_decoded_block(self, output, stop, block):
        while not stop.is_set():
            try:
                output.put(block, timeout=.02)
                if output is self.decode_queue:
                    self.decode_last_frame = block[-1][0]
                return True
            except queue.Full:
                continue
        return False

    def put_decoded_frame(self, output, stop, frame_id, frame):
        while not stop.is_set():
            try:
                output.put((frame_id, frame), timeout=.02)
                # An old, cancelled worker must never replace the new
                # worker's cursor after a navigation restart.
                if output is self.decode_queue:
                    self.decode_last_frame = frame_id
                return
            except queue.Full:
                continue

    def start_decode_worker(self, start_frame: int, *, direction=1) -> None:
        self.stop_decode_worker()
        if self.session.video_path is None:
            return
        self.decode_stop = threading.Event()
        frame_bytes = max(1, int(self.session.width or 1)*int(self.session.height or 1)*3)
        # Forward queues stay below 256 MiB. Reverse uses three blocks of at
        # most 192 MiB each, including whichever block is being decoded.
        requested_queue = int(getattr(self, 'decode_queue_limit', self.decode_queue.maxsize))
        frames = max(2, min(requested_queue+int(self.decode_buffer_limit), 256*1024*1024//frame_bytes))
        queue_frames = max(1, min(requested_queue, frames//2))
        self.decode_active_buffer_limit = max(1, min(int(self.decode_buffer_limit), frames-queue_frames))
        self.decode_reverse_chunk_frames = max(1, min(128, 192*1024*1024//frame_bytes))
        self.decode_direction = -1 if direction < 0 else 1
        self.decode_queue = queue.Queue(maxsize=queue_frames)
        if direction < 0:
            # Three slots include the displayed, ready and currently decoding
            # blocks. A slow GUI cannot create an unbounded prefetch backlog.
            self.decode_queue = queue.Queue(maxsize=2)
            self.decode_queue.reverse_slots = threading.BoundedSemaphore(3)
            self.decode_queue.reverse_block_active = False
            self.decode_active_buffer_limit = self.decode_reverse_chunk_frames
        self.decode_start_frame = max(1, int(start_frame))
        self.decode_last_frame = self.decode_start_frame - 1
        self.decode_error_message = ""
        self.decode_error_reported = False
        self.decode_thread = threading.Thread(
            target=self.decode_worker_loop,
            args=(str(self.session.video_path), self.decode_start_frame, int(self.session.max_frame), self.decode_stop, self.decode_queue, self.decode_direction),
            name="annotation-reviewer-decode",
            daemon=True,
        )
        self.decode_thread.start()

    def drain_decode_queue(self) -> None:
        slots = getattr(self.decode_queue, 'reverse_slots', None)
        if slots is not None:
            if self.decoded_frame_buffer:
                return
            if self.decode_queue.reverse_block_active:
                self.decode_queue.reverse_block_active = False
                slots.release()
            try:
                block = self.decode_queue.get_nowait()
            except queue.Empty:
                return
            self.decode_queue.reverse_block_active = True
            self.decoded_frame_buffer.update(block)
            return
        # Never evict an unpresented frame to make room for speculative future
        # frames. The queue provides backpressure when this buffer is full.
        limit = int(getattr(self, 'decode_active_buffer_limit', self.decode_buffer_limit))
        for _ in range(min(self.decode_queue.qsize(), max(0, limit-len(self.decoded_frame_buffer)))):
            try:
                frame_id, frame = self.decode_queue.get_nowait()
            except queue.Empty:
                break
            self.decoded_frame_buffer[int(frame_id)] = frame

    def take_decoded_frame(self, target_frame: int, *, direction=1) -> tuple[int, np.ndarray] | None:
        for old_frame in list(self.decoded_frame_buffer):
            if (old_frame-self.current_frame)*direction <= 0:
                self.decoded_frame_buffer.pop(old_frame, None)
        self.drain_decode_queue()
        if not self.decoded_frame_buffer:
            return None
        target = int(target_frame)
        for old_frame in list(self.decoded_frame_buffer.keys()):
            if (old_frame-self.current_frame)*direction <= 0:
                self.decoded_frame_buffer.pop(old_frame, None)
        if target not in self.decoded_frame_buffer:
            return None
        frame = self.decoded_frame_buffer.pop(target)
        for old_frame in list(self.decoded_frame_buffer.keys()):
            if (old_frame-target)*direction < 0:
                self.decoded_frame_buffer.pop(old_frame, None)
        return target, frame

    def take_decoded_frame_at_or_before(self, target_frame: int, *, direction=1) -> tuple[int, np.ndarray] | None:
        for old_frame in list(self.decoded_frame_buffer):
            if (old_frame-self.current_frame)*direction <= 0:
                self.decoded_frame_buffer.pop(old_frame, None)
        self.drain_decode_queue()
        if not self.decoded_frame_buffer:
            return None
        target = int(target_frame)
        for old_frame in list(self.decoded_frame_buffer.keys()):
            if (old_frame-self.current_frame)*direction <= 0:
                self.decoded_frame_buffer.pop(old_frame, None)
        candidates = [frame_id for frame_id in self.decoded_frame_buffer.keys()
                      if (frame_id-self.current_frame)*direction > 0 and (target-frame_id)*direction >= 0]
        if not candidates:
            return None
        frame_id = max(candidates) if direction > 0 else min(candidates)
        frame = self.decoded_frame_buffer.pop(frame_id)
        for old_frame in list(self.decoded_frame_buffer.keys()):
            if (old_frame-frame_id)*direction < 0:
                self.decoded_frame_buffer.pop(old_frame, None)
        return int(frame_id), frame
