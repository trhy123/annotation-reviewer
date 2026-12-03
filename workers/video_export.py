from __future__ import annotations
from PySide6.QtCore import QObject
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from pathlib import Path
from core.reviewer_core import safe_int
from rendering.reviewer_render import export_annotated_video
from rendering.reviewer_render import set_gpu_layer_tensor_cache_limit
from rendering.reviewer_render import set_trail_alpha_bucket_step
from typing import Any
import multiprocessing as mp
import os
import pandas as pd
import queue
import threading
import traceback


def _export_video_process_entry(payload: dict[str, Any], progress_queue: Any, cancel_event: Any) -> None:
    """Run export in an isolated process so CUDA/ffmpeg failures do not kill the GUI."""
    try:
        kwargs = dict(payload.get("kwargs", {}))
        kwargs.pop("_run_in_process", None)
        alpha_bucket_step = kwargs.pop("_trail_alpha_bucket_step", None)
        if alpha_bucket_step is not None:
            set_trail_alpha_bucket_step(alpha_bucket_step)
            os.environ["ANNOTATION_REVIEWER_TRAIL_ALPHA_BUCKET_STEP"] = str(max(1, min(64, safe_int(alpha_bucket_step, 16) or 16)))
        color_bucket_step = kwargs.pop("_trail_color_bucket_step", None)
        if color_bucket_step is not None:
            os.environ["ANNOTATION_REVIEWER_TRAIL_COLOR_BUCKET_STEP"] = str(max(1, min(64, safe_int(color_bucket_step, 16) or 16)))
        layer_cache_limit = kwargs.pop("_gpu_layer_cache_limit", None)
        if layer_cache_limit is not None:
            set_gpu_layer_tensor_cache_limit(layer_cache_limit)
            os.environ["ANNOTATION_REVIEWER_GPU_LAYER_CACHE_LIMIT"] = str(max(0, min(512, safe_int(layer_cache_limit, 32) or 0)))

        def callback(frame: int, total: int) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Export canceled by user.")
            progress_queue.put(("progress", int(frame), int(total)))

        kwargs["warning_callback"] = lambda message: progress_queue.put(("warning", str(message)))
        kwargs["progress_callback"] = callback
        export_annotated_video(
            payload["video_path"],
            payload["df"],
            dict(payload.get("video_info", {})),
            Path(payload["output_path"]),
            **kwargs,
        )
        progress_queue.put(("finished", str(payload["output_path"])))
    except BaseException as exc:
        progress_queue.put(("failed", f"{exc}\n\n{traceback.format_exc()}"))


class VideoExportWorker(QObject):
    warning = Signal(str)
    progress = Signal(int, int)
    finished = Signal(str)
    failed = Signal(str)

    def __init__(
        self,
        video_path: Path | None,
        df: pd.DataFrame,
        video_info: dict[str, Any],
        output_path: Path,
        kwargs: dict[str, Any],
    ):
        super().__init__()
        self.video_path = Path(video_path) if video_path is not None else None
        self.df = df.copy()
        self.video_info = dict(video_info)
        self.output_path = Path(output_path)
        self.kwargs = dict(kwargs)
        self.cancel_event = threading.Event()
        self.process_cancel_event: Any | None = None
        self.export_process: Any | None = None

    @Slot()
    def cancel(self) -> None:
        self.cancel_event.set()
        try:
            if self.process_cancel_event is not None:
                self.process_cancel_event.set()
        except Exception:
            pass

    def _run_in_current_process(self, kwargs: dict[str, Any]) -> None:
        alpha_bucket_step = kwargs.pop("_trail_alpha_bucket_step", None)
        if alpha_bucket_step is not None:
            set_trail_alpha_bucket_step(alpha_bucket_step)
            os.environ["ANNOTATION_REVIEWER_TRAIL_ALPHA_BUCKET_STEP"] = str(max(1, min(64, safe_int(alpha_bucket_step, 16) or 16)))
        color_bucket_step = kwargs.pop("_trail_color_bucket_step", None)
        if color_bucket_step is not None:
            os.environ["ANNOTATION_REVIEWER_TRAIL_COLOR_BUCKET_STEP"] = str(max(1, min(64, safe_int(color_bucket_step, 16) or 16)))
        layer_cache_limit = kwargs.pop("_gpu_layer_cache_limit", None)
        if layer_cache_limit is not None:
            set_gpu_layer_tensor_cache_limit(layer_cache_limit)
            os.environ["ANNOTATION_REVIEWER_GPU_LAYER_CACHE_LIMIT"] = str(max(0, min(512, safe_int(layer_cache_limit, 32) or 0)))

        def callback(frame: int, total: int) -> None:
            if self.cancel_event.is_set():
                raise RuntimeError("Export canceled by user.")
            self.progress.emit(int(frame), int(total))

        kwargs["warning_callback"] = self.warning.emit
        kwargs["progress_callback"] = callback
        export_annotated_video(
            self.video_path,
            self.df,
            self.video_info,
            self.output_path,
            **kwargs,
        )

    def _run_in_export_process(self, kwargs: dict[str, Any]) -> None:
        ctx = mp.get_context("spawn")
        progress_queue = ctx.Queue()
        cancel_event = ctx.Event()
        self.process_cancel_event = cancel_event
        payload = {
            "video_path": str(self.video_path) if self.video_path is not None else None,
            "df": self.df,
            "video_info": self.video_info,
            "output_path": str(self.output_path),
            "kwargs": kwargs,
        }
        process = ctx.Process(
            target=_export_video_process_entry,
            args=(payload, progress_queue, cancel_event),
            name="annotation-video-export",
            daemon=False,
        )
        self.export_process = process
        process.start()
        terminal: tuple[Any, ...] | None = None
        while terminal is None:
            if self.cancel_event.is_set():
                cancel_event.set()
            try:
                message = progress_queue.get(timeout=0.05)
            except queue.Empty:
                message = None
            except Exception:
                message = None
            if message:
                kind = str(message[0])
                if kind == "progress" and len(message) >= 3:
                    self.progress.emit(int(message[1]), int(message[2]))
                elif kind == "warning":
                    self.warning.emit(str(message[1]))
                elif kind in {"finished", "failed"}:
                    terminal = tuple(message)
                    break
            if not process.is_alive():
                # Drain any final message emitted immediately before process exit.
                while True:
                    try:
                        message = progress_queue.get_nowait()
                    except Exception:
                        break
                    if message:
                        kind = str(message[0])
                        if kind == "progress" and len(message) >= 3:
                            self.progress.emit(int(message[1]), int(message[2]))
                        elif kind == "warning":
                            self.warning.emit(str(message[1]))
                        elif kind in {"finished", "failed"}:
                            terminal = tuple(message)
                if terminal is None:
                    code = process.exitcode
                    if self.cancel_event.is_set():
                        raise RuntimeError("Export canceled by user.")
                    raise RuntimeError(f"Export process exited without a result. exitcode={code}")
        process.join(timeout=2.0)
        if process.is_alive():
            process.terminate()
            process.join(timeout=2.0)
        if terminal[0] == "finished":
            return
        raise RuntimeError(str(terminal[1] if len(terminal) > 1 else "Export failed."))

    @Slot()
    def run(self) -> None:
        try:
            kwargs = dict(self.kwargs)
            run_in_process = bool(kwargs.pop("_run_in_process", True))
            if run_in_process:
                self._run_in_export_process(kwargs)
            else:
                self._run_in_current_process(kwargs)
            self.finished.emit(str(self.output_path))
        except Exception as exc:
            try:
                if self.export_process is not None and self.export_process.is_alive():
                    self.export_process.terminate()
                    self.export_process.join(timeout=2.0)
            except Exception:
                pass
            self.failed.emit(str(exc))
