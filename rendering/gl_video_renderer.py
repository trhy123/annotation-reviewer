from __future__ import annotations

import ctypes
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
from PySide6.QtGui import QOpenGLContext
from PySide6.QtOpenGL import (
    QOpenGLBuffer,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLTexture,
    QOpenGLVertexArrayObject,
)

from rendering.gl_overlay_renderer import GlStateGuard


GL_BGR = 0x80E0
GL_COLOR_BUFFER_BIT = 0x00004000
GL_FLOAT = 0x1406
GL_FRAMEBUFFER = 0x8D40
GL_PIXEL_UNPACK_BUFFER = 0x88EC
GL_TEXTURE0 = 0x84C0
GL_TEXTURE_2D = 0x0DE1
GL_TRIANGLES = 0x0004
GL_UNPACK_ALIGNMENT = 0x0CF5
GL_UNPACK_ROW_LENGTH = 0x0CF2
GL_UNPACK_SKIP_PIXELS = 0x0CF4
GL_UNPACK_SKIP_ROWS = 0x0CF3
GL_UNSIGNED_BYTE = 0x1401


VIDEO_VERTEX = """
attribute highp vec2 a_unit;
uniform highp vec4 u_draw_rect;
uniform highp vec2 u_viewport;
uniform highp vec2 u_output_size;
varying highp vec2 v_output;
void main() {
    highp vec2 widget = u_draw_rect.xy + a_unit * u_draw_rect.zw;
    highp vec2 clip = vec2(widget.x / u_viewport.x * 2.0 - 1.0,
                           1.0 - widget.y / u_viewport.y * 2.0);
    gl_Position = vec4(clip, 0.0, 1.0);
    v_output = a_unit * u_output_size;
}
"""


VIDEO_FRAGMENT = """
uniform sampler2D u_video;
uniform sampler2D u_lookup;
uniform bool u_rectify;
uniform highp vec2 u_output_size;
uniform highp vec2 u_source_size;
uniform highp vec3 u_output_to_source_0;
uniform highp vec3 u_output_to_source_1;
uniform highp vec3 u_output_to_source_2;
varying highp vec2 v_output;
void main() {
    highp vec2 xy = v_output;
    if (u_rectify) {
        xy = texture2D(u_lookup, v_output / u_output_size).rg;
        if (!(xy.x >= 0.0 && xy.y >= 0.0 && xy.x < u_output_size.x && xy.y < u_output_size.y)) {
            gl_FragColor = vec4(0.0, 0.0, 0.0, 1.0);
            return;
        }
    }
    highp vec3 output_point = vec3(xy, 1.0);
    highp float denominator = dot(u_output_to_source_2, output_point);
    if (abs(denominator) <= 0.000001) {
        gl_FragColor = vec4(0.0, 0.0, 0.0, 1.0);
        return;
    }
    highp vec2 source = vec2(
        dot(u_output_to_source_0, output_point),
        dot(u_output_to_source_1, output_point)
    ) / denominator;
    if (source.x < 0.0 || source.y < 0.0
            || source.x > u_source_size.x || source.y > u_source_size.y) {
        gl_FragColor = vec4(0.0, 0.0, 0.0, 1.0);
        return;
    }
    gl_FragColor = texture2D(u_video, source / u_source_size);
}
"""


@dataclass(frozen=True, slots=True)
class VideoRenderMetrics:
    upload_bytes: int = 0
    upload_ms: float = 0.0
    draw_ms: float = 0.0


class GlVideoFrameRenderer:
    """Retained BGR video texture with a two-PBO upload ring."""

    def __init__(self, *, use_pbo_upload: bool = True) -> None:
        self.program: QOpenGLShaderProgram | None = None
        self.quad_vbo: QOpenGLBuffer | None = None
        self.vao: QOpenGLVertexArrayObject | None = None
        self.texture: QOpenGLTexture | None = None
        self._lookup_texture = None
        self._lookup = None
        self.pbos: list[QOpenGLBuffer] = []
        self._pbo_index = 0
        self._texture_size = (0, 0)
        self._pending: np.ndarray | None = None
        self._pending_serial = 0
        self._uploaded_serial = -1
        self._lock = threading.RLock()
        self._gl_tex_sub_image_2d: Any | None = None
        self.use_pbo_upload = bool(use_pbo_upload)
        self.last_metrics = VideoRenderMetrics()

    @property
    def has_frame(self) -> bool:
        with self._lock:
            return self._pending is not None

    @property
    def image_size(self) -> tuple[int, int]:
        with self._lock:
            if self._pending is None:
                return self._texture_size
            return int(self._pending.shape[1]), int(self._pending.shape[0])

    def set_frame(self, frame_bgr: np.ndarray) -> None:
        frame = np.asarray(frame_bgr)
        if frame.ndim != 3 or frame.shape[2] != 3 or frame.dtype != np.uint8:
            raise ValueError("OpenGL video upload requires a uint8 HxWx3 BGR frame.")
        if not frame.flags.c_contiguous:
            frame = np.ascontiguousarray(frame)
        with self._lock:
            self._pending = frame
            self._pending_serial += 1

    def clear(self) -> None:
        with self._lock:
            self._pending = None
            self._pending_serial += 1

    def initialize(self) -> None:
        if self.program is not None:
            return
        context = QOpenGLContext.currentContext()
        if context is None or not context.isValid():
            raise RuntimeError("A valid current OpenGL context is required for video rendering.")
        self.program = QOpenGLShaderProgram()
        if not self.program.addShaderFromSourceCode(
            QOpenGLShader.ShaderTypeBit.Vertex,
            VIDEO_VERTEX,
        ):
            raise RuntimeError(f"Video vertex shader failed: {self.program.log()}")
        if not self.program.addShaderFromSourceCode(
            QOpenGLShader.ShaderTypeBit.Fragment,
            VIDEO_FRAGMENT,
        ):
            raise RuntimeError(f"Video fragment shader failed: {self.program.log()}")
        if not self.program.link():
            raise RuntimeError(f"Video shader link failed: {self.program.log()}")
        self.vao = QOpenGLVertexArrayObject()
        if not self.vao.create():
            raise RuntimeError("Could not create the video vertex array.")
        self.quad_vbo = QOpenGLBuffer(QOpenGLBuffer.Type.VertexBuffer)
        if not self.quad_vbo.create():
            raise RuntimeError("Could not create the video quad buffer.")
        vertices = np.asarray(
            ((0.0, 0.0), (1.0, 0.0), (0.0, 1.0),
             (0.0, 1.0), (1.0, 0.0), (1.0, 1.0)),
            dtype=np.float32,
        )
        self.quad_vbo.bind()
        self.quad_vbo.allocate(vertices, int(vertices.nbytes))
        self.quad_vbo.release()
        if self.use_pbo_upload:
            for _ in range(2):
                pbo = QOpenGLBuffer(QOpenGLBuffer.Type.PixelUnpackBuffer)
                if not pbo.create():
                    raise RuntimeError("Could not create a video Pixel Unpack Buffer.")
                self.pbos.append(pbo)
        address = int(context.getProcAddress(b"glTexSubImage2D"))
        if not address:
            raise RuntimeError("OpenGL glTexSubImage2D is unavailable.")
        function_type = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
        self._gl_tex_sub_image_2d = function_type(
            None,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_void_p,
        )(address)

    def release(self) -> None:
        if self._lookup_texture is not None:
            self._lookup_texture.destroy()
            self._lookup_texture = self._lookup = None
        if self.texture is not None:
            self.texture.destroy()
            self.texture = None
        for pbo in self.pbos:
            pbo.destroy()
        self.pbos.clear()
        if self.quad_vbo is not None:
            self.quad_vbo.destroy()
            self.quad_vbo = None
        if self.vao is not None:
            self.vao.destroy()
            self.vao = None
        self.program = None
        self._gl_tex_sub_image_2d = None
        self._texture_size = (0, 0)
        self._uploaded_serial = -1

    def render(
        self,
        *,
        draw_rect: tuple[float, float, float, float],
        viewport: tuple[int, int],
        framebuffer: int,
        source_to_output: np.ndarray | None = None,
        output_size: tuple[int, int] | None = None,
        external_texture: int | None = None,
        external_size: tuple[int, int] | None = None,
        lookup: np.ndarray | None = None,
        collect_metrics: bool = True,
    ) -> VideoRenderMetrics | None:
        self.initialize()
        context = QOpenGLContext.currentContext()
        if context is None:
            raise RuntimeError("OpenGL context disappeared while drawing the video frame.")
        gl = context.extraFunctions()
        guard = GlStateGuard(
            gl,
            viewport=(0, 0, max(1, int(viewport[0])), max(1, int(viewport[1]))),
        )
        previous_lookup_binding = None
        if lookup is not None:
            gl.glActiveTexture(GL_TEXTURE0 + 1)
            previous_lookup_binding = GlStateGuard._scalar(gl.glGetIntegerv(0x8069))
            gl.glActiveTexture(GL_TEXTURE0)
        upload_bytes = 0
        upload_ms = 0.0
        draw_ms = 0.0
        try:
            with self._lock:
                frame = self._pending
                serial = int(self._pending_serial)
            if external_texture is not None:
                width, height = external_size
            elif frame is None:
                return VideoRenderMetrics() if collect_metrics else None
            else:
                height, width = int(frame.shape[0]), int(frame.shape[1])
            output_width, output_height = (
                (width, height)
                if output_size is None
                else (max(1, int(output_size[0])), max(1, int(output_size[1])))
            )
            if source_to_output is None:
                output_to_source = np.eye(3, dtype=np.float32)
            else:
                matrix = np.asarray(source_to_output, dtype=np.float64).reshape(3, 3)
                if not np.isfinite(matrix).all() or abs(float(np.linalg.det(matrix))) <= 1.0e-12:
                    raise ValueError("Video source-to-output matrix is singular or invalid.")
                output_to_source = np.asarray(np.linalg.inv(matrix), dtype=np.float32)
            if external_texture is None and (self.texture is None or self._texture_size != (width, height)):
                if self.texture is not None:
                    self.texture.destroy()
                self.texture = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
                self.texture.setSize(width, height)
                self.texture.setFormat(QOpenGLTexture.TextureFormat.RGB8_UNorm)
                self.texture.allocateStorage(
                    QOpenGLTexture.PixelFormat.BGR,
                    QOpenGLTexture.PixelType.UInt8,
                )
                self.texture.setMinMagFilters(
                    QOpenGLTexture.Filter.Linear,
                    QOpenGLTexture.Filter.Linear,
                )
                self.texture.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
                self._texture_size = (width, height)
                self._uploaded_serial = -1
            if external_texture is None and serial != self._uploaded_serial:
                started = time.perf_counter() if collect_metrics else 0.0
                gl.glPixelStorei(GL_UNPACK_ALIGNMENT, 1)
                gl.glPixelStorei(GL_UNPACK_ROW_LENGTH, 0)
                gl.glPixelStorei(GL_UNPACK_SKIP_ROWS, 0)
                gl.glPixelStorei(GL_UNPACK_SKIP_PIXELS, 0)
                self.texture.bind(0)
                if self.use_pbo_upload:
                    pbo = self.pbos[self._pbo_index % len(self.pbos)]
                    self._pbo_index += 1
                    pbo.bind()
                    pbo.allocate(frame, int(frame.nbytes))
                    upload_pointer = None
                else:
                    # A client pointer is interpreted as a buffer offset if
                    # the shared context has an unpack buffer bound.
                    gl.glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0)
                    upload_pointer = ctypes.c_void_p(int(frame.ctypes.data))
                self._gl_tex_sub_image_2d(
                    GL_TEXTURE_2D,
                    0,
                    0,
                    0,
                    width,
                    height,
                    GL_BGR,
                    GL_UNSIGNED_BYTE,
                    upload_pointer,
                )
                self.texture.release()
                if self.use_pbo_upload:
                    pbo.release()
                self._uploaded_serial = serial
                upload_bytes = int(frame.nbytes)
                if collect_metrics:
                    upload_ms = (time.perf_counter() - started) * 1000.0

            started = time.perf_counter() if collect_metrics else 0.0
            gl.glBindFramebuffer(GL_FRAMEBUFFER, int(framebuffer))
            gl.glViewport(0, 0, max(1, int(viewport[0])), max(1, int(viewport[1])))
            gl.glDisable(0x0BE2)  # GL_BLEND
            gl.glDisable(0x0B71)  # GL_DEPTH_TEST
            gl.glDisable(0x0C11)  # GL_SCISSOR_TEST
            self.program.bind()
            gl.glUniform4f(
                self.program.uniformLocation("u_draw_rect"),
                float(draw_rect[0]),
                float(draw_rect[1]),
                float(draw_rect[2]),
                float(draw_rect[3]),
            )
            gl.glUniform2f(
                self.program.uniformLocation("u_viewport"),
                float(viewport[0]),
                float(viewport[1]),
            )
            gl.glUniform2f(
                self.program.uniformLocation("u_output_size"),
                float(output_width),
                float(output_height),
            )
            gl.glUniform2f(
                self.program.uniformLocation("u_source_size"),
                float(width),
                float(height),
            )
            for row in range(3):
                gl.glUniform3f(
                    self.program.uniformLocation(f"u_output_to_source_{row}"),
                    float(output_to_source[row, 0]),
                    float(output_to_source[row, 1]),
                    float(output_to_source[row, 2]),
                )
            gl.glUniform1i(self.program.uniformLocation("u_video"), 0)
            gl.glUniform1i(self.program.uniformLocation("u_rectify"), int(lookup is not None))
            gl.glUniform1i(self.program.uniformLocation("u_lookup"), 1)
            if lookup is not None:
                if self._lookup is not lookup:
                    if self._lookup_texture is not None:
                        self._lookup_texture.destroy()
                    texture = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
                    texture.setSize(output_width, output_height)
                    texture.setFormat(QOpenGLTexture.TextureFormat.RG32F)
                    texture.allocateStorage(QOpenGLTexture.PixelFormat.RG, QOpenGLTexture.PixelType.Float32)
                    texture.setMinMagFilters(QOpenGLTexture.Filter.Linear, QOpenGLTexture.Filter.Linear)
                    texture.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
                    texture.bind(1)
                    gl.glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0)
                    gl.glPixelStorei(GL_UNPACK_ROW_LENGTH, 0)
                    gl.glPixelStorei(GL_UNPACK_SKIP_ROWS, 0)
                    gl.glPixelStorei(GL_UNPACK_SKIP_PIXELS, 0)
                    self._gl_tex_sub_image_2d(GL_TEXTURE_2D, 0, 0, 0, output_width, output_height,
                                              0x8227, GL_FLOAT, ctypes.c_void_p(lookup.ctypes.data))
                    self._lookup_texture, self._lookup = texture, lookup
                self._lookup_texture.bind(1)
            gl.glActiveTexture(GL_TEXTURE0)
            gl.glBindTexture(GL_TEXTURE_2D, external_texture if external_texture is not None else self.texture.textureId())
            location = self.program.attributeLocation("a_unit")
            # A fresh offscreen context has no caller vertex array. Own the
            # video draw state just like the overlay draw paths.
            self.vao.bind()
            self.quad_vbo.bind()
            self.program.enableAttributeArray(location)
            self.program.setAttributeBuffer(location, GL_FLOAT, 0, 2, 2 * 4)
            gl.glVertexAttribDivisor(location, 0)
            gl.glDrawArrays(GL_TRIANGLES, 0, 6)
            self.program.disableAttributeArray(location)
            self.quad_vbo.release()
            self.vao.release()
            gl.glBindTexture(GL_TEXTURE_2D, 0)
            self.program.release()
            if collect_metrics:
                draw_ms = (time.perf_counter() - started) * 1000.0
        finally:
            if previous_lookup_binding is not None:
                gl.glActiveTexture(GL_TEXTURE0 + 1)
                gl.glBindTexture(GL_TEXTURE_2D, previous_lookup_binding)
            guard.restore()
        if not collect_metrics:
            return None
        self.last_metrics = VideoRenderMetrics(
            upload_bytes=upload_bytes,
            upload_ms=max(0.0, float(upload_ms)),
            draw_ms=max(0.0, float(draw_ms)),
        )
        return self.last_metrics
