from __future__ import annotations

"""Compatibility shim for the removed GUI CUDA raster compositor.

The distributable GUI uses retained OpenGL for accelerated preview/export and
Qt/OpenCV CPU rendering as the reliable fallback. PyTorch is intentionally
isolated in the external InferenceWorker bundle.
"""

from typing import Any
import numpy as np


class GpuOverlayEngine:
    def __init__(self, *, device: str = "cuda:0") -> None:
        self.device_name = device

    @staticmethod
    def available() -> tuple[bool, str]:
        return False, "Legacy GUI CUDA raster compositor is not included; use OpenGL or CPU."

    @staticmethod
    def _removed(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Legacy GUI CUDA raster compositor is not included; use OpenGL or CPU.")

    draw_vector_trails_on_frame = _removed
    draw_vector_trails_on_frames = _removed
    draw_primitives_on_frame = _removed
    draw_primitives_on_frames = _removed
    warp_perspective_frames = _removed


_GLOBAL_ENGINE: GpuOverlayEngine | None = None


def global_gpu_overlay_engine() -> GpuOverlayEngine:
    global _GLOBAL_ENGINE
    if _GLOBAL_ENGINE is None:
        _GLOBAL_ENGINE = GpuOverlayEngine()
    return _GLOBAL_ENGINE
