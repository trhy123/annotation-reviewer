from __future__ import annotations

import ctypes
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

import numpy as np
from PySide6.QtGui import (
    QGuiApplication,
    QOffscreenSurface,
    QOpenGLContext,
    QSurfaceFormat,
)
from PySide6.QtOpenGL import QOpenGLBuffer, QOpenGLFramebufferObject

from rendering.gl_overlay_renderer import GlOverlayRenderer, RenderMetrics
from rendering.gl_video_renderer import GlVideoFrameRenderer, VideoRenderMetrics
from rendering.overlay_data_store import FrameOverlayPacket


GL_BGR = 0x80E0
GL_COLOR_BUFFER_BIT = 0x00004000
GL_FRAMEBUFFER = 0x8D40
GL_PACK_ALIGNMENT = 0x0D05
GL_PACK_ROW_LENGTH = 0x0D02
GL_PACK_SKIP_ROWS = 0x0D04
GL_PACK_SKIP_PIXELS = 0x0D03
GL_UNSIGNED_BYTE = 0x1401


def _gl_function(
    context: QOpenGLContext,
    name: bytes,
    restype: Any,
    *argtypes: Any,
) -> Any:
    address = int(context.getProcAddress(name))
    if not address:
        raise RuntimeError(f"OpenGL function is unavailable: {name.decode()}")
    function_type = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
    return function_type(restype, *argtypes)(address)


@dataclass(frozen=True, slots=True)
class OffscreenRenderMetrics:
    video: VideoRenderMetrics
    overlay: RenderMetrics
    output_bytes: int


@dataclass(frozen=True, slots=True)
class OffscreenFrameRequest:
    frame_id: int
    frame_bgr: np.ndarray
    packet: FrameOverlayPacket
    source_to_output: np.ndarray | None = None


class OffscreenGlCompositor:
    """Persistent offscreen OpenGL video + overlay compositor.

    One context owns both retained renderers. Batch readback uses two pixel-pack
    buffers so frame N can be copied while frame N+1 is rendered.
    """

    def __init__(self, output_size: tuple[int, int]):
        self.output_size = (
            max(1, int(output_size[0])),
            max(1, int(output_size[1])),
        )
        self.context: QOpenGLContext | None = None
        self.surface: QOffscreenSurface | None = None
        self.framebuffer: QOpenGLFramebufferObject | None = None
        self.video_renderer: GlVideoFrameRenderer | None = None
        self.overlay_renderer: GlOverlayRenderer | None = None
        self.pack_buffers: list[QOpenGLBuffer] = []
        self._closed = False
        self._read_pixels: Any = None
        self.last_metrics: dict[int, OffscreenRenderMetrics] = {}
        self._pack_capacities: list[int] = []
        self._owns_app = QGuiApplication.instance() is None
        self._app = QGuiApplication.instance() or QGuiApplication([])
        try:
            surface_format = QSurfaceFormat()
            surface_format.setRenderableType(QSurfaceFormat.RenderableType.OpenGL)
            surface_format.setVersion(3, 3)
            surface_format.setProfile(
                QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile
            )
            self.context = QOpenGLContext()
            self.context.setFormat(surface_format)
            if not self.context.create():
                raise RuntimeError("Could not create the offscreen OpenGL export context.")
            self.surface = QOffscreenSurface()
            self.surface.setFormat(self.context.format())
            self.surface.create()
            if not self.surface.isValid() or not self.context.makeCurrent(self.surface):
                raise RuntimeError("Could not activate the offscreen OpenGL export context.")
            self.framebuffer = QOpenGLFramebufferObject(*self.output_size)
            if not self.framebuffer.isValid():
                raise RuntimeError(
                    f"Could not create the {self.output_size[0]}x{self.output_size[1]} "
                    "OpenGL export framebuffer."
                )
            # Export shares the context with a pixel-pack readback ring. Use a
            # direct upload for the source video so pack/unpack PBO state can
            # never leave the background texture empty on Windows drivers.
            self.video_renderer = GlVideoFrameRenderer(use_pbo_upload=False)
            self.overlay_renderer = GlOverlayRenderer()
            for _ in range(2):
                buffer = QOpenGLBuffer(QOpenGLBuffer.Type.PixelPackBuffer)
                if not buffer.create():
                    raise RuntimeError("Could not create an export Pixel Pack Buffer.")
                self.pack_buffers.append(buffer)
                self._pack_capacities.append(0)
            self._read_pixels = _gl_function(
                self.context,
                b"glReadPixels",
                None,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_void_p,
            )
        except Exception:
            self.close()
            raise

    def _make_current(self) -> None:
        if self._closed or self.context is None or self.surface is None:
            raise RuntimeError("The offscreen OpenGL export compositor is closed.")
        if not self.context.makeCurrent(self.surface):
            raise RuntimeError("The offscreen OpenGL export context became unavailable.")

    def _draw(self, request: OffscreenFrameRequest) -> OffscreenRenderMetrics:
        self._make_current()
        if (
            self.context is None
            or self.framebuffer is None
            or self.video_renderer is None
            or self.overlay_renderer is None
        ):
            raise RuntimeError("The offscreen OpenGL export compositor is incomplete.")
        width, height = self.output_size
        gl = self.context.extraFunctions()
        gl.glBindFramebuffer(GL_FRAMEBUFFER, int(self.framebuffer.handle()))
        gl.glViewport(0, 0, width, height)
        gl.glClearColor(0.0, 0.0, 0.0, 1.0)
        gl.glClear(GL_COLOR_BUFFER_BIT)
        self.video_renderer.set_frame(request.frame_bgr)
        video_metrics = self.video_renderer.render(
            draw_rect=(0.0, 0.0, float(width), float(height)),
            viewport=self.output_size,
            framebuffer=int(self.framebuffer.handle()),
            source_to_output=request.source_to_output,
            output_size=self.output_size,
        )
        self.overlay_renderer.set_packet(request.packet)
        overlay_metrics = self.overlay_renderer.render(
            draw_rect=(0.0, 0.0, float(width), float(height)),
            viewport=self.output_size,
            framebuffer=int(self.framebuffer.handle()),
            source_to_output=request.source_to_output,
            output_size=self.output_size,
            pixel_ratio=1.0,
        )
        metrics = OffscreenRenderMetrics(
            video=video_metrics,
            overlay=overlay_metrics,
            output_bytes=int(width * height * 3),
        )
        self.last_metrics[int(request.frame_id)] = metrics
        return metrics

    def _issue_readback(self, buffer_index: int) -> None:
        width, height = self.output_size
        byte_count = int(width * height * 3)
        buffer = self.pack_buffers[int(buffer_index)]
        buffer.bind()
        if self._pack_capacities[int(buffer_index)] != byte_count:
            buffer.allocate(byte_count)
        if self.context is None or self.framebuffer is None or self._read_pixels is None:
            buffer.release()
            raise RuntimeError("The OpenGL readback resources are unavailable.")
        gl = self.context.extraFunctions()
        gl.glPixelStorei(GL_PACK_ALIGNMENT, 1)
        gl.glPixelStorei(GL_PACK_ROW_LENGTH, 0)
        gl.glPixelStorei(GL_PACK_SKIP_ROWS, 0)
        gl.glPixelStorei(GL_PACK_SKIP_PIXELS, 0)
        gl.glBindFramebuffer(GL_FRAMEBUFFER, int(self.framebuffer.handle()))
        self._read_pixels(
            0,
            0,
            width,
            height,
            GL_BGR,
            GL_UNSIGNED_BYTE,
            None,
        )
        buffer.release()
        self._pack_capacities[int(buffer_index)] = byte_count

    def _collect_readback(self, buffer_index: int) -> np.ndarray:
        width, height = self.output_size
        byte_count = int(width * height * 3)
        buffer = self.pack_buffers[int(buffer_index)]
        bottom_up = np.empty((height, width, 3), dtype=np.uint8)
        buffer.bind()
        try:
            success = buffer.read(0, bottom_up, byte_count)
        finally:
            buffer.release()
        if not success:
            raise RuntimeError(
                f"OpenGL export could not read {byte_count} bytes from the Pixel Pack Buffer."
            )
        return np.ascontiguousarray(bottom_up[::-1])

    def render_batch(
        self,
        requests: Sequence[OffscreenFrameRequest] | Iterable[OffscreenFrameRequest],
    ) -> list[tuple[int, np.ndarray]]:
        request_list = list(requests)
        if not request_list:
            return []
        pending: list[tuple[int, int, int]] = []
        completed: list[tuple[int, int, np.ndarray]] = []
        for sequence, request in enumerate(request_list):
            buffer_index = sequence % len(self.pack_buffers)
            for pending_index, (old_sequence, old_frame_id, old_buffer) in enumerate(
                tuple(pending)
            ):
                if old_buffer == buffer_index:
                    completed.append(
                        (
                            old_sequence,
                            old_frame_id,
                            self._collect_readback(old_buffer),
                        )
                    )
                    pending.pop(pending_index)
                    break
            self._draw(request)
            self._issue_readback(buffer_index)
            pending.append((sequence, int(request.frame_id), buffer_index))
        for sequence, frame_id, buffer_index in pending:
            completed.append(
                (sequence, frame_id, self._collect_readback(buffer_index))
            )
        completed.sort(key=lambda item: item[0])
        return [(frame_id, frame) for _, frame_id, frame in completed]

    def render(
        self,
        request: OffscreenFrameRequest,
    ) -> tuple[np.ndarray, OffscreenRenderMetrics]:
        result = self.render_batch((request,))
        return result[0][1], self.last_metrics[int(request.frame_id)]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        context = self.context
        surface = self.surface
        try:
            current = bool(
                context is not None
                and surface is not None
                and context.makeCurrent(surface)
            )
            if current:
                if self.overlay_renderer is not None:
                    self.overlay_renderer.destroy()
                if self.video_renderer is not None:
                    self.video_renderer.release()
                for buffer in self.pack_buffers:
                    buffer.destroy()
        finally:
            self.pack_buffers.clear()
            self._pack_capacities.clear()
            self.overlay_renderer = None
            self.video_renderer = None
            self.framebuffer = None
            self._read_pixels = None
            if context is not None:
                context.doneCurrent()
            if surface is not None:
                surface.destroy()
            self.surface = None
            self.context = None

    def __enter__(self) -> "OffscreenGlCompositor":
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self.close()
