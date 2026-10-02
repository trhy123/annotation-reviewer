from __future__ import annotations

import heapq
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from PySide6.QtCore import QObject, Signal

from rendering.overlay_data_store import FrameOverlayPacket


def automatic_packet_workers(cpu_count: int | None = None) -> int:
    # Packet construction is dominated by Python object/text packing plus a
    # shared LRU. Real-bout profiling showed 2-4 threads were slower than one
    # worker because of GIL and cache-lock contention. Keep it off the GUI
    # thread, but serialize this stage unless the user explicitly overrides it.
    _ = cpu_count or os.cpu_count()
    return 1


@dataclass(order=True, slots=True)
class _QueuedRequest:
    priority: int
    serial: int
    generation: int = field(compare=False)
    frame_id: int = field(compare=False)
    build: Callable[[], FrameOverlayPacket] = field(compare=False)
    requested_at: float = field(default=0.0, compare=False)


class OverlayScheduler(QObject):
    """Priority scheduler with generation-based cancellation.

    Packet construction runs outside the GUI thread. Only the Qt signals cross
    back into the widget thread.
    """

    packetReady = Signal(object)
    packetFailed = Signal(int, int, str)
    metricsReady = Signal(dict)

    def __init__(self, workers: int = 0, parent: QObject | None = None):
        super().__init__(parent)
        self.workers = automatic_packet_workers() if int(workers) <= 0 else max(1, int(workers))
        self._executor = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="overlay-packet")
        self._condition = threading.Condition()
        self._queue: list[_QueuedRequest] = []
        self._generation = 0
        self._serial = 0
        self._closed = False
        self._inflight: dict[Future[FrameOverlayPacket], _QueuedRequest] = {}
        self._completed_frames: dict[int, set[int]] = {}
        self._dispatcher = threading.Thread(target=self._dispatch_loop, name="overlay-dispatch", daemon=True)
        self._dispatcher.start()
        self._metrics_lock = threading.Lock()
        self._built = 0
        self._stale = 0
        self._failed = 0
        self._submitted = 0
        self._duplicates = 0
        self._max_pending = 0
        self._queue_wait_ms = 0.0
        self._build_ms = 0.0
        self._metrics_enabled = False

    @property
    def generation(self) -> int:
        with self._condition:
            return int(self._generation)

    def set_metrics_enabled(self, enabled: bool, *, reset: bool = True) -> None:
        with self._metrics_lock:
            self._metrics_enabled = bool(enabled)
            if reset:
                self._submitted = 0
                self._built = 0
                self._stale = 0
                self._failed = 0
                self._duplicates = 0
                self._max_pending = 0
                self._queue_wait_ms = 0.0
                self._build_ms = 0.0

    def next_generation(self, *, discard_pending: bool = True) -> int:
        with self._condition:
            self._generation += 1
            if discard_pending:
                self._stale += len(self._queue)
                self._queue.clear()
            self._completed_frames = {
                int(self._generation): self._completed_frames.get(
                    int(self._generation), set()
                )
            }
            self._condition.notify_all()
            return int(self._generation)

    def generation_progress(self, generation: int) -> tuple[set[int], int]:
        """Return completed frame IDs and pending work for one generation."""
        generation_i = int(generation)
        with self._condition:
            completed = set(self._completed_frames.get(generation_i, set()))
            pending = sum(
                1 for request in self._queue
                if int(request.generation) == generation_i
            ) + sum(
                1 for request in self._inflight.values()
                if int(request.generation) == generation_i
            )
        return completed, int(pending)

    def generation_known_frames(self, generation: int) -> set[int]:
        """Return completed, queued, and in-flight frame IDs for a generation."""
        generation_i = int(generation)
        with self._condition:
            known = set(self._completed_frames.get(generation_i, set()))
            known.update(
                int(request.frame_id)
                for request in self._queue
                if int(request.generation) == generation_i
            )
            known.update(
                int(request.frame_id)
                for request in self._inflight.values()
                if int(request.generation) == generation_i
            )
        return known

    def request(
        self,
        frame_id: int,
        build: Callable[[], FrameOverlayPacket],
        *,
        generation: int | None = None,
        current: bool = False,
    ) -> int:
        with self._condition:
            if self._closed:
                raise RuntimeError("Overlay scheduler is closed.")
            generation_value = int(self._generation if generation is None else generation)
            for queued in self._queue:
                if (
                    int(queued.generation) == generation_value
                    and int(queued.frame_id) == int(frame_id)
                ):
                    if current and queued.priority != 0:
                        queued.priority = 0
                        heapq.heapify(self._queue)
                        self._condition.notify()
                    with self._metrics_lock:
                        self._duplicates += 1
                    return int(queued.serial)
            for running in self._inflight.values():
                if (
                    int(running.generation) == generation_value
                    and int(running.frame_id) == int(frame_id)
                ):
                    with self._metrics_lock:
                        self._duplicates += 1
                    return int(running.serial)
            self._serial += 1
            request = _QueuedRequest(
                priority=0 if current else 100,
                serial=self._serial,
                generation=generation_value,
                frame_id=int(frame_id),
                build=build,
                requested_at=time.perf_counter() if self._metrics_enabled else 0.0,
            )
            heapq.heappush(self._queue, request)
            with self._metrics_lock:
                self._submitted += 1
                self._max_pending = max(self._max_pending, len(self._queue))
            self._condition.notify()
            return int(request.serial)

    def prefetch(
        self,
        frame_ids: list[int],
        factory: Callable[[int, int], Callable[[], FrameOverlayPacket]],
        *,
        generation: int | None = None,
    ) -> None:
        generation_value = self.generation if generation is None else int(generation)
        for distance, frame_id in enumerate(frame_ids, start=1):
            with self._condition:
                if self._closed:
                    return
                duplicate = any(
                    int(request.generation) == generation_value
                    and int(request.frame_id) == int(frame_id)
                    for request in self._queue
                ) or any(
                    int(request.generation) == generation_value
                    and int(request.frame_id) == int(frame_id)
                    for request in self._inflight.values()
                )
                if duplicate:
                    with self._metrics_lock:
                        self._duplicates += 1
                    continue
                self._serial += 1
                heapq.heappush(
                    self._queue,
                    _QueuedRequest(
                        priority=100 + distance,
                        serial=self._serial,
                        generation=generation_value,
                        frame_id=int(frame_id),
                        build=factory(int(frame_id), generation_value),
                        requested_at=time.perf_counter() if self._metrics_enabled else 0.0,
                    ),
                )
                with self._metrics_lock:
                    self._submitted += 1
                    self._max_pending = max(self._max_pending, len(self._queue))
                self._condition.notify()

    def clear_prefetch(self) -> None:
        with self._condition:
            current = [request for request in self._queue if request.priority == 0]
            self._stale += len(self._queue) - len(current)
            self._queue = current
            heapq.heapify(self._queue)
            self._condition.notify_all()

    def metrics(self, *, reset: bool = False) -> dict[str, float | int]:
        with self._condition:
            pending = len(self._queue)
            inflight = len(self._inflight)
            generation = int(self._generation)
        with self._metrics_lock:
            result = {
                "packet_submitted": int(self._submitted),
                "packet_built": int(self._built),
                "packet_stale": int(self._stale),
                "packet_failed": int(self._failed),
                "packet_duplicates": int(self._duplicates),
                "packet_max_pending": int(self._max_pending),
                "packet_queue_wait_ms": float(self._queue_wait_ms),
                "packet_build_ms": float(self._build_ms),
                "packet_workers": int(self.workers),
                "packet_pending": int(pending),
                "packet_inflight": int(inflight),
                "packet_generation": generation,
            }
            if reset:
                self._submitted = 0
                self._built = 0
                self._stale = 0
                self._failed = 0
                self._duplicates = 0
                self._max_pending = 0
                self._queue_wait_ms = 0.0
                self._build_ms = 0.0
            return result

    def close(self, *, wait: bool = False) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._queue.clear()
            self._condition.notify_all()
        self._executor.shutdown(wait=bool(wait), cancel_futures=True)

    def _dispatch_loop(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._closed:
                    self._condition.wait()
                if self._closed:
                    return
                if len(self._inflight) >= self.workers:
                    self._condition.wait(timeout=0.002)
                    continue
                request = heapq.heappop(self._queue)
                generation = self._generation
            if request.generation != generation:
                with self._metrics_lock:
                    self._stale += 1
                continue
            def run(req: _QueuedRequest = request) -> FrameOverlayPacket:
                with self._metrics_lock:
                    collect_metrics = bool(self._metrics_enabled)
                build_start = time.perf_counter() if collect_metrics else 0.0
                packet = req.build()
                if collect_metrics:
                    build_end = time.perf_counter()
                    with self._metrics_lock:
                        if self._metrics_enabled:
                            if req.requested_at > 0.0:
                                self._queue_wait_ms += (
                                    build_start - req.requested_at
                                ) * 1000.0
                            self._build_ms += (build_end - build_start) * 1000.0
                return packet

            future = self._executor.submit(run)
            with self._condition:
                self._inflight[future] = request
            future.add_done_callback(self._done)

    def _done(self, future: Future[FrameOverlayPacket]) -> None:
        with self._condition:
            request = self._inflight.pop(future, None)
            current_generation = self._generation
            self._condition.notify_all()
        if request is None:
            return
        try:
            packet = future.result()
        except Exception as exc:
            with self._metrics_lock:
                self._failed += 1
            self.packetFailed.emit(int(request.frame_id), int(request.generation), str(exc))
            return
        if request.generation != current_generation or int(packet.generation) != current_generation:
            with self._metrics_lock:
                self._stale += 1
            return
        with self._condition:
            self._completed_frames.setdefault(int(current_generation), set()).add(
                int(request.frame_id)
            )
        with self._metrics_lock:
            self._built += 1
        self.packetReady.emit(packet)
        with self._metrics_lock:
            metrics_enabled = bool(self._metrics_enabled)
        if metrics_enabled:
            self.metricsReady.emit(self.metrics(reset=False))
