from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QPoint
from PySide6.QtCore import QPointF
from PySide6.QtCore import QRectF
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from PySide6.QtGui import QColor
from PySide6.QtGui import QFont
from PySide6.QtGui import QFontMetricsF
from PySide6.QtGui import QImage
from PySide6.QtGui import QOpenGLContext
from PySide6.QtGui import QPainter
from PySide6.QtGui import QPen
from PySide6.QtGui import QPolygon
from PySide6.QtGui import QPolygonF
from PySide6.QtOpenGL import QOpenGLFramebufferObject
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QWidget
from rendering.gl_overlay_renderer import GlOverlayRenderer, axis_label_offset
from rendering.gl_video_renderer import GlVideoFrameRenderer
from rendering.overlay_data_store import FrameOverlayPacket
from rendering.overlay_data_store import TextInstance
from core.reviewer_core import display_track_id
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from rendering.reviewer_render import track_color
from rendering.class_counts import count_classes
from rendering.trail_styles import wave_points
from core.scale_calibration import axis_offset_cm
from core.scale_calibration import axis_pixel_for_offset_cm
from core.scale_calibration import calibration_local_scale
from core.scale_calibration import calibration_mean_scale
from core.scale_calibration import calibration_to_json_value
from core.scale_calibration import compact_json as compact_scale_json
from core.scale_calibration import normalize_calibration
from collections import OrderedDict
from typing import Any
import math
import numpy as np
import time
from app.config import SELECTED_BOX_FILL_ALPHA
from media.mpv import LibMpvOpenGLRenderer
from rendering.frame_state import CompositeFrameState


class ZoomVideoCanvas(QOpenGLWidget):
    mouseVideoMoved = Signal(int, int)
    mouseVideoClicked = Signal(int, int, bool, bool)
    mouseVideoDoubleClicked = Signal(int, int)
    mouseVideoRightClicked = Signal(int, int, bool, bool)
    confirmRequested = Signal()
    wheelFrame = Signal(int)
    boxDrawn = Signal(dict)
    boxDrawRejected = Signal()
    boxAdjusted = Signal(dict)
    cameraAnchorSelected = Signal(int)
    cameraAnchorDragStarted = Signal(int)
    cameraAnchorMoved = Signal(int, float, float)
    cameraAnchorDragFinished = Signal(int, float, float)
    scalePointDragStarted = Signal(int, int, float, float)
    scalePointDragged = Signal(int, int, float, float)
    scalePointDragFinished = Signal(int, int, float, float)
    viewChanged = Signal()
    mpvFrameReady = Signal()
    mpvFrameStaged = Signal(int, int)
    glOverlayFailed = Signal(str)
    glOverlayMetrics = Signal(object)
    glVideoFailed = Signal(str)
    glVideoMetrics = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumSize(720, 420)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAutoFillBackground(False)
        self.mpv_ready_serial = 0
        self.defer_mpv_repaint = False
        self.mpvFrameReady.connect(self.handle_mpv_frame_ready)
        self.mpv_gl_renderer: LibMpvOpenGLRenderer | None = None
        self.mpv_gl_last_error = ""
        # Exact paused navigation renders into a retained staging FBO before
        # publishing it. Correct-speed playback uses a lighter direct path and
        # copies its video-only result here for the next paused operation.
        self._mpv_committed_fbo: QOpenGLFramebufferObject | None = None
        self._mpv_staging_fbo: QOpenGLFramebufferObject | None = None
        self._mpv_fbo_size = (0, 0)
        self.mpv_stage_requested = False
        self.mpv_stage_auto_promote = False
        self.mpv_stage_token = 0
        self.mpv_stage_render_token = 0
        self.mpv_stage_render_serial = 0
        self.mpv_stage_time_pos = float("nan")
        self.mpv_stage_estimated_frame: int | None = None
        self.mpv_committed_token = 0
        self.mpv_committed_serial = 0
        self.mpv_fbo_failed = False
        # Correct-speed playback renders libmpv directly into the widget FBO.
        # Paused seeks and no-drop stepping continue to use the retained
        # staging/committed pair so an incomplete target can never leak out.
        self.mpv_direct_render = False
        self.mpv_direct_render_once = False
        self._image: QImage | None = None
        self.native_video_mode = False
        self.zoom = 1.0
        self.pan = QPoint(0, 0)
        self._base_rect = QRectF()
        self._draw_rect = QRectF()
        self._rects_key = None
        self._middle_drag = False
        self._last_mouse = QPoint()
        self.draw_mode = False
        self.allow_outside_click = False
        self.hive_point: tuple[float, float] | None = None
        self.axis_origin_point: tuple[float, float] | None = None
        self.axis_preview_point: tuple[float, float] | None = None
        self.axis_origin_label = "origin"
        self.overlay_items: list[dict[str, Any]] = []
        self.overlay_class_counts: dict[str, int] | None = None
        self.overlay_selected_uids: set[str] = set()
        self.overlay_trails: list[dict[str, Any]] = []
        self.overlay_manual_points: list[dict[str, Any]] = []
        self.overlay_camera_motion: dict[str, Any] = {}
        self.overlay_camera_marker: dict[str, Any] | None = None
        self.overlay_camera_markers: list[dict[str, Any]] = []
        self.overlay_show_camera_marker = True
        self.selection_arrow_target: tuple[float, float] | None = None
        self.selection_arrow_started_at = 0.0
        self.selection_arrow_visible_since: float | None = None
        self.selection_arrow_last_target: tuple[float, float] | None = None
        self.selection_arrow_always = False
        self.overlay_show_ids = True
        self.overlay_show_confidence = False
        self.overlay_box_thickness = 1
        self.overlay_marker_mode = "box"
        self.overlay_point_size = 7
        self.overlay_point_fill = True
        self.overlay_point_fill_use_id = True
        self.overlay_point_fill_color = QColor(255, 255, 0)
        self.overlay_point_fill_alpha = 140
        self.overlay_id_font_size = 12
        self.overlay_id_font_weight = 500
        self.overlay_id_outline_width = 1
        self.overlay_id_outline_color = QColor(0, 0, 0)
        self.overlay_id_colors: dict[int, tuple[int, int, int]] = {}
        self.overlay_frame_id = 1
        self.overlay_total_frames = 1
        self.overlay_video_info: dict[str, Any] = {}
        self.overlay_show_axes = False
        self.overlay_axis_width = 2
        self.overlay_axis_color = QColor(255, 255, 255)
        self.overlay_axis_alpha = 220
        self.overlay_axis_outline_width = 1
        self.overlay_axis_tick_len = 8
        self.overlay_axis_tick_min_spacing = 55
        self.overlay_axis_label_font_size = 11
        self.overlay_axis_label_color = QColor(255, 255, 255)
        self.overlay_axis_label_outline_width = 1
        self.scale_bar_overlay: list[dict[str, Any]] = []
        self.scale_bar_overlay_visible = False
        self.scale_angle_overlay: list[dict[str, Any]] = []
        self.metric_grid_overlay: list[list[list[float]]] = []
        self.metric_grid_overlay_visible = False
        self.metric_grid_style: dict[str, Any] = {}
        self.overlay_geometry_rasterized = False
        self._vector_box_cache = None
        self.last_painted_frame = None
        self.overlay_display_enabled = True
        self._outlined_text_cache = OrderedDict()
        self._outlined_text_cache_bytes = 0
        self.pending_box: dict[str, float] | None = None
        self.pending_box_color = QColor(255, 230, 0)
        self.pending_box_handles = False
        self.pending_box_resize_mode = "xywh"
        self._active_handle: str | None = None
        self.camera_anchor_edit_enabled = False
        self.selected_camera_anchor_index: int | None = None
        self.camera_anchor_select_locked = False
        self._active_camera_anchor_index: int | None = None
        self._active_camera_anchor_position: tuple[float, float] | None = None
        self.scale_bar_edit_enabled = False
        self._active_scale_point: tuple[int, int] | None = None
        self._active_scale_point_position: tuple[float, float] | None = None
        self.video_to_display_matrix: np.ndarray | None = None
        self.display_to_video_matrix: np.ndarray | None = None
        self.overlay_gpu_enabled = False
        self.gl_overlay_renderer = GlOverlayRenderer()
        self.gl_tracking_renderer = GlOverlayRenderer()
        self.gl_static_overlay_renderer = GlOverlayRenderer()
        self.gl_video_renderer = GlVideoFrameRenderer()
        self.gl_video_enabled = False
        self.gl_video_last_error = ""
        self.gl_video_source_to_output: np.ndarray | None = None
        self.gl_video_output_size: tuple[int, int] | None = None
        self.exact_paused_video_active = False
        self.gl_overlay_packet: FrameOverlayPacket | None = None
        self.gl_overlay_expected_frame: int | None = None
        self.gl_overlay_enabled = False
        self.gl_overlay_draw_geometry = True
        self.gl_overlay_draw_trails = True
        self.gl_overlay_draw_text = True
        self.gl_overlay_draw_serial = 0
        self.gl_overlay_last_drawn_frame: int | None = None
        self.gl_overlay_last_error = ""
        self._pending_composite_state: CompositeFrameState | None = None
        self._composite_commit_active = False
        self.gl_static_overlay_packet: FrameOverlayPacket | None = None
        self.gl_static_overlay_signature: tuple[Any, ...] | None = None
        self.gl_static_overlay_config_signature: tuple[Any, ...] | None = None
        self.gl_static_overlay_dirty = True
        self.gl_static_overlay_revision = 0
        self.gl_static_overlay_last_error = ""
        self.gl_static_overlay_disabled_for_session = False
        self.profile_metrics_enabled = False
        self._drawing = False
        self._draw_start_video: tuple[int, int] | None = None
        self._draw_current_video: tuple[int, int] | None = None

    def initializeGL(self) -> None:  # noqa: N802
        from media.gpu import render_gpu_name
        self.render_gpu_name = render_gpu_name(QOpenGLContext.currentContext())
        try:
            self.gl_overlay_renderer.initialize()
        except Exception as exc:
            self.gl_overlay_last_error = str(exc)
            self.gl_overlay_enabled = False
            self.glOverlayFailed.emit(self.gl_overlay_last_error)
        try:
            self.gl_static_overlay_renderer.initialize()
            self.gl_static_overlay_disabled_for_session = False
        except Exception as exc:
            self.gl_static_overlay_last_error = str(exc)
            self.gl_static_overlay_disabled_for_session = True

    def _release_mpv_framebuffers(self) -> None:
        """Drop retained libmpv framebuffers while this GL context is current."""
        self._mpv_committed_fbo = None
        self._mpv_staging_fbo = None
        self._mpv_fbo_size = (0, 0)
        self.mpv_stage_requested = False
        self.mpv_stage_auto_promote = False
        self.mpv_stage_render_token = 0
        self.mpv_stage_time_pos = float("nan")
        self.mpv_stage_estimated_frame = None
        self.mpv_committed_token = 0
        self.mpv_committed_serial = 0
        self.mpv_direct_render = False
        self.mpv_direct_render_once = False

    def _ensure_mpv_framebuffers(self, width: int, height: int) -> bool:
        if self.mpv_fbo_failed:
            return False
        size = (max(1, int(width)), max(1, int(height)))
        current = self._mpv_committed_fbo
        staging = self._mpv_staging_fbo
        if (
            self._mpv_fbo_size == size
            and current is not None
            and staging is not None
            and current.isValid()
            and staging.isValid()
        ):
            return True
        try:
            # No depth/stencil attachment is needed for libmpv's 2D target.
            # Two color FBOs are intentionally retained: the visible FBO is
            # never rewritten by a later render-update while the UI still
            # references its corresponding overlay packet.
            self._mpv_committed_fbo = QOpenGLFramebufferObject(*size)
            self._mpv_staging_fbo = QOpenGLFramebufferObject(*size)
            if not self._mpv_committed_fbo.isValid() or not self._mpv_staging_fbo.isValid():
                raise RuntimeError("Qt could not allocate libmpv framebuffers.")
            self._mpv_fbo_size = size
            self.mpv_committed_token = 0
            self.mpv_committed_serial = 0
            return True
        except Exception as exc:
            self.mpv_fbo_failed = True
            self.mpv_gl_last_error = f"retained mpv framebuffer setup failed: {exc}"
            return False

    @staticmethod
    def _restore_mpv_gl_state(context: QOpenGLContext, framebuffer: int, width: int, height: int) -> None:
        """Restore the state libmpv expects before rendering into an FBO."""
        gl = context.functions()
        gl.glBindFramebuffer(0x8D40, int(framebuffer))  # GL_FRAMEBUFFER
        gl.glBindBuffer(0x88EB, 0)  # GL_PIXEL_PACK_BUFFER
        gl.glBindBuffer(0x88EC, 0)  # GL_PIXEL_UNPACK_BUFFER
        gl.glPixelStorei(0x0CF5, 4)  # GL_UNPACK_ALIGNMENT
        gl.glPixelStorei(0x0CF2, 0)  # GL_UNPACK_ROW_LENGTH
        gl.glPixelStorei(0x0CF3, 0)  # GL_UNPACK_SKIP_ROWS
        gl.glPixelStorei(0x0CF4, 0)  # GL_UNPACK_SKIP_PIXELS
        gl.glPixelStorei(0x0D05, 4)  # GL_PACK_ALIGNMENT
        gl.glPixelStorei(0x0D02, 0)  # GL_PACK_ROW_LENGTH
        gl.glPixelStorei(0x0D03, 0)  # GL_PACK_SKIP_ROWS
        gl.glPixelStorei(0x0D04, 0)  # GL_PACK_SKIP_PIXELS
        gl.glDisable(0x0C11)  # GL_SCISSOR_TEST
        gl.glColorMask(True, True, True, True)
        gl.glViewport(0, 0, int(width), int(height))

    def request_mpv_staging_render(self, token: int = 0, *, auto_promote: bool = False) -> None:
        """Ask paintGL to render the latest libmpv image into the staging FBO."""
        if not self.native_video_mode or self.mpv_gl_renderer is None:
            return
        self.mpv_stage_requested = True
        self.mpv_stage_auto_promote = bool(auto_promote)
        self.mpv_stage_token = int(token)
        self.update()

    def set_mpv_direct_render(self, enabled: bool) -> None:
        self.mpv_direct_render = bool(enabled)
        if self.mpv_direct_render:
            # A stale seek/view staging request must not be rendered later
            # when direct playback is paused.
            self.mpv_stage_requested = False
            self.mpv_stage_auto_promote = False
        else:
            self.mpv_direct_render_once = False

    def request_mpv_direct_render_once(self) -> None:
        """Redraw the current native frame after a view-only change."""
        if not self.native_video_mode or self.mpv_gl_renderer is None:
            return
        self.mpv_stage_requested = False
        self.mpv_stage_auto_promote = False
        self.mpv_direct_render_once = True
        self.update()

    def _render_mpv_staging(self, context: QOpenGLContext, width: int, height: int) -> bool:
        if self.mpv_gl_renderer is None or not self._ensure_mpv_framebuffers(width, height):
            self.mpv_stage_requested = False
            return False
        staging = self._mpv_staging_fbo
        if staging is None:
            return False
        self._restore_mpv_gl_state(context, int(staging.handle()), width, height)
        context.functions().glClearColor(0.0, 0.0, 0.0, 1.0)
        context.functions().glClear(0x00004000)  # GL_COLOR_BUFFER_BIT
        self.mpv_gl_renderer.render(int(staging.handle()), width, height)
        context.functions().glFlush()
        # Capture the identity of the pixels just rendered. Reading time-pos
        # later in MainWindow can observe a newer decoder update and falsely
        # pair this FBO with the requested Overlay frame.
        self.mpv_stage_time_pos = self.mpv_gl_renderer.get_double_property("time-pos")
        self.mpv_stage_estimated_frame = self.mpv_gl_renderer.get_int64_property(
            "estimated-frame-number"
        )
        self.mpv_stage_requested = False
        self.mpv_stage_render_serial += 1
        self.mpv_stage_render_token = int(self.mpv_stage_token)
        token = int(self.mpv_stage_render_token)
        serial = int(self.mpv_stage_render_serial)
        if self.mpv_stage_auto_promote:
            self.promote_mpv_staging(token, request_update=False)
        # Queuing this avoids changing MainWindow state re-entrantly during
        # QOpenGLWidget.paintGL().
        QTimer.singleShot(0, lambda: self.mpvFrameStaged.emit(serial, token))
        return True

    def promote_mpv_staging(self, token: int, *, request_update: bool = True) -> bool:
        """Make a completed staging image the only image paintGL will show."""
        if int(token) != int(self.mpv_stage_render_token):
            return False
        if self._mpv_staging_fbo is None or self._mpv_committed_fbo is None:
            return False
        self._mpv_committed_fbo, self._mpv_staging_fbo = (
            self._mpv_staging_fbo,
            self._mpv_committed_fbo,
        )
        self.mpv_committed_token = int(token)
        self.mpv_committed_serial = int(self.mpv_stage_render_serial)
        if request_update:
            self.update()
        return True

    def _blit_committed_mpv_frame(self, context: QOpenGLContext, framebuffer: int, width: int, height: int) -> bool:
        source = self._mpv_committed_fbo
        if source is None or not source.isValid() or self.mpv_committed_serial <= 0:
            return False
        try:
            gl = context.extraFunctions()
            gl.glBindFramebuffer(0x8CA8, int(source.handle()))  # GL_READ_FRAMEBUFFER
            gl.glBindFramebuffer(0x8CA9, int(framebuffer))  # GL_DRAW_FRAMEBUFFER
            gl.glBlitFramebuffer(
                0,
                0,
                int(width),
                int(height),
                0,
                0,
                int(width),
                int(height),
                0x00004000,  # GL_COLOR_BUFFER_BIT
                0x2600,  # GL_NEAREST
            )
            self._restore_mpv_gl_state(context, int(framebuffer), width, height)
            return True
        except Exception as exc:
            self.mpv_gl_last_error = f"retained mpv framebuffer blit failed: {exc}"
            return False

    def _retain_direct_mpv_frame(
        self,
        context: QOpenGLContext,
        framebuffer: int,
        width: int,
        height: int,
    ) -> bool:
        """Copy a just-rendered video-only widget FBO for future paused seeks."""
        if not self._ensure_mpv_framebuffers(width, height):
            return False
        target = self._mpv_committed_fbo
        if target is None or not target.isValid():
            return False
        try:
            gl = context.extraFunctions()
            gl.glBindFramebuffer(0x8CA8, int(framebuffer))  # GL_READ_FRAMEBUFFER
            gl.glBindFramebuffer(0x8CA9, int(target.handle()))  # GL_DRAW_FRAMEBUFFER
            gl.glBlitFramebuffer(
                0,
                0,
                int(width),
                int(height),
                0,
                0,
                int(width),
                int(height),
                0x00004000,  # GL_COLOR_BUFFER_BIT
                0x2600,  # GL_NEAREST
            )
            self.mpv_committed_serial += 1
            self._restore_mpv_gl_state(context, int(framebuffer), width, height)
            return True
        except Exception as exc:
            self.mpv_gl_last_error = f"direct mpv framebuffer retain failed: {exc}"
            return False

    def set_frame_bgr(
        self,
        frame_bgr: np.ndarray,
        *,
        source_to_output: np.ndarray | None = None,
        output_size: tuple[int, int] | None = None,
    ) -> None:
        self._prepare_frame_bgr(
            frame_bgr,
            source_to_output=source_to_output,
            output_size=output_size,
        )
        self.update()

    def _prepare_frame_bgr(
        self,
        frame_bgr: np.ndarray,
        *,
        source_to_output: np.ndarray | None = None,
        output_size: tuple[int, int] | None = None,
    ) -> None:
        frame = np.asarray(frame_bgr)
        if frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("Video frame must be an HxWx3 BGR array.")
        source_height, source_width = int(frame.shape[0]), int(frame.shape[1])
        width, height = (
            (source_width, source_height)
            if output_size is None
            else (max(1, int(output_size[0])), max(1, int(output_size[1])))
        )
        image_size_changed = bool(
            self._image is None
            or self._image.width() != width
            or self._image.height() != height
        )
        if image_size_changed:
            self._image = QImage(width, height, QImage.Format.Format_RGB888)
            self._image.fill(QColor(0, 0, 0))
            self.invalidate_gl_static_overlay()
            self.refresh_gl_static_overlay_packet()
        self.gl_video_source_to_output = (
            None
            if source_to_output is None
            else np.asarray(source_to_output, dtype=np.float64).reshape(3, 3).copy()
        )
        self.gl_video_output_size = (width, height)
        self.gl_video_renderer.set_frame(frame)
        self.gl_video_enabled = True

    def clear_gl_video(self) -> None:
        self.exact_paused_video_active = False
        self.gl_video_enabled = False
        self.gl_video_source_to_output = None
        self.gl_video_output_size = None
        self.gl_video_renderer.clear()
        self.update()

    def set_exact_paused_video_active(self, enabled: bool, *, request_update: bool = True) -> None:
        """Choose the exact decoded texture without tearing down libmpv FBOs."""
        self.exact_paused_video_active = bool(enabled)
        if self.exact_paused_video_active:
            # A view-change request queued before the exact frame arrived must
            # not flash an older libmpv surface over the committed texture.
            self.mpv_direct_render_once = False
        if request_update:
            self.update()

    def render_gl_video(self, painter: QPainter) -> bool:
        if not self.gl_video_enabled or not self.gl_video_renderer.has_frame:
            return False
        native_painting = False
        try:
            pixel_ratio = max(1.0, float(self.devicePixelRatioF()))
            painter.beginNativePainting()
            native_painting = True
            metrics = self.gl_video_renderer.render(
                draw_rect=(
                    float(self._draw_rect.x()) * pixel_ratio,
                    float(self._draw_rect.y()) * pixel_ratio,
                    float(self._draw_rect.width()) * pixel_ratio,
                    float(self._draw_rect.height()) * pixel_ratio,
                ),
                viewport=(
                    max(1, int(round(self.width() * pixel_ratio))),
                    max(1, int(round(self.height() * pixel_ratio))),
                ),
                framebuffer=int(self.defaultFramebufferObject()),
                source_to_output=self.gl_video_source_to_output,
                output_size=self.gl_video_output_size,
                collect_metrics=self.profile_metrics_enabled,
            )
            if metrics is not None:
                self.glVideoMetrics.emit(metrics)
            return True
        except Exception as exc:
            self.gl_video_last_error = str(exc)
            self.gl_video_enabled = False
            self.glVideoFailed.emit(self.gl_video_last_error)
            return False
        finally:
            if native_painting:
                painter.endNativePainting()

    def set_gl_overlay_packet(
        self,
        packet: FrameOverlayPacket | None,
        *,
        enabled: bool,
        draw_geometry: bool = True,
        draw_trails: bool = True,
        draw_text: bool = True,
    ) -> None:
        if self._composite_commit_active:
            staged_frame = int(
                self._pending_composite_state.frame_id
                if self._pending_composite_state is not None
                else (packet.frame_id if packet is not None else self.overlay_frame_id)
            )
            self._pending_composite_state = CompositeFrameState(
                frame_id=staged_frame,
                stage_token=int(
                    self._pending_composite_state.stage_token
                    if self._pending_composite_state is not None
                    else self.mpv_stage_render_token
                ),
                overlay_packet=packet if enabled else None,
                overlay_generation=int(packet.generation) if packet is not None else 0,
                draw_geometry=bool(draw_geometry),
                draw_trails=bool(draw_trails),
                draw_text=bool(draw_text),
            )
            return
        self.gl_overlay_packet = packet
        self.gl_overlay_enabled = bool(enabled and packet is not None)
        self.gl_overlay_draw_geometry = bool(draw_geometry)
        self.gl_overlay_draw_trails = bool(draw_trails)
        self.gl_overlay_draw_text = bool(draw_text)
        self.gl_overlay_renderer.set_packet(packet if self.gl_overlay_enabled else None)
        if not self.defer_mpv_repaint:
            self.update()

    def set_gl_overlay_frame(
        self,
        packet: FrameOverlayPacket,
        *,
        frame_bgr: np.ndarray | None = None,
        source_to_output: np.ndarray | None = None,
        output_size: tuple[int, int] | None = None,
        draw_geometry: bool = True,
        draw_trails: bool = True,
        draw_text: bool = True,
    ) -> None:
        """Commit one video frame and its retained overlay as one paint state."""
        if self._composite_commit_active:
            self._pending_composite_state = CompositeFrameState(
                frame_id=int(packet.frame_id),
                stage_token=int(
                    self._pending_composite_state.stage_token
                    if self._pending_composite_state is not None
                    else self.mpv_stage_render_token
                ),
                overlay_packet=packet,
                overlay_generation=int(packet.generation),
                draw_geometry=bool(draw_geometry),
                draw_trails=bool(draw_trails),
                draw_text=bool(draw_text),
            )
            if frame_bgr is not None:
                self._prepare_frame_bgr(
                    frame_bgr,
                    source_to_output=source_to_output,
                    output_size=output_size,
                )
            return
        self.gl_overlay_expected_frame = int(packet.frame_id)
        self.gl_overlay_packet = packet
        self.gl_overlay_enabled = True
        self.gl_overlay_draw_geometry = bool(draw_geometry)
        self.gl_overlay_draw_trails = bool(draw_trails)
        self.gl_overlay_draw_text = bool(draw_text)
        self.gl_overlay_renderer.set_packet(packet)
        if frame_bgr is not None:
            self._prepare_frame_bgr(
                frame_bgr,
                source_to_output=source_to_output,
                output_size=output_size,
            )
        if not self.defer_mpv_repaint:
            self.update()

    def begin_composite_commit(self, frame_id: int, stage_token: int) -> None:
        """Stage Overlay writes until the matching retained mpv FBO is ready."""
        self._composite_commit_active = True
        self._pending_composite_state = CompositeFrameState(
            frame_id=int(frame_id),
            stage_token=int(stage_token),
            overlay_packet=None,
            overlay_generation=0,
        )
        self.set_defer_mpv_repaint(True, request_update=False)

    def cancel_composite_commit(self) -> None:
        self._pending_composite_state = None
        self._composite_commit_active = False
        self.set_defer_mpv_repaint(False, request_update=False)

    def commit_composite_state(self, frame_id: int, stage_token: int) -> bool:
        """Publish a retained mpv FBO and its Overlay packet with one repaint."""
        pending = self._pending_composite_state
        if (
            not self._composite_commit_active
            or pending is None
            or int(pending.frame_id) != int(frame_id)
            or int(pending.stage_token) != int(stage_token)
        ):
            self.cancel_composite_commit()
            return False
        if not self.promote_mpv_staging(int(stage_token), request_update=False):
            self.cancel_composite_commit()
            return False
        packet = pending.overlay_packet
        self.gl_overlay_expected_frame = int(frame_id)
        self.gl_overlay_packet = packet
        self.gl_overlay_enabled = packet is not None
        self.gl_overlay_draw_geometry = bool(pending.draw_geometry)
        self.gl_overlay_draw_trails = bool(pending.draw_trails)
        self.gl_overlay_draw_text = bool(pending.draw_text)
        self.gl_overlay_renderer.set_packet(packet)
        # The staged libmpv surface is now paired with this Overlay packet, so
        # playback can take ownership back from the exact paused texture.
        self.exact_paused_video_active = False
        self._pending_composite_state = None
        self._composite_commit_active = False
        self.set_defer_mpv_repaint(False, request_update=True)
        return True

    def set_gl_overlay_expected_frame(self, frame_id: int | None) -> None:
        self.gl_overlay_expected_frame = None if frame_id is None else int(frame_id)
        if not self.defer_mpv_repaint:
            self.update()

    def clear_gl_overlay(self) -> None:
        self.set_gl_overlay_packet(None, enabled=False)

    def probe_gl_overlay(self) -> None:
        self.makeCurrent()
        try:
            if self.context() is None or not self.context().isValid():
                raise RuntimeError("Qt did not create a valid OpenGL context.")
            self.gl_overlay_renderer.initialize()
            self.gl_static_overlay_renderer.initialize()
            self.gl_static_overlay_disabled_for_session = False
            self.gl_video_renderer.initialize()
        finally:
            self.doneCurrent()

    def render_gl_overlay(self, painter: QPainter, *, tracking_packet=None) -> bool:
        packet = self.gl_overlay_packet if tracking_packet is None else tracking_packet
        renderer = self.gl_overlay_renderer if tracking_packet is None else self.gl_tracking_renderer
        if tracking_packet is not None:
            renderer.set_packet(packet)
        if not self.gl_overlay_enabled or packet is None:
            return False
        if (
            self.gl_overlay_expected_frame is not None
            and int(packet.frame_id) != int(self.gl_overlay_expected_frame)
        ):
            return False
        native_painting = False
        try:
            pixel_ratio = max(1.0, float(self.devicePixelRatioF()))
            painter.beginNativePainting()
            native_painting = True
            metrics = renderer.render(
                draw_rect=(
                    float(self._draw_rect.x()) * pixel_ratio,
                    float(self._draw_rect.y()) * pixel_ratio,
                    float(self._draw_rect.width()) * pixel_ratio,
                    float(self._draw_rect.height()) * pixel_ratio,
                ),
                viewport=(
                    max(1, int(round(self.width() * pixel_ratio))),
                    max(1, int(round(self.height() * pixel_ratio))),
                ),
                framebuffer=int(self.defaultFramebufferObject()),
                source_to_output=self.video_to_display_matrix,
                output_size=(
                    (max(1, int(self._image.width())), max(1, int(self._image.height())))
                    if self._image is not None
                    else None
                ),
                pixel_ratio=pixel_ratio,
                draw_geometry=True if tracking_packet is not None else self.gl_overlay_draw_geometry,
                draw_trails=True if tracking_packet is not None else self.gl_overlay_draw_trails,
                draw_text=False if tracking_packet is not None else self.gl_overlay_draw_text,
                collect_metrics=self.profile_metrics_enabled,
            )
            if packet.shader_trails:
                message = 'Shader fallback: '+renderer.temporal_error if renderer.temporal_error else 'Shader: active (OpenGL)'
                if getattr(self,'_trail_shader_message',None) != message:
                    self._trail_shader_message=message
                    window=self.window()
                    QTimer.singleShot(0,lambda w=window,m=message: w.report_trail_shader_status(m) if hasattr(w,'report_trail_shader_status') else None)
            if metrics is not None:
                self.glOverlayMetrics.emit(metrics)
            if tracking_packet is None:
                self.gl_overlay_draw_serial += 1
                self.gl_overlay_last_drawn_frame = int(packet.frame_id)
            return True
        except Exception as exc:
            self.gl_overlay_last_error = str(exc)
            self.gl_overlay_enabled = False
            renderer.set_packet(None)
            self.glOverlayFailed.emit(self.gl_overlay_last_error)
            return False
        finally:
            if native_painting:
                painter.endNativePainting()

    @staticmethod
    def _qcolor_rgba(color: QColor) -> tuple[int, int, int, int]:
        return (color.red(), color.green(), color.blue(), color.alpha())

    def invalidate_gl_static_overlay(self) -> None:
        self.gl_static_overlay_dirty = True

    def set_static_overlay_reference_points(
        self,
        hive_point: tuple[float, float] | None,
        axis_origin_point: tuple[float, float] | None,
        axis_origin_label: str,
    ) -> None:
        normalized_hive = (
            None
            if hive_point is None
            else (float(hive_point[0]), float(hive_point[1]))
        )
        normalized_axis = (
            None
            if axis_origin_point is None
            else (float(axis_origin_point[0]), float(axis_origin_point[1]))
        )
        normalized_label = str(axis_origin_label or "origin")
        if (
            self.hive_point != normalized_hive
            or self.axis_origin_point != normalized_axis
            or self.axis_origin_label != normalized_label
        ):
            self.hive_point = normalized_hive
            self.axis_origin_point = normalized_axis
            self.axis_origin_label = normalized_label
            self.invalidate_gl_static_overlay()

    def set_axis_preview_point(self, point: tuple[float, float] | None) -> None:
        point = tuple(map(float, point)) if point is not None else None
        if point != self.axis_preview_point:
            self.axis_preview_point = point
            self.invalidate_gl_static_overlay()
            self.refresh_gl_static_overlay_packet()
            self.update()

    def static_overlay_configuration_signature(self) -> tuple[Any, ...]:
        scale_px_per_cm = safe_float(
            self.overlay_video_info.get("scale")
            or self.overlay_video_info.get("scale_px_per_cm"),
            math.nan,
        )
        calibration_signature = compact_scale_json(
            calibration_to_json_value(
                self.overlay_video_info.get("scale_calibration"),
                scale_px_per_cm,
            )
        )
        return (
            bool(self.overlay_show_axes),
            round(float(self.overlay_axis_width), 4),
            self._qcolor_rgba(self.overlay_axis_color),
            int(self.overlay_axis_alpha),
            round(float(self.overlay_axis_outline_width), 4),
            round(float(self.overlay_axis_tick_len), 4),
            round(float(self.overlay_axis_tick_min_spacing), 4),
            round(float(self.overlay_axis_label_font_size), 4),
            self._qcolor_rgba(self.overlay_axis_label_color),
            round(float(self.overlay_axis_label_outline_width), 4),
            (
                round(float(scale_px_per_cm), 7)
                if math.isfinite(scale_px_per_cm)
                else None
            ),
            calibration_signature,
        )

    def static_overlay_state_signature(self) -> tuple[Any, ...]:
        self._update_rects()
        image_size = (
            (max(1, int(self._image.width())), max(1, int(self._image.height())))
            if self._image is not None
            else (0, 0)
        )
        scale_px_per_cm = safe_float(
            self.overlay_video_info.get("scale")
            or self.overlay_video_info.get("scale_px_per_cm"),
            math.nan,
        )
        scale_signature = (
            round(float(scale_px_per_cm), 7)
            if math.isfinite(scale_px_per_cm)
            else None
        )
        calibration_signature = compact_scale_json(
            calibration_to_json_value(
                self.overlay_video_info.get("scale_calibration"),
                scale_px_per_cm,
            )
        )
        axis_step_signature = None
        if (
            self._image is not None
            and math.isfinite(scale_px_per_cm)
            and scale_px_per_cm > 0
        ):
            axis_step_signature = round(
                float(
                    self.nice_cm_step(
                        float(scale_px_per_cm)
                        * max(1.0e-9, self.display_scale())
                    )
                ),
                7,
            )
        return (
            image_size,
            tuple(self.hive_point) if self.hive_point is not None else None,
            tuple(self.axis_origin_point) if self.axis_origin_point is not None else None,
            self.axis_preview_point,
            str(self.axis_origin_label),
            bool(self.overlay_show_axes),
            round(float(self.overlay_axis_width), 4),
            self._qcolor_rgba(self.overlay_axis_color),
            int(self.overlay_axis_alpha),
            round(float(self.overlay_axis_outline_width), 4),
            round(float(self.overlay_axis_tick_len), 4),
            round(float(self.overlay_axis_tick_min_spacing), 4),
            round(float(self.overlay_axis_label_font_size), 4),
            self._qcolor_rgba(self.overlay_axis_label_color),
            round(float(self.overlay_axis_label_outline_width), 4),
            scale_signature,
            calibration_signature,
            axis_step_signature,
            round(float(self.devicePixelRatioF()), 4),
        )

    def build_gl_static_overlay_packet(self) -> FrameOverlayPacket | None:
        if self._image is None:
            return None
        width = max(1, int(self._image.width()))
        height = max(1, int(self._image.height()))
        manual_points: list[tuple[float, float]] = []
        manual_colors: list[tuple[int, int, int, int]] = []
        manual_sizes: list[float] = []
        manual_shapes: list[int] = []
        manual_flags: list[int] = []
        trail_segments: list[tuple[float, float, float, float]] = []
        trail_colors: list[tuple[int, int, int, int]] = []
        trail_widths: list[float] = []
        trail_styles: list[int] = []
        text: list[TextInstance] = []

        if self.hive_point is not None:
            manual_points.append((float(self.hive_point[0]), float(self.hive_point[1])))
            manual_colors.append((255, 230, 0, 255))
            manual_sizes.append(24.0)
            manual_shapes.append(2)
            manual_flags.append(0)

        origin = self.axis_preview_point or self.axis_origin_point or self.hive_point
        if (self.overlay_show_axes or self.axis_preview_point is not None) and origin is not None:
            hx, hy = float(origin[0]), float(origin[1])
            axis_color = QColor(self.overlay_axis_color)
            axis_color.setAlpha(self.overlay_axis_alpha)
            label_color = QColor(self.overlay_axis_label_color)
            label_color.setAlpha(self.overlay_axis_alpha)

            def add_segment(
                segment: tuple[float, float, float, float],
                rgba: tuple[int, int, int, int],
                line_width: float,
            ) -> None:
                trail_segments.append(segment)
                trail_colors.append(rgba)
                trail_widths.append(max(0.5, float(line_width)))
                trail_styles.append(0)

            axes = ((0.0, hy, float(width), hy), (hx, 0.0, hx, float(height)))
            if self.overlay_axis_width > 0 and self.overlay_axis_outline_width > 0:
                outline_rgba = (0, 0, 0, int(self.overlay_axis_alpha))
                outline_width = (
                    float(self.overlay_axis_width)
                    + float(self.overlay_axis_outline_width) * 2.0
                )
                for segment in axes:
                    add_segment(segment, outline_rgba, outline_width)
            if self.overlay_axis_width > 0:
                axis_rgba = self._qcolor_rgba(axis_color)
                for segment in axes:
                    add_segment(segment, axis_rgba, self.overlay_axis_width)

            text.append(
                TextInstance(
                    hx,
                    hy,
                    f"{'hive' if self.axis_preview_point is not None else self.axis_origin_label} (0,0)",
                    self._qcolor_rgba(label_color),
                    self.overlay_axis_label_font_size,
                    500,
                    (0, 0, 0, 255),
                    self.overlay_axis_label_outline_width,
                    6.0,
                    -6.0,
                )
            )
            _step_cm, x_ticks, y_ticks = self.metric_axis_ticks(hx, hy, width, height)
            display_scale = max(1.0e-9, self.display_scale())
            if self.overlay_axis_width > 0 and (x_ticks or y_ticks):
                tick_half = float(self.overlay_axis_tick_len) / display_scale
                tick_width = max(0.5, float(self.overlay_axis_width) - 1.0)
                axis_rgba = self._qcolor_rgba(axis_color)
                for x, value_cm in x_ticks:
                    add_segment(
                        (x, hy - tick_half, x, hy + tick_half),
                        axis_rgba,
                        tick_width,
                    )
                    text.append(
                        TextInstance(
                            x, hy, f"{value_cm:g}", self._qcolor_rgba(label_color),
                            self.overlay_axis_label_font_size, 500,
                            (0, 0, 0, int(self.overlay_axis_alpha)),
                            self.overlay_axis_label_outline_width,
                            *axis_label_offset(f"{value_cm:g}", self.overlay_axis_label_font_size,
                                self.overlay_axis_tick_len, horizontal=True, pixel_font=True,
                                outline_width=self.overlay_axis_label_outline_width),
                        )
                    )
                for y, value_cm in y_ticks:
                    add_segment(
                        (hx - tick_half, y, hx + tick_half, y),
                        axis_rgba,
                        tick_width,
                    )
                    text.append(
                        TextInstance(
                            hx, y, f"{value_cm:g}", self._qcolor_rgba(label_color),
                            self.overlay_axis_label_font_size, 500,
                            (0, 0, 0, int(self.overlay_axis_alpha)),
                            self.overlay_axis_label_outline_width,
                            *axis_label_offset(f"{value_cm:g}", self.overlay_axis_label_font_size,
                                self.overlay_axis_tick_len, horizontal=False, pixel_font=True,
                                outline_width=self.overlay_axis_label_outline_width),
                        )
                    )

        if not manual_points and not trail_segments and not text:
            return None

        self.gl_static_overlay_revision += 1
        return FrameOverlayPacket(
            frame_id=0,
            generation=0,
            revision=self.gl_static_overlay_revision,
            image_size=(width, height),
            rects=np.empty((0, 4), dtype=np.float32),
            centers=np.empty((0, 2), dtype=np.float32),
            colors=np.empty((0, 4), dtype=np.uint8),
            diagonal_colors=np.empty((0, 4), dtype=np.uint8),
            widths=np.empty((0,), dtype=np.float32),
            flags=np.empty((0,), dtype=np.uint16),
            track_ids=np.empty((0,), dtype=np.int64),
            class_codes=np.empty((0,), dtype=np.uint8),
            uid_hashes=np.empty((0,), dtype=np.uint64),
            confidences=np.empty((0,), dtype=np.float32),
            marker_mode="none",
            text=tuple(text),
            manual_points=np.asarray(manual_points, dtype=np.float32).reshape((-1, 2)),
            manual_colors=np.asarray(manual_colors, dtype=np.uint8).reshape((-1, 4)),
            manual_sizes=np.asarray(manual_sizes, dtype=np.float32),
            manual_shapes=np.asarray(manual_shapes, dtype=np.uint8),
            manual_flags=np.asarray(manual_flags, dtype=np.uint16),
            trail_segments=np.asarray(trail_segments, dtype=np.float32).reshape((-1, 4)),
            trail_colors=np.asarray(trail_colors, dtype=np.uint8).reshape((-1, 4)),
            trail_widths=np.asarray(trail_widths, dtype=np.float32),
            trail_styles=np.asarray(trail_styles, dtype=np.uint8),
            trail_screen_space=np.zeros((len(trail_segments),), dtype=np.uint8),
        )

    def refresh_gl_static_overlay_packet(self, *, force: bool = False) -> bool:
        if not force and not self.gl_static_overlay_dirty:
            return False
        signature = self.static_overlay_state_signature()
        if not force and signature == self.gl_static_overlay_signature:
            self.gl_static_overlay_dirty = False
            return False
        self.gl_static_overlay_signature = signature
        self.gl_static_overlay_packet = self.build_gl_static_overlay_packet()
        self.gl_static_overlay_renderer.set_packet(self.gl_static_overlay_packet)
        self.gl_static_overlay_dirty = False
        return True

    def render_gl_static_overlay(self, painter: QPainter) -> bool:
        packet = self.gl_static_overlay_packet
        if self.gl_static_overlay_disabled_for_session or packet is None:
            return False
        native_painting = False
        try:
            pixel_ratio = max(1.0, float(self.devicePixelRatioF()))
            painter.beginNativePainting()
            native_painting = True
            self.gl_static_overlay_renderer.render(
                draw_rect=(
                    float(self._draw_rect.x()) * pixel_ratio,
                    float(self._draw_rect.y()) * pixel_ratio,
                    float(self._draw_rect.width()) * pixel_ratio,
                    float(self._draw_rect.height()) * pixel_ratio,
                ),
                viewport=(
                    max(1, int(round(self.width() * pixel_ratio))),
                    max(1, int(round(self.height() * pixel_ratio))),
                ),
                framebuffer=int(self.defaultFramebufferObject()),
                source_to_output=None,
                output_size=packet.image_size,
                pixel_ratio=pixel_ratio,
                draw_geometry=True,
                draw_trails=True,
                draw_text=True,
                collect_metrics=False,
            )
            return True
        except Exception as exc:
            self.gl_static_overlay_last_error = str(exc)
            # Keep the fallback stable for the rest of this session. Repeated
            # OpenGL/Qt switching changes glyph outline/alpha appearance.
            self.gl_static_overlay_disabled_for_session = True
            return False
        finally:
            if native_painting:
                painter.endNativePainting()

    def handle_mpv_frame_ready(self) -> None:
        self.mpv_ready_serial += 1
        # MainWindow chooses the direct playback or exact retained-seek path.
        # This callback only records that libmpv requested a redraw.
        if self.native_video_mode:
            return
        if not self.defer_mpv_repaint:
            self.update()

    def set_defer_mpv_repaint(self, enabled: bool, *, request_update: bool = True) -> None:
        self.defer_mpv_repaint = bool(enabled)
        if not self.defer_mpv_repaint and request_update:
            self.update()

    def set_native_video_mode(self, enabled: bool) -> None:
        self.native_video_mode = bool(enabled)
        if not self.native_video_mode:
            self.exact_paused_video_active = False
            self._release_mpv_framebuffers()
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, bool(enabled))
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
        self.setAutoFillBackground(False)
        self.setStyleSheet("")
        self.update()

    def set_mpv_gl_renderer(self, renderer: LibMpvOpenGLRenderer | None) -> None:
        self.mpv_gl_renderer = renderer
        self.set_native_video_mode(renderer is not None)
        if renderer is not None:
            self.mpv_fbo_failed = False
            # The first loaded frame and resize/view refreshes can be shown
            # without letting libmpv write around the retained presentation.
            self.request_mpv_staging_render(0, auto_promote=True)

    def prepare_mpv_gl_renderer(self, renderer: LibMpvOpenGLRenderer) -> None:
        self.set_mpv_gl_renderer(renderer)
        renderer.set_update_callback(lambda: self.mpvFrameReady.emit())
        self.makeCurrent()
        try:
            renderer.ensure_render_context()
        finally:
            self.doneCurrent()
        self.update()

    def release_mpv_gl_renderer(self, renderer: LibMpvOpenGLRenderer | None) -> None:
        """Free libmpv while this widget's OpenGL context is current."""
        if renderer is None:
            self.set_mpv_gl_renderer(None)
            return
        try:
            renderer.set_update_callback(None)
        except Exception:
            pass
        try:
            self.makeCurrent()
            try:
                renderer.close()
                self._release_mpv_framebuffers()
            finally:
                self.doneCurrent()
        except Exception:
            try:
                renderer.close()
            except Exception:
                pass
        self.set_mpv_gl_renderer(None)
        self.update()

    def set_video_dimensions(self, width: int, height: int) -> None:
        width = max(1, int(width or 1))
        height = max(1, int(height or 1))
        if self._image is None or self._image.width() != width or self._image.height() != height:
            self._image = QImage(width, height, QImage.Format.Format_RGB888)
            self._image.fill(QColor(0, 0, 0))
            self.invalidate_gl_static_overlay()
            self.refresh_gl_static_overlay_packet()
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.invalidate_gl_static_overlay()
        self.refresh_gl_static_overlay_packet()
        self.viewChanged.emit()
        self.update()

    def set_image(self, image: QImage) -> None:
        self.gl_video_enabled = False
        self.gl_video_source_to_output = None
        self.gl_video_output_size = None
        self.gl_video_renderer.clear()
        old_size = (
            (int(self._image.width()), int(self._image.height()))
            if self._image is not None
            else None
        )
        self._image = image
        new_size = (int(image.width()), int(image.height()))
        if old_size != new_size:
            self.invalidate_gl_static_overlay()
            self.refresh_gl_static_overlay_packet()
        self.update()

    def set_coordinate_transform(self, video_to_display: np.ndarray | None = None) -> None:
        """Map source video coordinates to the currently displayed image coordinates."""
        if video_to_display is None:
            self.video_to_display_matrix = None
            self.display_to_video_matrix = None
            return
        try:
            matrix = np.asarray(video_to_display, dtype=float).reshape(3, 3)
            if not np.isfinite(matrix).all() or abs(float(matrix[2, 2])) <= 1.0e-9:
                raise ValueError("invalid matrix")
            matrix = matrix / float(matrix[2, 2])
            inverse = np.linalg.inv(matrix)
        except Exception:
            self.video_to_display_matrix = None
            self.display_to_video_matrix = None
            return
        self.video_to_display_matrix = matrix
        self.display_to_video_matrix = inverse

    def display_to_source_float(self, x: float, y: float) -> tuple[float, float]:
        matrix = self.display_to_video_matrix
        if matrix is None:
            return float(x), float(y)
        vec = matrix @ np.array([float(x), float(y), 1.0], dtype=float)
        if abs(float(vec[2])) <= 1.0e-9:
            return float(x), float(y)
        return float(vec[0] / vec[2]), float(vec[1] / vec[2])

    def source_to_display_float(self, x: float, y: float) -> tuple[float, float]:
        matrix = self.video_to_display_matrix
        if matrix is None:
            return float(x), float(y)
        vec = matrix @ np.array([float(x), float(y), 1.0], dtype=float)
        if abs(float(vec[2])) <= 1.0e-9:
            return float(x), float(y)
        return float(vec[0] / vec[2]), float(vec[1] / vec[2])

    def set_selected_camera_anchor(self, index: int | None) -> None:
        self.selected_camera_anchor_index = None if index is None else int(index)
        self.camera_anchor_edit_enabled = index is not None
        if index is None:
            self._active_camera_anchor_index = None
        self.update()

    def set_camera_anchor_lock(self, locked: bool) -> None:
        self.camera_anchor_select_locked = bool(locked)
        if self.camera_anchor_select_locked:
            self.set_selected_camera_anchor(None)
        else:
            self.update()

    def set_overlay(
        self,
        items: list[dict[str, Any]] | None = None,
        *,
        selected_uids: set[str] | None = None,
        trails: list[dict[str, Any]] | None = None,
        show_ids: bool = True,
        show_confidence: bool = False,
        box_thickness: float = 1,
        marker_mode: str = "box",
        point_size: float = 7,
        point_fill: bool = True,
        point_fill_use_id: bool = True,
        point_fill_color: QColor | tuple[int, int, int] | None = None,
        point_fill_alpha: int = 140,
        id_font_size: float = 10,
        id_font_weight: int = 500,
        id_outline_width: float = 0.5,
        id_outline_color: QColor | tuple[int, int, int] | None = None,
        id_colors: dict[int, tuple[int, int, int]] | None = None,
        manual_id_colors: dict[str, tuple[int, int, int]] | None = None,
        frame_id: int = 1,
        total_frames: int = 1,
        video_info: dict[str, Any] | None = None,
        show_axes: bool = False,
        axis_settings: dict[str, Any] | None = None,
        manual_points: list[dict[str, Any]] | None = None,
        selected_manual_keys: set[tuple[str, int | None, int | None]] | None = None,
        camera_motion: dict[str, Any] | None = None,
        camera_marker: dict[str, Any] | None = None,
        show_camera_marker: bool = True,
        gpu_overlay: bool = False,
        geometry_rasterized: bool = False,
        class_counts: dict[str, int] | None = None,
        request_update: bool = True,
    ) -> None:
        self._vector_box_cache = None
        self.overlay_items = list(items or [])
        self.overlay_class_counts = dict(class_counts) if class_counts is not None else None
        self.overlay_selected_uids = set(selected_uids or set())
        self.overlay_trails = list(trails or [])
        self.overlay_manual_points = list(manual_points or [])
        self.overlay_selected_manual_keys = set(selected_manual_keys or set())
        self.overlay_camera_motion = dict(camera_motion or {})
        if isinstance(camera_marker, list):
            self.overlay_camera_markers = [dict(item) for item in camera_marker]
            self.overlay_camera_marker = self.overlay_camera_markers[0] if self.overlay_camera_markers else None
        elif camera_marker:
            self.overlay_camera_marker = dict(camera_marker)
            self.overlay_camera_markers = [dict(camera_marker)]
        else:
            self.overlay_camera_marker = None
            self.overlay_camera_markers = []
        self.overlay_show_camera_marker = bool(show_camera_marker)
        self.overlay_gpu_enabled = bool(gpu_overlay)
        self.overlay_geometry_rasterized = bool(geometry_rasterized)
        self.overlay_show_ids = bool(show_ids)
        self.overlay_show_confidence = bool(show_confidence)
        self.overlay_box_thickness = max(0.0, float(box_thickness or 0.0))
        marker_text = str(marker_mode or "").lower()
        self.overlay_marker_mode = marker_text if marker_text in {"box", "point"} else "none"
        self.overlay_point_size = max(0.5, float(point_size or 1.0))
        self.overlay_point_fill = bool(point_fill)
        self.overlay_point_fill_use_id = bool(point_fill_use_id)
        self.overlay_point_fill_alpha = max(0, min(255, int(point_fill_alpha or 0)))
        self.overlay_point_fill_color = self.tuple_qcolor(point_fill_color or QColor(255, 255, 0), self.overlay_point_fill_alpha)
        self.overlay_id_font_size = max(1.0, float(id_font_size or 10.0))
        self.overlay_id_font_weight = max(100, min(900, int(id_font_weight or 500)))
        self.overlay_id_outline_width = max(0.0, float(id_outline_width or 0.0))
        self.overlay_id_outline_color = self.tuple_qcolor(id_outline_color or QColor(0, 0, 0))
        self.overlay_id_colors = dict(id_colors or {})
        self.overlay_manual_id_colors = {str(key): tuple(int(v) for v in value[:3]) for key, value in dict(manual_id_colors or {}).items()}
        self.overlay_frame_id = max(1, int(frame_id or 1))
        self.overlay_total_frames = max(1, int(total_frames or 1))
        self.overlay_video_info = dict(video_info or {})
        self.overlay_show_axes = bool(show_axes)
        axis_settings = dict(axis_settings or {})
        self.overlay_axis_width = max(0.0, float(axis_settings.get("width", 3) or 0.0))
        self.overlay_axis_color = self.tuple_qcolor(axis_settings.get("color", (255, 255, 255)))
        self.overlay_axis_alpha = max(0, min(255, int(axis_settings.get("alpha", 220) or 220)))
        self.overlay_axis_outline_width = max(0.0, float(axis_settings.get("outline_width", 1) or 0.0))
        self.overlay_axis_tick_len = max(0.0, float(axis_settings.get("tick_len", 8) or 0.0))
        self.overlay_axis_tick_min_spacing = max(1.0, float(axis_settings.get("tick_min_spacing", 55) or 1.0))
        self.overlay_axis_label_font_size = max(1.0, float(axis_settings.get("label_font_size", 11) or 11.0))
        self.overlay_axis_label_color = self.tuple_qcolor(axis_settings.get("label_color", (255, 255, 255)))
        self.overlay_axis_label_outline_width = max(0.0, float(axis_settings.get("label_outline_width", 1) or 0.0))
        static_config_signature = self.static_overlay_configuration_signature()
        if static_config_signature != self.gl_static_overlay_config_signature:
            self.gl_static_overlay_config_signature = static_config_signature
            self.invalidate_gl_static_overlay()
        self.refresh_gl_static_overlay_packet()
        if request_update:
            self.update()

    def set_draw_mode(self, enabled: bool) -> None:
        self.draw_mode = bool(enabled)
        self._drawing = False
        self._draw_start_video = None
        self._draw_current_video = None
        self.update()

    def set_pending_box(
        self,
        box: dict[str, Any] | None,
        *,
        color: QColor | None = None,
        handles: bool = False,
        resize_mode: str = "xywh",
    ) -> None:
        if box is None:
            self.pending_box = None
            self._active_handle = None
        else:
            self.pending_box = {key: float(box.get(key, 0.0)) for key in ["x", "y", "w", "h"]}
        if color is not None:
            self.pending_box_color = color
        self.pending_box_handles = bool(handles)
        self.pending_box_resize_mode = str(resize_mode or "xywh")
        self.update()

    def pending_box_corners(self) -> dict[str, tuple[float, float]]:
        if self.pending_box is None:
            return {}
        box = self.pending_box
        left = float(box["x"]) - float(box["w"]) / 2.0
        top = float(box["y"]) - float(box["h"]) / 2.0
        right = float(box["x"]) + float(box["w"]) / 2.0
        bottom = float(box["y"]) + float(box["h"]) / 2.0
        return {"tl": (left, top), "tr": (right, top), "bl": (left, bottom), "br": (right, bottom)}

    def hit_pending_handle(self, pos: QPoint) -> str | None:
        if self.pending_box is None or not self.pending_box_handles:
            return None
        for name, (x, y) in self.pending_box_corners().items():
            point = self.video_to_widget_float(*self.source_to_display_float(x, y))
            if abs(point.x() - pos.x()) <= 9 and abs(point.y() - pos.y()) <= 9:
                return name
        return None

    def drag_pending_handle(self, handle: str, x: float, y: float) -> None:
        if self.pending_box is None:
            return
        box = dict(self.pending_box)
        if self.pending_box_resize_mode == "wh":
            cx = float(box["x"])
            cy = float(box["y"])
            box["w"] = max(2.0, abs(float(x) - cx) * 2.0)
            box["h"] = max(2.0, abs(float(y) - cy) * 2.0)
        else:
            corners = self.pending_box_corners()
            opposite_name = {"tl": "br", "tr": "bl", "bl": "tr", "br": "tl"}.get(handle, "tl")
            ox, oy = corners.get(opposite_name, (float(box["x"]), float(box["y"])))
            left, right = sorted([float(x), float(ox)])
            top, bottom = sorted([float(y), float(oy)])
            box["x"] = (left + right) / 2.0
            box["y"] = (top + bottom) / 2.0
            box["w"] = max(2.0, right - left)
            box["h"] = max(2.0, bottom - top)
        self.pending_box = {key: float(box[key]) for key in ["x", "y", "w", "h"]}
        self.boxAdjusted.emit(dict(self.pending_box))
        self.update()

    def track_qcolor(self, track_id: Any, alpha: int = 255) -> QColor:
        tid = safe_int(track_id, None)
        if tid is not None and int(tid) in self.overlay_id_colors:
            return self.tuple_qcolor(self.overlay_id_colors[int(tid)], alpha)
        bgr = track_color(track_id)
        return QColor(int(bgr[2]), int(bgr[1]), int(bgr[0]), int(alpha))

    def tuple_qcolor(self, color: Any, alpha: int = 255) -> QColor:
        if isinstance(color, QColor):
            out = QColor(color)
            out.setAlpha(int(alpha))
            return out
        if isinstance(color, (tuple, list)) and len(color) >= 3:
            return QColor(int(color[0]), int(color[1]), int(color[2]), int(alpha))
        return QColor(255, 255, 0, int(alpha))

    def item_rect(self, item: dict[str, Any]) -> QRectF | None:
        x = safe_float(item.get("x"), math.nan)
        y = safe_float(item.get("y"), math.nan)
        w = safe_float(item.get("w"), math.nan)
        h = safe_float(item.get("h"), math.nan)
        if not all(math.isfinite(value) for value in [x, y, w, h]):
            return None
        p1 = self.video_to_widget_float(x - w / 2.0, y - h / 2.0)
        p2 = self.video_to_widget_float(x + w / 2.0, y + h / 2.0)
        return QRectF(p1, p2).normalized()

    def class_qcolor(self, item: dict[str, Any]) -> QColor:
        if item.get('_preview_discarded'):
            return QColor(0, 0, 0)
        if item.get('_preview_key') and not item.get('detected', 1):
            return QColor(70, 130, 255)
        cls = str(item.get("class", "")).strip().lower()
        manual_status = str(item.get("manual_match_status", "")).strip().lower()
        binding_state = str(item.get("manual_binding_state", "")).strip().lower()
        if bool(
            (safe_int(item.get("merge_final_preview"), 0) == 1)
            or (safe_int(item.get("_bind_derived"), 0) == 1)
            or binding_state == "final"
            or manual_status == "matched_final"
        ):
            return QColor(255, 220, 0) if cls == "hornet" else QColor(35, 210, 80)
        detected = safe_int(item.get("detected"), 0) or 0
        source_text = str(item.get("source", "")).strip().lower()
        position_source_text = str(item.get("position_source", "")).strip().lower()
        manual_identity_text = str(item.get("manual_identity", "")).strip()
        if cls == "hornet":
            return QColor(255, 220, 0)
        if "interp" in source_text or "interp" in position_source_text:
            return QColor(70, 130, 255)
        if source_text == "manual_merge" and manual_identity_text and position_source_text not in {"auto", "auto_interp"}:
            return QColor(70, 130, 255)
        if detected == 0:
            return QColor(60, 130, 255)
        return QColor(35, 210, 80)

    def draw_outlined_text(self, painter: QPainter, pos: QPoint, text: str, fill: QColor, *, size: float, weight: int, outline: QColor | None = None, outline_width: float = 2, italic: bool = False) -> None:
        font = QFont()
        font.setPointSizeF(max(1.0, float(size)))
        font.setItalic(italic)
        weight_i = max(100, min(900, int(weight)))
        try:
            font.setWeight(QFont.Weight(weight_i))
        except Exception:
            font.setWeight(QFont.Weight.Bold if weight_i >= 600 else QFont.Weight.Normal)
        painter.setFont(font)
        device = painter.device()
        dpr = float(device.devicePixelRatioF())
        # Cache only untransformed, fully opaque draws: grouping dimmed strokes
        # would change how their overlapping alpha is composited.
        if painter.opacity() == 1.0 and painter.worldTransform().isIdentity():
            phase = (round((pos.x() * dpr) % 1, 4), round((pos.y() * dpr) % 1, 4))
            key = (text, font.key(), fill.rgba(), outline.rgba() if outline is not None else None,
                   float(outline_width), dpr, device.logicalDpiX(), device.logicalDpiY(),
                   painter.renderHints().value, phase)
            cached = self._outlined_text_cache.get(key)
            if cached is None:
                metrics = QFontMetricsF(font, device)
                bounds = metrics.boundingRect(text)
                if bounds.left() >= 99999 or bounds.top() >= 99999:
                    # Qt's offscreen font engine has no ink bounds for fallback glyphs.
                    bounds = QRectF(0, -metrics.ascent(), metrics.horizontalAdvance(text), metrics.height())
                padding = max(0, math.ceil(outline_width)) + 2 if outline is not None else 2
                left = math.floor((bounds.left() - padding) * dpr)
                top = math.floor((bounds.top() - padding) * dpr)
                width = max(1, math.ceil((bounds.right() + padding) * dpr) - left + 2)
                height = max(1, math.ceil((bounds.bottom() + padding) * dpr) - top + 2)
                if width * height * 4 <= 16 * 1024 * 1024:
                    layer = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
                    layer.setDevicePixelRatio(dpr)
                    layer.setDotsPerMeterX(round(device.logicalDpiX() / .0254))
                    layer.setDotsPerMeterY(round(device.logicalDpiY() / .0254))
                    layer.fill(Qt.GlobalColor.transparent)
                    baseline = QPointF((-left + phase[0]) / dpr, (-top + phase[1]) / dpr)
                    layer_painter = QPainter(layer)
                    try:
                        layer_painter.setRenderHints(painter.renderHints())
                        layer_painter.setFont(font)
                        self._draw_outlined_text(layer_painter, baseline, text, fill, outline, outline_width)
                    finally:
                        layer_painter.end()
                    cached = (layer, baseline)
                    self._outlined_text_cache[key] = cached
                    self._outlined_text_cache_bytes += layer.sizeInBytes()
                    while (len(self._outlined_text_cache) > 2048
                           or self._outlined_text_cache_bytes > 16 * 1024 * 1024):
                        _key, (old_image, _baseline) = self._outlined_text_cache.popitem(last=False)
                        self._outlined_text_cache_bytes -= old_image.sizeInBytes()
            if cached is not None:
                self._outlined_text_cache.move_to_end(key)
                painter.drawImage(QPointF(pos) - cached[1], cached[0])
                painter.setPen(fill)
                return
        self._draw_outlined_text(painter, pos, text, fill, outline, outline_width)

    @staticmethod
    def _draw_outlined_text(painter, pos, text, fill, outline, outline_width) -> None:
        if outline is not None and outline_width > 0:
            outline_w = float(outline_width)
            offset = max(1, int(math.ceil(outline_w)))
            painter.setPen(QPen(outline, outline_w))
            for dx, dy in [(-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, -1), (-1, 1), (1, 1)]:
                painter.drawText(pos + QPoint(dx * offset, dy * offset), text)
        painter.setPen(fill)
        painter.drawText(pos, text)

    def draw_marker_symbol(self, painter: QPainter, item: dict[str, Any], rect: QRectF, selected: bool) -> None:
        cls = str(item.get("class", "")).strip().lower()
        center = rect.center()
        merge_original = (safe_int(item.get("merge_original_preview"), 0) == 1)
        merge_final = bool(
            (safe_int(item.get("merge_final_preview"), 0) == 1)
            or (safe_int(item.get("_bind_derived"), 0) == 1)
            or str(item.get("manual_binding_state", "")).strip().lower() == "final"
            or str(item.get("manual_match_status", "")).strip().lower() == "matched_final"
        )
        radius = max(0.5, float(self.overlay_point_size) / 2.0) * (2.0 if merge_final else 1.0)
        outline = self.class_qcolor(item)
        if merge_original:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(0, 0, 0), max(1.0, self.overlay_box_thickness)))
            painter.drawEllipse(QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2))
            return
        manual_status = str(item.get("manual_match_status", "")).strip().lower()
        manual_matched = bool(
            manual_status in {"manual_hornet", "matched_preview"}
            or (safe_int(item.get("_binding_candidate_preview"), 0) == 1)
        )
        if manual_matched and not merge_final:
            painter.setPen(QPen(self.manual_identity_color(item, outline), max(1.0, self.overlay_box_thickness + 1.5)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(center.x() - radius - 5, center.y() - radius - 5, (radius + 5) * 2, (radius + 5) * 2))
        if selected:
            painter.setPen(QPen(outline, 3))
            painter.drawEllipse(QRectF(center.x() - radius - 4, center.y() - radius - 4, (radius + 4) * 2, (radius + 4) * 2))
        if self.overlay_point_fill:
            fill = self.track_qcolor(item.get("track_id"), self.overlay_point_fill_alpha) if self.overlay_point_fill_use_id else QColor(self.overlay_point_fill_color)
            fill.setAlpha(self.overlay_point_fill_alpha)
            painter.setBrush(fill)
        else:
            painter.setBrush(Qt.BrushStyle.NoBrush)
        if self.overlay_box_thickness <= 0:
            no_pen = QPen(outline)
            no_pen.setStyle(Qt.PenStyle.NoPen)
            painter.setPen(no_pen)
        else:
            painter.setPen(QPen(outline, self.overlay_box_thickness * (2.0 if merge_final else 1.0)))
        if cls == "hornet":
            if self.overlay_box_thickness > 0:
                painter.drawLine(QPointF(center.x() - radius, center.y() - radius), QPointF(center.x() + radius, center.y() + radius))
                painter.drawLine(QPointF(center.x() - radius, center.y() + radius), QPointF(center.x() + radius, center.y() - radius))
        else:
            painter.drawEllipse(QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2))

    def draw_vector_trails(self, painter: QPainter) -> None:
        if self._image is None:return
        self._update_rects()
        scale = self.display_scale()
        grouped_lines: dict[tuple[int, int, int, int, float, str], list[tuple[QPointF, QPointF]]] = {}
        for segment in self.overlay_trails:
            points = segment.get("points", [])
            if len(points) < 2:
                continue
            alpha = max(0, min(255, int(segment.get("alpha", 120))))
            color = self.tuple_qcolor(segment.get("color"), alpha) if "color" in segment else self.track_qcolor(segment.get("track_id"), alpha)
            thickness = max(0.0, float(segment.get("thickness", 1)))
            if thickness <= 0 or alpha <= 0:
                continue
            style = str(segment.get("style") or ("dot" if bool(segment.get("dotted", False)) else "solid")).strip().lower()
            key = (color.red(), color.green(), color.blue(), alpha, round(float(thickness), 3), style)
            bucket = grouped_lines.setdefault(key, [])
            offset = float(segment.get('offset',0))
            for left, right in zip(points[:-1], points[1:]):
                p1 = QPointF(self._draw_rect.x()+float(left[0])*scale,self._draw_rect.y()+float(left[1])*scale)
                p2 = QPointF(self._draw_rect.x()+float(right[0])*scale,self._draw_rect.y()+float(right[1])*scale)
                length = math.hypot(float(right[0])-float(left[0]),float(right[1])-float(left[1]))
                bucket.append((p1, p2, offset*scale))
                offset += length
        for (red, green, blue, alpha, thickness, style), lines in grouped_lines.items():
            if not lines:
                continue
            layer = QImage(self.size(), QImage.Format.Format_ARGB32_Premultiplied)
            layer.fill(Qt.GlobalColor.transparent)
            layer_painter = QPainter(layer)
            layer_painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            opaque_color = QColor(int(red), int(green), int(blue), 255)
            for p1, p2, offset in lines:
                self.draw_styled_line(layer_painter, p1, p2, opaque_color, float(thickness), style, offset=offset)
            layer_painter.end()
            painter.save()
            painter.setOpacity(float(alpha) / 255.0)
            painter.drawImage(0, 0, layer)
            painter.restore()

    def draw_styled_line(
        self,
        painter: QPainter,
        p1: QPoint,
        p2: QPoint,
        color: QColor,
        thickness: float,
        style: str,
        *, offset: float = 0.,
    ) -> None:
        def make_pen(pen_style: Qt.PenStyle) -> QPen:
            pen = QPen(color, thickness, pen_style)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            if pen_style != Qt.PenStyle.SolidLine:pen.setDashOffset(offset/max(thickness,.001))
            return pen

        if "wave" in style or "wavy" in style:
            painter.setPen(make_pen(Qt.PenStyle.SolidLine))
            points = wave_points((p1.x(),p1.y()),(p2.x(),p2.y()),thickness,offset)
            painter.drawPolyline(QPolygonF([QPointF(float(x),float(y)) for x,y in points]))
            return
        if "dashdot" in style:
            pen_style = Qt.PenStyle.DashDotLine
        elif "dash" in style:
            pen_style = Qt.PenStyle.DashLine
        elif "dot" in style:
            pen_style = Qt.PenStyle.DotLine
        else:
            pen_style = Qt.PenStyle.SolidLine
        painter.setPen(make_pen(pen_style))
        painter.drawLine(p1, p2)

    def manual_point_color(self, point: dict[str, Any]) -> QColor:
        name = str(point.get("name", "")).strip()
        if name and name in getattr(self, "overlay_manual_id_colors", {}):
            return self.tuple_qcolor(self.overlay_manual_id_colors[name])
        seed = sum(ord(ch) for ch in name)
        if not seed:
            idx = safe_int(point.get("track_index"), None)
            seed = int(idx or 0)
        bgr = track_color(800000 + int(seed or 0))
        return QColor(int(bgr[2]), int(bgr[1]), int(bgr[0]))

    def manual_identity_color(self, item: dict[str, Any], fallback: QColor) -> QColor:
        name = str(item.get("manual_identity") or item.get("manual_track_name") or "").strip()
        if name and name in getattr(self, "overlay_manual_id_colors", {}):
            return self.tuple_qcolor(self.overlay_manual_id_colors[name])
        return QColor(fallback)

    def manual_point_key(self, point: dict[str, Any]) -> tuple[str, int | None, int | None]:
        return (
            str(point.get("name", "")).strip(),
            safe_int(point.get("frame"), None),
            safe_int(point.get("point_order"), None),
        )

    def draw_manual_points(self, painter: QPainter) -> None:
        for point in self.overlay_manual_points:
            x = safe_float(point.get("x"), math.nan)
            y = safe_float(point.get("y"), math.nan)
            if not math.isfinite(x) or not math.isfinite(y):
                continue
            pos = self.video_to_widget_float(float(x), float(y))
            cls = str(point.get("class", "")).strip().lower()
            size = 8
            if self.manual_point_key(point) in self.overlay_selected_manual_keys:
                radius = max(12, int(round(size * 1.65)))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(0, 0, 0), 5))
                painter.drawEllipse(QRectF(pos.x() - radius, pos.y() - radius, radius * 2, radius * 2))
                painter.setPen(QPen(QColor(255, 255, 255), 3))
                painter.drawEllipse(QRectF(pos.x() - radius, pos.y() - radius, radius * 2, radius * 2))
            if cls == "hornet":
                color = self.manual_point_color(point)
                if not self.overlay_geometry_rasterized:
                    painter.setPen(QPen(QColor(0, 0, 0), 5))
                    painter.drawLine(QPointF(pos.x() - size, pos.y() - size), QPointF(pos.x() + size, pos.y() + size))
                    painter.drawLine(QPointF(pos.x() - size, pos.y() + size), QPointF(pos.x() + size, pos.y() - size))
                    painter.setPen(QPen(QColor(255, 255, 255), 3))
                    painter.drawLine(QPointF(pos.x() - size, pos.y() - size), QPointF(pos.x() + size, pos.y() + size))
                    painter.drawLine(QPointF(pos.x() - size, pos.y() + size), QPointF(pos.x() + size, pos.y() - size))
                    painter.setPen(QPen(color, 1.5))
                    painter.drawLine(QPointF(pos.x() - size, pos.y() - size), QPointF(pos.x() + size, pos.y() + size))
                    painter.drawLine(QPointF(pos.x() - size, pos.y() + size), QPointF(pos.x() + size, pos.y() - size))
                text_color = color
            else:
                color = self.manual_point_color(point)
                if not self.overlay_geometry_rasterized:
                    painter.setPen(QPen(QColor(0, 0, 0), 5))
                    painter.drawLine(QPointF(pos.x() - size, pos.y()), QPointF(pos.x() + size, pos.y()))
                    painter.drawLine(QPointF(pos.x(), pos.y() - size), QPointF(pos.x(), pos.y() + size))
                    painter.setPen(QPen(QColor(255, 255, 255), 3))
                    painter.drawLine(QPointF(pos.x() - size, pos.y()), QPointF(pos.x() + size, pos.y()))
                    painter.drawLine(QPointF(pos.x(), pos.y() - size), QPointF(pos.x(), pos.y() + size))
                    painter.setPen(QPen(color, 1.5))
                    painter.drawLine(QPointF(pos.x() - size, pos.y()), QPointF(pos.x() + size, pos.y()))
                    painter.drawLine(QPointF(pos.x(), pos.y() - size), QPointF(pos.x(), pos.y() + size))
                text_color = color
            name = str(point.get("name", "")).strip()
            if name and self.overlay_show_ids:
                self.draw_outlined_text(
                    painter,
                    QPoint(int(pos.x()) + 8, int(pos.y()) - 7),
                    name[:24],
                    text_color,
                    size=max(8.0, self.overlay_id_font_size * 0.85),
                    weight=500,
                    outline=QColor(0, 0, 0),
                    outline_width=max(1.0, self.overlay_id_outline_width),
                )

    def draw_selection_arrow(self, painter: QPainter) -> None:
        if self.selection_arrow_target is None:
            return
        x, y = self.selection_arrow_target
        if not (math.isfinite(float(x)) and math.isfinite(float(y))):
            return
        target_key = (round(float(x), 3), round(float(y), 3))
        if self.selection_arrow_last_target != target_key:
            self.selection_arrow_last_target = target_key
            self.selection_arrow_visible_since = None
        target = self.video_to_widget_float(float(x), float(y))
        viewport = QRectF(self.rect()).intersected(self._draw_rect)
        # Selection can legitimately point beyond the original image bounds
        # after camera-canvas expansion or pan/zoom. Visibility is determined
        # by the current viewport, not by the source image rectangle.
        visible = viewport.contains(target)
        now = time.monotonic()
        if not self.selection_arrow_always:
            if visible:
                if self.selection_arrow_visible_since is None:
                    self.selection_arrow_visible_since = now
                    QTimer.singleShot(1100, self.update)
                elif now - float(self.selection_arrow_visible_since) > 1.0:
                    return
            else:
                self.selection_arrow_visible_since = None
        else:
            self.selection_arrow_visible_since = None
        center = QPointF(self.rect().center())
        dx = float(target.x() - center.x())
        dy = float(target.y() - center.y())
        length = math.hypot(dx, dy)
        if length < 2:
            return
        unit_x = dx / length
        unit_y = dy / length
        start = QPointF(center.x() + unit_x * 18.0, center.y() + unit_y * 18.0)
        end = QPointF(target.x() - unit_x * 14.0, target.y() - unit_y * 14.0)
        rect = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        if not rect.contains(end):
            candidates: list[QPointF] = []
            if abs(unit_x) > 1e-6:
                for x_edge in [rect.left(), rect.right()]:
                    t = (x_edge - start.x()) / unit_x
                    y_edge = start.y() + unit_y * t
                    if t > 0 and rect.top() <= y_edge <= rect.bottom():
                        candidates.append(QPointF(x_edge, y_edge))
            if abs(unit_y) > 1e-6:
                for y_edge in [rect.top(), rect.bottom()]:
                    t = (y_edge - start.y()) / unit_y
                    x_edge = start.x() + unit_x * t
                    if t > 0 and rect.left() <= x_edge <= rect.right():
                        candidates.append(QPointF(x_edge, y_edge))
            if candidates:
                end = min(candidates, key=lambda point: math.hypot(point.x() - target.x(), point.y() - target.y()))
        angle = math.atan2(float(end.y() - start.y()), float(end.x() - start.x()))
        head_len = 24.0
        head_angle = math.radians(28)
        p_left = QPointF(end.x() - head_len * math.cos(angle - head_angle), end.y() - head_len * math.sin(angle - head_angle))
        p_right = QPointF(end.x() - head_len * math.cos(angle + head_angle), end.y() - head_len * math.sin(angle + head_angle))
        for color, width in [(QColor(0, 0, 0, 230), 8), (QColor(255, 255, 255, 245), 4)]:
            painter.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(start, end)
            painter.drawLine(end, p_left)
            painter.drawLine(end, p_right)

    def draw_camera_motion_marker(self, painter: QPainter) -> None:
        if not self.overlay_show_camera_marker or not self.overlay_camera_markers:
            return
        for marker in self.overlay_camera_markers:
            idx = safe_int(marker.get("index"), None)
            x = safe_float(marker.get("x"), math.nan)
            y = safe_float(marker.get("y"), math.nan)
            if not math.isfinite(x) or not math.isfinite(y):
                continue
            pos = self.video_to_widget_float(float(x), float(y))
            radius = 8
            color = self.tuple_qcolor(marker.get("color", (0, 255, 255)), 235)
            if idx is not None and self.selected_camera_anchor_index == int(idx):
                fill = QColor(color)
                fill.setAlpha(80)
                painter.setBrush(fill)
                painter.setPen(QPen(color, 2))
                painter.drawEllipse(QRectF(pos.x() - radius - 10, pos.y() - radius - 10, (radius + 10) * 2, (radius + 10) * 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(0, 0, 0, 230), 4))
            painter.drawEllipse(QRectF(pos.x() - radius, pos.y() - radius, radius * 2, radius * 2))
            painter.drawLine(QPointF(pos.x() - radius - 4, pos.y()), QPointF(pos.x() + radius + 4, pos.y()))
            painter.drawLine(QPointF(pos.x(), pos.y() - radius - 4), QPointF(pos.x(), pos.y() + radius + 4))
            painter.setPen(QPen(color, 2))
            painter.drawEllipse(QRectF(pos.x() - radius, pos.y() - radius, radius * 2, radius * 2))
            painter.drawLine(QPointF(pos.x() - radius - 4, pos.y()), QPointF(pos.x() + radius + 4, pos.y()))
            painter.drawLine(QPointF(pos.x(), pos.y() - radius - 4), QPointF(pos.x(), pos.y() + radius + 4))
            label = str(marker.get("label", "Cam anchor")).strip() or "Cam anchor"
            self.draw_outlined_text(
                painter,
                QPoint(int(pos.x()) + 10, int(pos.y()) - 8),
                label,
                color,
                size=max(8.0, self.overlay_id_font_size * 0.85),
                weight=600,
                outline=QColor(0, 0, 0),
                outline_width=max(1.0, self.overlay_id_outline_width),
            )

    def hit_camera_anchor_marker(self, pos: QPoint) -> int | None:
        if self.camera_anchor_select_locked or not self.overlay_camera_markers:
            return None
        best_idx = None
        best_dist = 1.0e9
        for marker in self.overlay_camera_markers:
            idx = safe_int(marker.get("index"), None)
            x = safe_float(marker.get("x"), math.nan)
            y = safe_float(marker.get("y"), math.nan)
            if idx is None or not math.isfinite(x) or not math.isfinite(y):
                continue
            point = self.video_to_widget_float(float(x), float(y))
            dist = math.hypot(float(point.x() - pos.x()), float(point.y() - pos.y()))
            if dist <= 18 and dist < best_dist:
                best_idx = int(idx)
                best_dist = dist
        return best_idx

    def draw_vector_annotations(self, painter: QPainter) -> None:
        self.draw_vector_trails(painter)
        self.draw_manual_points(painter)
        if self.overlay_items:
            self._update_rects()
            dpr = float(painter.device().devicePixelRatioF())
            key = (self.width(), self.height(), dpr, painter.device().logicalDpiX(),
                   painter.device().logicalDpiY(), painter.renderHints(), self._draw_rect.getRect(),
                   self.overlay_marker_mode, self.overlay_geometry_rasterized)
            cached = self._vector_box_cache
            if cached is None or cached[0] != key:
                layer = QImage(max(1, math.ceil(self.width() * dpr)),
                               max(1, math.ceil(self.height() * dpr)),
                               QImage.Format.Format_ARGB32_Premultiplied)
                layer.setDevicePixelRatio(dpr)
                layer.setDotsPerMeterX(round(painter.device().logicalDpiX() / .0254))
                layer.setDotsPerMeterY(round(painter.device().logicalDpiY() / .0254))
                layer.fill(Qt.GlobalColor.transparent)
                layer_painter = QPainter(layer)
                try:
                    layer_painter.setRenderHints(painter.renderHints())
                    self.draw_vector_boxes(layer_painter)
                finally:
                    layer_painter.end()
                self._vector_box_cache = (key, layer)
            painter.drawImage(QPointF(0, 0), self._vector_box_cache[1])
        painter.setOpacity(1.0)
        self.draw_selection_arrow(painter)

    def draw_vector_boxes(self, painter: QPainter) -> None:
        # The current frame's boxes/text are unchanged by pending-box movement.
        # Keep trails and transient markers outside this single-frame cache.
        for item in self.overlay_items:
            rect = self.item_rect(item)
            if rect is None:
                continue
            uid = str(item.get("_review_uid") or item.get("row_uid") or "")
            selected = bool(uid and uid in self.overlay_selected_uids)
            color = self.class_qcolor(item)
            if item.get('_preview_discarded'):
                color = QColor(0,0,0)
            elif item.get('Source') and not item.get('detected',1):
                color = QColor(70,130,255)
            painter.setOpacity(0.3 if item.get('_preview_dim') else 1.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.overlay_marker_mode == "point":
                if selected or not self.overlay_geometry_rasterized:
                    self.draw_marker_symbol(painter, item, rect, selected)
                if (safe_int(item.get("merge_original_preview"), 0) == 1):
                    if self.overlay_show_ids:
                        self.draw_outlined_text(
                            painter,
                            rect.bottomRight().toPoint() + QPoint(2, 16),
                            display_track_id(item.get("track_id")),
                            QColor(0, 0, 0),
                            size=self.overlay_id_font_size,
                            weight=self.overlay_id_font_weight,
                            outline=QColor(255, 255, 255, 220),
                            outline_width=max(0.5, self.overlay_id_outline_width),
                            italic=item.get('Source') == 'Raw' or bool(item.get('_raw_id_label', False)),
                        )
                    continue
                if self.overlay_show_ids:
                    id_color = QColor(0,0,0) if item.get('_preview_discarded') else self.track_qcolor(item.get("track_id"))
                    text = display_track_id(item.get("track_id")) + str(item.get("_lab_marker", ""))
                    self.draw_outlined_text(
                        painter,
                        rect.bottomLeft().toPoint() + QPoint(0, 16),
                        text,
                        id_color,
                        size=self.overlay_id_font_size,
                        weight=self.overlay_id_font_weight,
                        outline=self.overlay_id_outline_color,
                        outline_width=self.overlay_id_outline_width,
                        italic=item.get('Source') == 'Raw' or bool(item.get('_raw_id_label', False)),
                    )
                continue
            if self.overlay_marker_mode == "none":
                if selected:
                    selected_fill = QColor(color)
                    selected_fill.setAlpha(SELECTED_BOX_FILL_ALPHA)
                    painter.fillRect(rect, selected_fill)
                    painter.setPen(QPen(color, 3))
                    painter.drawRect(rect)
                if self.overlay_show_ids:
                    id_color = QColor(0,0,0) if item.get('_preview_discarded') else self.track_qcolor(item.get("track_id"))
                    text = display_track_id(item.get("track_id")) + str(item.get("_lab_marker", ""))
                    self.draw_outlined_text(
                        painter,
                        rect.bottomLeft().toPoint() + QPoint(0, 16),
                        text,
                        id_color,
                        size=self.overlay_id_font_size,
                        weight=self.overlay_id_font_weight,
                        outline=self.overlay_id_outline_color,
                        outline_width=self.overlay_id_outline_width,
                        italic=item.get('Source') == 'Raw' or bool(item.get('_raw_id_label', False)),
                    )
                continue
            merge_original = (safe_int(item.get("merge_original_preview"), 0) == 1)
            merge_final = bool(
                (safe_int(item.get("merge_final_preview"), 0) == 1)
                or (safe_int(item.get("_bind_derived"), 0) == 1)
                or str(item.get("manual_binding_state", "")).strip().lower() == "final"
                or str(item.get("manual_match_status", "")).strip().lower() == "matched_final"
            )
            if merge_original:
                if not self.overlay_geometry_rasterized:
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.setPen(QPen(QColor(0, 0, 0), max(1.0, self.overlay_box_thickness)))
                    painter.drawRect(rect)
                    if self.overlay_show_ids:
                        self.draw_outlined_text(
                            painter,
                            rect.bottomRight().toPoint() + QPoint(2, 16),
                            display_track_id(item.get("track_id")),
                            QColor(0, 0, 0),
                            size=self.overlay_id_font_size,
                            weight=self.overlay_id_font_weight,
                            outline=QColor(255, 255, 255, 220),
                            outline_width=max(0.5, self.overlay_id_outline_width),
                            italic=item.get('Source') == 'Raw' or bool(item.get('_raw_id_label', False)),
                        )
                continue
            if selected:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                selected_fill = QColor(color)
                selected_fill.setAlpha(SELECTED_BOX_FILL_ALPHA)
                painter.fillRect(rect, selected_fill)
                painter.setPen(QPen(color, 3))
                painter.drawRect(rect)
            if self.overlay_geometry_rasterized:
                if self.overlay_show_confidence:
                    conf = safe_float(item.get("confidence"), math.nan)
                    if math.isfinite(conf) and (safe_int(item.get("detected"), 0) or 0) == 1:
                        painter.setPen(color)
                        painter.drawText(rect.topLeft() + QPoint(0, -3), f"{conf:.2f}%")
                if self.overlay_show_ids:
                    id_color = QColor(0,0,0) if item.get('_preview_discarded') else self.track_qcolor(item.get("track_id"))
                    text = display_track_id(item.get("track_id")) + str(item.get("_lab_marker", ""))
                    self.draw_outlined_text(
                        painter,
                        rect.bottomLeft().toPoint() + QPoint(0, 16),
                        text,
                        id_color,
                        size=self.overlay_id_font_size,
                        weight=self.overlay_id_font_weight,
                        outline=self.overlay_id_outline_color,
                        outline_width=self.overlay_id_outline_width,
                        italic=item.get('Source') == 'Raw' or bool(item.get('_raw_id_label', False)),
                    )
                continue
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.overlay_box_thickness > 0 and safe_int(item.get("is_first_frame"), 0):
                painter.setPen(QPen(QColor(0, 240, 240), 2))
                painter.drawRect(rect.adjusted(-2, -2, 2, 2))
            if self.overlay_box_thickness > 0 and safe_int(item.get("is_last_frame"), 0):
                painter.setPen(QPen(QColor(0, 0, 0), max(3.0, self.overlay_box_thickness + 2.0)))
                painter.drawRect(rect.adjusted(2, 2, -2, -2))
            if self.overlay_box_thickness > 0:
                manual_status = str(item.get("manual_match_status", "")).strip().lower()
                manual_matched = bool(
                    merge_final
                    or manual_status == "manual_hornet"
                    or manual_status == "matched_preview"
                    or (safe_int(item.get("_binding_candidate_preview"), 0) == 1)
                )
                display_thickness = self.overlay_box_thickness * (2.0 if manual_matched else 1.0)
                painter.setPen(QPen(color, display_thickness))
                painter.drawRect(rect)
                if manual_matched:
                    diagonal_color = color if merge_final else self.manual_identity_color(item, color)
                    diagonal_thickness = (
                        display_thickness
                        if merge_final
                        else max(1.0, self.overlay_box_thickness * 2.0)
                    )
                    painter.setPen(QPen(diagonal_color, diagonal_thickness))
                    painter.drawLine(rect.topLeft(), rect.bottomRight())
                    painter.drawLine(rect.bottomLeft(), rect.topRight())
            if self.overlay_show_confidence:
                conf = safe_float(item.get("confidence"), math.nan)
                if math.isfinite(conf) and (safe_int(item.get("detected"), 0) or 0) == 1:
                    painter.setPen(color)
                    painter.drawText(rect.topLeft() + QPoint(0, -3), f"{conf:.2f}%")
            if self.overlay_show_ids:
                id_color = QColor(0,0,0) if item.get('_preview_discarded') else self.track_qcolor(item.get("track_id"))
                text = display_track_id(item.get("track_id")) + str(item.get("_lab_marker", ""))
                self.draw_outlined_text(
                    painter,
                    rect.bottomLeft().toPoint() + QPoint(0, 16),
                    text,
                    id_color,
                    size=self.overlay_id_font_size,
                    weight=self.overlay_id_font_weight,
                    outline=self.overlay_id_outline_color,
                    outline_width=self.overlay_id_outline_width,
                    italic=item.get('Source') == 'Raw' or bool(item.get('_raw_id_label', False)),
                )
        painter.setOpacity(1.0)

    def display_scale(self) -> float:
        if self._image is None or self._image.width() <= 0:
            return 1.0
        self._update_rects()
        return float(self._draw_rect.width()) / float(max(1, self._image.width()))

    def nice_cm_step(self, screen_px_per_cm: float) -> float:
        for step in [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]:
            if step * screen_px_per_cm >= self.overlay_axis_tick_min_spacing:
                return float(step)
        return 1000.0

    def metric_axis_ticks(
        self,
        hx: float,
        hy: float,
        width: float,
        height: float,
    ) -> tuple[float, list[tuple[float, float]], list[tuple[float, float]]]:
        """Return non-uniform X/Y tick pixels and signed centimetre labels."""
        fallback = safe_float(
            self.overlay_video_info.get("scale") or self.overlay_video_info.get("scale_px_per_cm"),
            math.nan,
        )
        calibration = normalize_calibration(
            self.overlay_video_info.get("scale_calibration"),
            fallback,
        )
        if calibration is None:
            return math.nan, [], []
        local = calibration_local_scale(calibration, hx, hy, fallback)
        if not math.isfinite(local) or local <= 0:
            local = calibration_mean_scale(calibration, fallback)
        if not math.isfinite(local) or local <= 0:
            return math.nan, [], []
        step_cm = self.nice_cm_step(local * max(1.0e-9, self.display_scale()))
        if not isinstance(calibration, dict):
            step_px = step_cm * float(calibration)
            n_left = int(math.ceil((0.0 - hx) / step_px))
            n_right = int(math.floor((float(width) - hx) / step_px))
            x_ticks = [(hx + n * step_px, n * step_cm) for n in range(n_left, n_right + 1) if n != 0]
            n_top = int(math.ceil((0.0 - hy) / step_px))
            n_bottom = int(math.floor((float(height) - hy) / step_px))
            # Image Y increases downward; displayed experimental Y increases upward.
            y_ticks = [(hy + n * step_px, -n * step_cm) for n in range(n_top, n_bottom + 1) if n != 0]
            return step_cm, x_ticks, y_ticks

        left_cm = axis_offset_cm(calibration, hx, 0.0, hy, horizontal=True)
        right_cm = axis_offset_cm(calibration, hx, float(width), hy, horizontal=True)
        top_down_cm = axis_offset_cm(calibration, hy, 0.0, hx, horizontal=False)
        bottom_down_cm = axis_offset_cm(calibration, hy, float(height), hx, horizontal=False)
        x_ticks: list[tuple[float, float]] = []
        y_ticks: list[tuple[float, float]] = []
        if math.isfinite(left_cm) and math.isfinite(right_cm):
            n_left = int(math.ceil(min(left_cm, right_cm) / step_cm))
            n_right = int(math.floor(max(left_cm, right_cm) / step_cm))
            for n in range(n_left, n_right + 1):
                if n == 0:
                    continue
                target = float(n * step_cm)
                px = axis_pixel_for_offset_cm(
                    calibration, hx, target, hy, 0.0, float(width), horizontal=True
                )
                if math.isfinite(px):
                    x_ticks.append((float(px), target))
        if math.isfinite(top_down_cm) and math.isfinite(bottom_down_cm):
            n_min = int(math.ceil(min(top_down_cm, bottom_down_cm) / step_cm))
            n_max = int(math.floor(max(top_down_cm, bottom_down_cm) / step_cm))
            for n in range(n_min, n_max + 1):
                if n == 0:
                    continue
                down_target = float(n * step_cm)
                py = axis_pixel_for_offset_cm(
                    calibration, hy, down_target, hx, 0.0, float(height), horizontal=False
                )
                if math.isfinite(py):
                    y_ticks.append((float(py), -down_target))
        return step_cm, x_ticks, y_ticks

    def set_scale_bar_overlay(
        self,
        bars: list[dict[str, Any]] | None,
        *,
        visible: bool = True,
        angles: list[dict[str, Any]] | None = None,
    ) -> None:
        self.scale_bar_overlay = [dict(bar) for bar in list(bars or [])]
        self.scale_bar_overlay_visible = bool(visible and self.scale_bar_overlay)
        self.scale_angle_overlay = [dict(item) for item in list(angles or [])]
        self.update()

    def set_metric_grid_overlay(
        self,
        polylines: list[list[list[float]]] | None,
        *,
        visible: bool,
        style: dict[str, Any] | None = None,
    ) -> None:
        self.metric_grid_overlay = [
            [[float(p[0]), float(p[1])] for p in line if isinstance(p, (list, tuple)) and len(p) >= 2]
            for line in list(polylines or [])
        ]
        self.metric_grid_overlay = [line for line in self.metric_grid_overlay if len(line) >= 2]
        self.metric_grid_overlay_visible = bool(visible and self.metric_grid_overlay)
        self.metric_grid_style = dict(style or {})
        self.update()

    def draw_metric_grid_overlay(self, painter: QPainter) -> None:
        if not self.metric_grid_overlay_visible or self._image is None:
            return
        style = dict(self.metric_grid_style or {})
        color_raw = style.get("color", (255, 255, 255))
        try:
            color = QColor(int(color_raw[0]), int(color_raw[1]), int(color_raw[2]))
        except Exception:
            color = QColor(255, 255, 255)
        color.setAlpha(max(0, min(255, safe_int(style.get("alpha"), 120) or 120)))
        width = max(0.1, safe_float(style.get("width"), 1.0))
        outline = max(0.0, safe_float(style.get("outline_width"), 0.0))
        name = str(style.get("style", "solid") or "solid").lower()
        pen_style = {
            "dash": Qt.PenStyle.DashLine,
            "dashed": Qt.PenStyle.DashLine,
            "dot": Qt.PenStyle.DotLine,
            "dotted": Qt.PenStyle.DotLine,
            "dash-dot": Qt.PenStyle.DashDotLine,
            "dashdot": Qt.PenStyle.DashDotLine,
        }.get(name, Qt.PenStyle.SolidLine)
        for raw_line in self.metric_grid_overlay:
            pts = [self.video_to_widget_float(float(p[0]), float(p[1])) for p in raw_line]
            if len(pts) < 2:
                continue
            if outline > 0:
                painter.setPen(QPen(QColor(0, 0, 0, color.alpha()), width + 2.0 * outline, pen_style))
                for a, b in zip(pts[:-1], pts[1:]):
                    painter.drawLine(a, b)
            painter.setPen(QPen(color, width, pen_style))
            for a, b in zip(pts[:-1], pts[1:]):
                painter.drawLine(a, b)

    def draw_scale_bar_overlay(self, painter: QPainter) -> None:
        if not self.scale_bar_overlay_visible or self._image is None:
            return
        blue = QColor(0, 0, 255)
        for bar in self.scale_bar_overlay:
            points = [
                (safe_float(point[0], math.nan), safe_float(point[1], math.nan))
                for point in list(bar.get("points", []) or [])
                if isinstance(point, (list, tuple)) and len(point) >= 2
            ]
            points = [point for point in points if math.isfinite(point[0]) and math.isfinite(point[1])]
            if len(points) < 2:
                continue
            widget_points = [self.video_to_widget_float(x, y) for x, y in points]
            first, last = widget_points[0], widget_points[-1]
            dx = float(last.x() - first.x())
            dy = float(last.y() - first.y())
            length = max(1.0, math.hypot(dx, dy))
            ux, uy = dx / length, dy / length
            nx, ny = -uy, ux

            if bool(bar.get("selected_line", False)):
                # White semi-transparent capsule outline: rectangle sides plus
                # semicircular ends.  Its width is deliberately smaller than
                # the 20-px selected-point halo.
                half = 7.0
                outline_pts: list[QPointF] = []
                theta = math.atan2(uy, ux)
                # start at first + normal, follow upper side to last + normal
                outline_pts.append(QPointF(first.x()+nx*half, first.y()+ny*half))
                outline_pts.append(QPointF(last.x()+nx*half, last.y()+ny*half))
                for a in np.linspace(theta + math.pi/2, theta - math.pi/2, 13):
                    outline_pts.append(QPointF(last.x()+math.cos(a)*half, last.y()+math.sin(a)*half))
                outline_pts.append(QPointF(first.x()-nx*half, first.y()-ny*half))
                for a in np.linspace(theta - math.pi/2, theta + math.pi/2, 13):
                    outline_pts.append(QPointF(first.x()+math.cos(a)*half, first.y()+math.sin(a)*half))
                painter.setPen(QPen(QColor(255,255,255,128), 2.0, Qt.PenStyle.SolidLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                for a,b in zip(outline_pts, outline_pts[1:]+outline_pts[:1]):
                    painter.drawLine(a,b)

            painter.setPen(QPen(blue, 3.0, Qt.PenStyle.SolidLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for left, right in zip(widget_points[:-1], widget_points[1:]):
                painter.drawLine(left, right)

            # Ticks and tick numbers use only the +normal side.  Compared with
            # the old symmetric ticks, visible length and stroke width are 2x.
            for tick in list(bar.get("ticks", []) or []):
                raw = tick.get("point") if isinstance(tick, dict) else None
                if not isinstance(raw, (list, tuple)) or len(raw) < 2:
                    continue
                tx, ty = safe_float(raw[0], math.nan), safe_float(raw[1], math.nan)
                if not (math.isfinite(tx) and math.isfinite(ty)):
                    continue
                point = self.video_to_widget_float(tx, ty)
                major = bool(tick.get("major", False))
                tick_len = 32.0 if major else 20.0
                thickness = 4.0 if major else 2.0
                painter.setPen(QPen(blue, thickness, Qt.PenStyle.SolidLine))
                painter.drawLine(
                    QPointF(point.x(), point.y()),
                    QPointF(point.x() + nx * tick_len, point.y() + ny * tick_len),
                )
                label = str(tick.get("label", "") or "").strip()
                if major and label:
                    label_pos = QPoint(
                        int(round(point.x() + nx * (tick_len + 6.0) + 2.0)),
                        int(round(point.y() + ny * (tick_len + 6.0) + 2.0)),
                    )
                    self.draw_outlined_text(
                        painter, label_pos, label, blue, size=9, weight=500,
                        outline=QColor(255, 255, 255, 210), outline_width=1,
                    )

            # Known segment lengths are shown on the opposite side as a
            # dimension annotation: |<->| plus its entered centimetre value.
            for dim in list(bar.get("dimensions", []) or []):
                r0, r1 = dim.get("p0"), dim.get("p1")
                if not (isinstance(r0,(list,tuple)) and len(r0)>=2 and isinstance(r1,(list,tuple)) and len(r1)>=2):
                    continue
                w0=self.video_to_widget_float(float(r0[0]),float(r0[1]))
                w1=self.video_to_widget_float(float(r1[0]),float(r1[1]))
                off=18.0
                d0=QPointF(w0.x()-nx*off,w0.y()-ny*off)
                d1=QPointF(w1.x()-nx*off,w1.y()-ny*off)
                ddx=float(d1.x()-d0.x()); ddy=float(d1.y()-d0.y()); dn=max(1e-9,math.hypot(ddx,ddy))
                dux,duy=ddx/dn,ddy/dn
                dnx,dny=-duy,dux
                painter.setPen(QPen(blue,1.5,Qt.PenStyle.SolidLine))
                painter.drawLine(d0,d1)
                cap=5.0
                painter.drawLine(QPointF(d0.x()-dnx*cap,d0.y()-dny*cap),QPointF(d0.x()+dnx*cap,d0.y()+dny*cap))
                painter.drawLine(QPointF(d1.x()-dnx*cap,d1.y()-dny*cap),QPointF(d1.x()+dnx*cap,d1.y()+dny*cap))
                ah=6.0; aw=3.0
                painter.drawLine(d0,QPointF(d0.x()+dux*ah+dnx*aw,d0.y()+duy*ah+dny*aw))
                painter.drawLine(d0,QPointF(d0.x()+dux*ah-dnx*aw,d0.y()+duy*ah-dny*aw))
                painter.drawLine(d1,QPointF(d1.x()-dux*ah+dnx*aw,d1.y()-duy*ah+dny*aw))
                painter.drawLine(d1,QPointF(d1.x()-dux*ah-dnx*aw,d1.y()-duy*ah-dny*aw))
                label=str(dim.get("label","") or "")
                if label:
                    mid=QPoint(int(round((d0.x()+d1.x())/2-dnx*10)),int(round((d0.y()+d1.y())/2-dny*10)))
                    self.draw_outlined_text(
                        painter,mid,label,blue,size=9,weight=500,
                        outline=QColor(255,255,255,210),outline_width=1,
                    )

            selected = safe_int(bar.get("selected_point"), None)
            for index, point in enumerate(widget_points):
                if selected is not None and int(index) == int(selected):
                    painter.save()
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(255, 255, 255, 128))
                    painter.drawEllipse(QRectF(point.x() - 10, point.y() - 10, 20, 20))
                    painter.restore()
                painter.setPen(QPen(blue, 2.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QRectF(point.x() - 6, point.y() - 6, 12, 12))
        for angle in self.scale_angle_overlay:
            raw_curve = list(angle.get("curve", []) or [])
            curve = [
                self.video_to_widget_float(float(p[0]), float(p[1]))
                for p in raw_curve
                if isinstance(p, (list, tuple)) and len(p) >= 2
            ]
            if len(curve) >= 2:
                painter.setPen(QPen(QColor(255, 255, 255, 220), 1.0, Qt.PenStyle.SolidLine))
                for a, b in zip(curve[:-1], curve[1:]):
                    painter.drawLine(a, b)
            label_raw = angle.get("label_point")
            label = str(angle.get("label", "") or "")
            if isinstance(label_raw, (list, tuple)) and len(label_raw) >= 2 and label:
                wp = self.video_to_widget_float(float(label_raw[0]), float(label_raw[1]))
                self.draw_outlined_text(
                    painter, QPoint(int(round(wp.x())), int(round(wp.y()))), label,
                    QColor(255, 255, 255), size=10, weight=600,
                    outline=QColor(0, 0, 0, 210), outline_width=1,
                )

    def draw_coordinate_axes(self, painter: QPainter) -> None:
        origin_point = self.axis_preview_point or self.axis_origin_point or self.hive_point
        if (not self.overlay_show_axes and self.axis_preview_point is None) or origin_point is None or self._image is None:
            return
        hx, hy = float(origin_point[0]), float(origin_point[1])
        width = max(1, self._image.width())
        height = max(1, self._image.height())
        x_left = self.video_to_widget_float(0, hy)
        x_right = self.video_to_widget_float(width, hy)
        y_top = self.video_to_widget_float(hx, 0)
        y_bottom = self.video_to_widget_float(hx, height)
        axis_color = QColor(self.overlay_axis_color)
        axis_color.setAlpha(self.overlay_axis_alpha)
        label_color = QColor(self.overlay_axis_label_color)
        label_color.setAlpha(self.overlay_axis_alpha)
        if self.overlay_axis_width > 0 and self.overlay_axis_outline_width > 0:
            painter.setPen(QPen(QColor(0, 0, 0, self.overlay_axis_alpha), self.overlay_axis_width + self.overlay_axis_outline_width * 2, Qt.PenStyle.SolidLine))
            painter.drawLine(x_left, x_right)
            painter.drawLine(y_top, y_bottom)
        if self.overlay_axis_width > 0:
            painter.setPen(QPen(axis_color, self.overlay_axis_width, Qt.PenStyle.SolidLine))
            painter.drawLine(x_left, x_right)
            painter.drawLine(y_top, y_bottom)
        self.draw_outlined_text(
            painter,
            self.video_to_widget_float(hx, hy) + QPoint(6, -6),
            f"{'hive' if self.axis_preview_point is not None else self.axis_origin_label} (0,0)",
            label_color,
            size=self.overlay_axis_label_font_size,
            weight=500,
            outline=QColor(0, 0, 0),
            outline_width=self.overlay_axis_label_outline_width,
        )
        _step_cm, x_ticks, y_ticks = self.metric_axis_ticks(hx, hy, width, height)
        if self.overlay_axis_width <= 0 or (not x_ticks and not y_ticks):
            return
        painter.setPen(QPen(axis_color, max(0.5, self.overlay_axis_width - 1.0)))
        tick_len = self.overlay_axis_tick_len
        for x, value_cm in x_ticks:
            p = self.video_to_widget_float(x, hy)
            painter.drawLine(QPointF(p.x(), p.y() - tick_len), QPointF(p.x(), p.y() + tick_len))
            offset = axis_label_offset(f"{value_cm:g}", self.overlay_axis_label_font_size,
                tick_len, horizontal=True, device=painter.device(),
                outline_width=self.overlay_axis_label_outline_width)
            self.draw_outlined_text(
                painter, QPointF(p) + QPointF(*offset), f"{value_cm:g}", label_color,
                size=self.overlay_axis_label_font_size, weight=500,
                outline=QColor(0, 0, 0, self.overlay_axis_alpha),
                outline_width=self.overlay_axis_label_outline_width,
            )
        for y, value_cm in y_ticks:
            p = self.video_to_widget_float(hx, y)
            painter.drawLine(QPointF(p.x() - tick_len, p.y()), QPointF(p.x() + tick_len, p.y()))
            offset = axis_label_offset(f"{value_cm:g}", self.overlay_axis_label_font_size,
                tick_len, horizontal=False, device=painter.device(),
                outline_width=self.overlay_axis_label_outline_width)
            self.draw_outlined_text(
                painter, QPointF(p) + QPointF(*offset), f"{value_cm:g}", label_color,
                size=self.overlay_axis_label_font_size, weight=500,
                outline=QColor(0, 0, 0, self.overlay_axis_alpha),
                outline_width=self.overlay_axis_label_outline_width,
            )

    def draw_fixed_hud(self, painter: QPainter) -> None:
        if self._image is None:
            return
        from rendering.hud_renderer import draw_hud
        counts = self.overlay_class_counts
        if counts is None:
            counts = count_classes(self.overlay_items)
        painter.save()
        draw_hud(painter, self.width(), self.height(), self.overlay_frame_id, self.overlay_total_frames,
                 self.overlay_video_info, counts, self.overlay_camera_motion,
                 settings=self.overlay_video_info.get('hud'), display_scale=self.display_scale())
        painter.restore()

    def reset_view(self) -> None:
        self.zoom = 1.0
        self.pan = QPoint(0, 0)
        self.invalidate_gl_static_overlay()
        self.refresh_gl_static_overlay_packet()
        self.viewChanged.emit()
        self.update()

    def zoom_at(self, factor: float, anchor: QPoint | None = None) -> None:
        if self._image is None:
            return
        if anchor is None:
            anchor = self.rect().center()
        old_zoom = float(self.zoom)
        old_pan = QPoint(self.pan)
        before = self.widget_to_video_float(anchor, allow_outside=True)
        self.zoom = min(12.0, max(0.15, self.zoom * float(factor)))
        self._update_rects()
        after = self.video_to_widget_float(before[0], before[1])
        self.pan += QPoint(int(anchor.x() - after.x()), int(anchor.y() - after.y()))
        if self.zoom != old_zoom or self.pan != old_pan:
            self.invalidate_gl_static_overlay()
            self.refresh_gl_static_overlay_packet()
        self.viewChanged.emit()
        self.update()

    def _update_rects(self) -> None:
        if self._image is None:
            self._base_rect = QRectF()
            self._draw_rect = QRectF()
            self._rects_key = None
            return
        img_w = self._image.width()
        img_h = self._image.height()
        if img_w <= 0 or img_h <= 0:
            return
        widget_w, widget_h = self.width(), self.height()
        key = (img_w, img_h, widget_w, widget_h, self.zoom, self.pan.x(), self.pan.y())
        if key == self._rects_key:
            return
        self._rects_key = key
        scale = min(widget_w / img_w, widget_h / img_h)
        base_w = img_w * scale
        base_h = img_h * scale
        base_x = (widget_w - base_w) / 2.0
        base_y = (widget_h - base_h) / 2.0
        self._base_rect = QRectF(base_x, base_y, base_w, base_h)
        draw_w = base_w * self.zoom
        draw_h = base_h * self.zoom
        cx = self._base_rect.center().x() + self.pan.x()
        cy = self._base_rect.center().y() + self.pan.y()
        self._draw_rect = QRectF(cx - draw_w / 2.0, cy - draw_h / 2.0, draw_w, draw_h)

    def paintGL(self) -> None:  # noqa: N802
        native_render_error: Exception | None = None
        painter = QPainter(self)
        native_backend = bool(self.native_video_mode and self.mpv_gl_renderer is not None)
        display_exact_video = bool(
            native_backend
            and self.exact_paused_video_active
            and self.gl_video_enabled
            and self.gl_video_renderer.has_frame
        )
        if native_backend:
            dpr = max(1.0, float(self.devicePixelRatioF()))
            physical_width = max(1, int(round(self.width() * dpr)))
            physical_height = max(1, int(round(self.height() * dpr)))
            native_painting = False
            try:
                painter.beginNativePainting()
                native_painting = True
                qt_context = QOpenGLContext.currentContext()
                if qt_context is not None:
                    fbo = int(self.defaultFramebufferObject())
                    self._restore_mpv_gl_state(qt_context, fbo, physical_width, physical_height)
                    gl = qt_context.functions()
                    gl.glClearColor(0.0, 0.0, 0.0, 1.0)
                    gl.glClear(0x00004000)  # GL_COLOR_BUFFER_BIT
                    direct_render = bool(
                        (self.mpv_direct_render or self.mpv_direct_render_once)
                        and not display_exact_video
                    )
                    if direct_render:
                        self.mpv_gl_renderer.render(fbo, physical_width, physical_height)
                        self._retain_direct_mpv_frame(
                            qt_context,
                            fbo,
                            physical_width,
                            physical_height,
                        )
                        self.mpv_direct_render_once = False
                    elif self.mpv_stage_requested:
                        self._render_mpv_staging(qt_context, physical_width, physical_height)
                        if not display_exact_video:
                            self._blit_committed_mpv_frame(qt_context, fbo, physical_width, physical_height)
                    elif not display_exact_video:
                        self._blit_committed_mpv_frame(qt_context, fbo, physical_width, physical_height)
            except Exception as exc:
                self.mpv_gl_last_error = str(exc)
                native_render_error = exc
            finally:
                if native_painting:
                    painter.endNativePainting()

        # Keep all native OpenGL work inside QPainter's native-painting
        # boundary. Qt then restores the painter state before vector overlays.
        try:
            if native_render_error is not None:
                painter.fillRect(self.rect(), QColor(0, 0, 0))
                painter.setPen(QPen(QColor(255, 90, 90)))
                painter.drawText(
                    self.rect(),
                    Qt.AlignmentFlag.AlignCenter,
                    tr('mpv_gl render failed:\n{error}',error=native_render_error),
                )
            elif not self.native_video_mode or display_exact_video:
                painter.fillRect(self.rect(), QColor(18, 18, 18))
            elif self.mpv_gl_renderer is None:
                painter.fillRect(self.rect(), QColor(0, 0, 0))

            if self._image is None:
                painter.setPen(QPen(QColor(180, 180, 180)))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, tr("Open a video and annotations"))
                return

            self._update_rects()
            if not self.native_video_mode or display_exact_video:
                if not self.render_gl_video(painter):
                    painter.drawImage(self._draw_rect, self._image)
            if not self.overlay_display_enabled:
                text = tr("Unconfirmed")
                font = QFont()
                font.setPointSizeF(14.)
                font.setWeight(QFont.Weight.DemiBold)
                metrics = QFontMetricsF(font, painter.device())
                self.draw_outlined_text(painter,
                    QPointF((self.width()-metrics.horizontalAdvance(text))/2, 8+metrics.ascent()),
                    text, QColor(255,255,255), size=14, weight=600,
                    outline=QColor(0,0,0), outline_width=2)
                return
            gl_overlay_drawn = self.render_gl_overlay(painter)
            gl_static_overlay_drawn = self.render_gl_static_overlay(painter)
            if self.hive_point is not None and not gl_static_overlay_drawn:
                hx, hy = self.hive_point
                point = self.video_to_widget_float(float(hx), float(hy))
                size = 12
                painter.setPen(QPen(QColor(0, 0, 0), 2))
                painter.setBrush(QColor(255, 230, 0))
                triangle = [
                    QPoint(point.x(), point.y() - size),
                    QPoint(point.x() - size, point.y() + size),
                    QPoint(point.x() + size, point.y() + size),
                ]
                painter.drawPolygon(QPolygon(triangle))
            self.draw_camera_motion_marker(painter)
            self.draw_metric_grid_overlay(painter)
            if not gl_static_overlay_drawn:
                self.draw_coordinate_axes(painter)
            self.draw_scale_bar_overlay(painter)
            if self.allow_outside_click:
                origin = self.video_to_widget_float(0, 0)
                x_axis = self.video_to_widget_float(self._image.width(), 0)
                y_axis = self.video_to_widget_float(0, self._image.height())
                painter.setPen(QPen(QColor(110, 170, 255, 160), 1, Qt.PenStyle.DashLine))
                painter.drawLine(origin, x_axis)
                painter.drawLine(origin, y_axis)
                painter.drawText(origin + QPoint(5, -5), "0,0")
            if gl_overlay_drawn:
                # Dense frame-space geometry, trails, manual markers, IDs and
                # confidence text are already drawn in one retained GL pass.
                # The selection arrow remains a lightweight interactive Qt
                # overlay so its one-second timer does not invalidate packets.
                self.draw_selection_arrow(painter)
            else:
                self.draw_vector_annotations(painter)
            if self.pending_box is not None:
                corners = self.pending_box_corners()
                polygon = QPolygonF([
                    QPointF(self.video_to_widget_float(*self.source_to_display_float(*corners[name])))
                    for name in ("tl", "tr", "br", "bl")
                ])
                painter.save()
                painter.setOpacity(0.20)
                preview_fill = QColor(self.pending_box_color)
                preview_fill.setAlpha(80)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(preview_fill)
                painter.drawPolygon(polygon)
                painter.restore()
                painter.setPen(QPen(self.pending_box_color, 2, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolygon(polygon)
                if self.pending_box_handles:
                    painter.setPen(QPen(QColor(20, 20, 20), 1))
                    painter.setBrush(self.pending_box_color)
                    for x, y in self.pending_box_corners().values():
                        point = self.video_to_widget_float(*self.source_to_display_float(x, y))
                        painter.drawRect(point.x() - 4, point.y() - 4, 8, 8)
            if self._drawing and self._draw_start_video and self._draw_current_video:
                p1 = self.video_to_widget_float(*self.source_to_display_float(*self._draw_start_video))
                p2 = self.video_to_widget_float(*self.source_to_display_float(*self._draw_current_video))
                rect = QRectF(p1, p2).normalized()
                painter.save()
                painter.setOpacity(0.20)
                painter.fillRect(rect, QColor(255, 230, 0, 80))
                painter.restore()
                painter.setPen(QPen(QColor(255, 230, 0), 2, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rect)
            self.draw_fixed_hud(painter)
            if hasattr(self, "tracking_overlay"):
                self.tracking_overlay(painter)
            if hasattr(self, 'export_crop_controller'):
                self.export_crop_controller.paint(painter)
            if hasattr(self, 'identity_review_paint'):
                self.identity_review_paint(painter)
        finally:
            painter.end()
            if self._image is not None and native_render_error is None:
                self.last_painted_frame = self.overlay_frame_id

    def widget_to_video_float(self, pos: QPoint, *, allow_outside: bool = False) -> tuple[float, float]:
        self._update_rects()
        if self._image is None or self._draw_rect.width() <= 0 or self._draw_rect.height() <= 0:
            return 0.0, 0.0
        if (not allow_outside) and (not self._draw_rect.contains(pos)):
            raise ValueError("outside video")
        x = (pos.x() - self._draw_rect.x()) / self._draw_rect.width() * self._image.width()
        y = (pos.y() - self._draw_rect.y()) / self._draw_rect.height() * self._image.height()
        return x, y

    def widget_to_source_float(self, pos: QPoint, *, allow_outside: bool = False) -> tuple[float, float]:
        x, y = self.widget_to_video_float(pos, allow_outside=allow_outside)
        return self.display_to_source_float(x, y)

    def widget_to_video(self, pos: QPoint, *, allow_outside: bool = False) -> tuple[int, int] | None:
        try:
            x, y = self.widget_to_source_float(pos, allow_outside=allow_outside)
        except ValueError:
            return None
        if not allow_outside:
            source_w = safe_int(self.overlay_video_info.get("source_width"), None) or safe_int(self.overlay_video_info.get("video_width"), None) or safe_int(self.overlay_video_info.get("original_width"), None) or (self._image.width() if self._image else 0)
            source_h = safe_int(self.overlay_video_info.get("source_height"), None) or safe_int(self.overlay_video_info.get("video_height"), None) or safe_int(self.overlay_video_info.get("original_height"), None) or (self._image.height() if self._image else 0)
            x = min(max(0, x), max(0, source_w - 1))
            y = min(max(0, y), max(0, source_h - 1))
        return int(round(x)), int(round(y))

    def video_to_widget_float(self, x: float, y: float) -> QPoint:
        self._update_rects()
        if self._image is None:
            return QPoint()
        wx = self._draw_rect.x() + float(x) / max(1, self._image.width()) * self._draw_rect.width()
        wy = self._draw_rect.y() + float(y) / max(1, self._image.height()) * self._draw_rect.height()
        return QPoint(int(round(wx)), int(round(wy)))

    def hit_scale_point_marker(self, pos: QPoint) -> tuple[int, int] | None:
        if not self.scale_bar_edit_enabled or not self.scale_bar_overlay_visible:
            return None
        best: tuple[float, int, int] | None = None
        for bi, bar in enumerate(self.scale_bar_overlay):
            for pi, raw in enumerate(list(bar.get("points", []) or [])):
                if not isinstance(raw, (list, tuple)) or len(raw) < 2:
                    continue
                wp = self.video_to_widget_float(float(raw[0]), float(raw[1]))
                dist = math.hypot(float(pos.x()-wp.x()), float(pos.y()-wp.y()))
                if dist <= 12.0 and (best is None or dist < best[0]):
                    best = (dist, int(bi), int(pi))
        return None if best is None else (best[1], best[2])

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self._middle_drag:
            delta = pos - self._last_mouse
            self.pan += delta
            self._last_mouse = pos
            self.viewChanged.emit()
            self.update()
            event.accept()
            return
        if self._active_scale_point is not None:
            x, y = self.widget_to_source_float(pos, allow_outside=True)
            self._active_scale_point_position = (float(x), float(y))
            bi, pi = self._active_scale_point
            self.scalePointDragged.emit(int(bi), int(pi), float(x), float(y))
            return
        if self._active_handle:
            x, y = self.widget_to_source_float(pos, allow_outside=True)
            self.drag_pending_handle(self._active_handle, x, y)
            return
        if self._active_camera_anchor_index is not None:
            x, y = self.widget_to_source_float(pos, allow_outside=True)
            self._active_camera_anchor_position = (float(x), float(y))
            self.cameraAnchorMoved.emit(int(self._active_camera_anchor_index), float(x), float(y))
            return
        coord = self.widget_to_video(pos, allow_outside=self.allow_outside_click)
        if coord is not None:
            self.mouseVideoMoved.emit(coord[0], coord[1])
            if self._drawing:
                self._draw_current_video = coord
                self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if event.button() == Qt.MouseButton.MiddleButton:
            self._middle_drag = True
            self._last_mouse = pos
            event.accept()
            return
        if not self.overlay_display_enabled:
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            coord = self.widget_to_video(pos, allow_outside=True)
            if coord is not None:
                ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self.mouseVideoRightClicked.emit(coord[0], coord[1], ctrl, shift)
            else:
                self.confirmRequested.emit()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self.allow_outside_click:
                if self._image is not None:
                    coord = self.widget_to_video(pos, allow_outside=True)
                    if coord is not None:
                        self.mouseVideoClicked.emit(*coord, False, False)
                event.accept()
                return
            # Ctrl+click is reserved for whole-line selection (e.g. real-angle
            # constraints).  Even when the pointer is over an endpoint/middle
            # point, let the normal click path reach MainWindow so the owning
            # line is selected instead of starting a point drag.
            scale_point = None
            if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                scale_point = self.hit_scale_point_marker(pos)
            if scale_point is not None:
                x, y = self.widget_to_source_float(pos, allow_outside=True)
                self._active_scale_point = (int(scale_point[0]), int(scale_point[1]))
                self._active_scale_point_position = (float(x), float(y))
                self.scalePointDragStarted.emit(int(scale_point[0]), int(scale_point[1]), float(x), float(y))
                event.accept()
                return
            camera_anchor = self.hit_camera_anchor_marker(pos)
            if camera_anchor is not None:
                self.cameraAnchorSelected.emit(int(camera_anchor))
                self._active_camera_anchor_index = int(camera_anchor)
                self._active_camera_anchor_position = self.widget_to_source_float(
                    pos, allow_outside=True
                )
                self.cameraAnchorDragStarted.emit(int(camera_anchor))
                return
            handle = self.hit_pending_handle(pos)
            if handle is not None:
                self._active_handle = handle
                return
            coord = self.widget_to_video(pos, allow_outside=True)
            if coord is None:
                return
            if self.draw_mode:
                self._drawing = True
                self._draw_start_video = coord
                self._draw_current_video = coord
                self.update()
            else:
                ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self.mouseVideoClicked.emit(coord[0], coord[1], ctrl, shift)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if not self.overlay_display_enabled:
            event.accept()
            return
        if self.property('labPreview') and event.button() == Qt.MouseButton.LeftButton:
            coord = self.widget_to_video(event.position().toPoint(), allow_outside=True)
            if coord is not None:
                self.mouseVideoDoubleClicked.emit(int(coord[0]), int(coord[1]))
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self._middle_drag = False
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._active_scale_point is not None:
            bi, pi = self._active_scale_point
            position = self._active_scale_point_position
            if position is None:
                position = self.widget_to_source_float(event.position().toPoint(), allow_outside=True)
            self._active_scale_point = None
            self._active_scale_point_position = None
            self.scalePointDragFinished.emit(int(bi), int(pi), float(position[0]), float(position[1]))
            self.update()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._active_handle:
            self._active_handle = None
            self.update()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._active_camera_anchor_index is not None:
            index = int(self._active_camera_anchor_index)
            position = self._active_camera_anchor_position
            if position is None:
                position = self.widget_to_source_float(
                    event.position().toPoint(), allow_outside=True
                )
            self._active_camera_anchor_index = None
            self._active_camera_anchor_position = None
            self.cameraAnchorDragFinished.emit(
                index, float(position[0]), float(position[1])
            )
            self.update()
            return
        if event.button() == Qt.MouseButton.LeftButton and self._drawing and self._draw_start_video and self._draw_current_video:
            x1, y1 = self._draw_start_video
            x2, y2 = self.widget_to_video(event.position().toPoint(), allow_outside=True)
            left, right = sorted([x1, x2])
            top, bottom = sorted([y1, y2])
            if abs(right - left) >= 2 and abs(bottom - top) >= 2:
                self.boxDrawn.emit(
                    {
                        "x": (left + right) / 2.0,
                        "y": (top + bottom) / 2.0,
                        "w": abs(right - left),
                        "h": abs(bottom - top),
                        "shift": bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier),
                    }
                )
            else:
                self.boxDrawRejected.emit()
            self._drawing = False
            self._draw_start_video = None
            self._draw_current_video = None
            self.update()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._middle_drag or event.buttons() & Qt.MouseButton.MiddleButton:
            event.accept()
            return
        delta = (event.angleDelta().y() or event.angleDelta().x()
                 or event.pixelDelta().y() or event.pixelDelta().x())
        if not delta:
            event.accept()
            return
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            factor = 1.18 if delta > 0 else 1 / 1.18
            self.zoom_at(factor, event.position().toPoint())
        else:
            step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
            self.wheelFrame.emit(-step if delta > 0 else step)
        event.accept()
