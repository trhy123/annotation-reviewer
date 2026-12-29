from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QPoint
from PySide6.QtCore import QPointF
from PySide6.QtCore import QRectF
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from PySide6.QtGui import QColor
from PySide6.QtGui import QFont
from PySide6.QtGui import QFontMetricsF
from PySide6.QtGui import QImage
from PySide6.QtGui import QOpenGLContext
from PySide6.QtGui import QPainter
from PySide6.QtGui import QPen
from PySide6.QtGui import QTransform
from rendering.marker_symbols import draw_coordinate_marker
from rendering.metric_grid import MetricGridPathCache, draw_metric_grid, metric_axis_geometry
from PySide6.QtGui import QPolygonF
from PySide6.QtOpenGL import QOpenGLFramebufferObject
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtWidgets import QSizePolicy
from PySide6.QtWidgets import QWidget
from rendering.gl_overlay_renderer import GlOverlayRenderer, axis_label_offset
from rendering.gl_video_renderer import GlVideoFrameRenderer
from rendering.overlay_data_store import FrameOverlayPacket, is_interpolated, corner_segments
from rendering.overlay_data_store import (FLAG_DETECTED, FLAG_MERGE_ORIGINAL, FLAG_RAW_DISCARDED,
                                         FLAG_RAW_ID, OverlayStyle, TextInstance, track_text_instances)
from rendering.hud_renderer import positioned_text_runs
from core.reviewer_core import display_track_id
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from rendering.reviewer_render import track_color
from rendering.class_counts import count_classes
from rendering.trail_styles import wave_points
from rendering.trail_ribbon import ribbons_from_trails, ribbon_signature
from rendering.qt_trail_raster import rasterize_ribbons_roi, qimage_for_ribbon_layer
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


class _VideoCanvasMixin:
    mouseVideoMoved = Signal(int, int)
    mouseVideoClicked = Signal(float, float, bool, bool)
    mouseVideoDoubleClicked = Signal(int, int)
    scaleSegmentDoubleClicked = Signal(float, float)
    mouseVideoRightClicked = Signal(float, float, bool, bool)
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
    mpvUpdateRequested = Signal(object)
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
        self.mpvUpdateRequested.connect(self.handle_mpv_frame_ready, Qt.ConnectionType.QueuedConnection)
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
        self.annotation_canvas_size: tuple[int, int] | None = None
        self.annotation_source_size: tuple[int, int] | None = None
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
        self.marker_pick_active = False
        self.pick_hint = ''
        self.coordinate_markers = []
        self.marker_preview = None
        self.box_marker_styles = {}
        self.axis_origin_point: tuple[float, float] | None = None
        self.axis_preview_point: tuple[float, float] | None = None
        self.overlay_items: list[dict[str, Any]] = []
        self.overlay_class_counts: dict[str, int] | None = None
        self.overlay_selected_uids: set[str] = set()
        self.overlay_trails: list[dict[str, Any]] = []
        self._export_clip = None
        self.overlay_ribbons = ()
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
        self.overlay_text_style = OverlayStyle()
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
        self._guide_timer = QTimer(self)
        self._guide_timer.setSingleShot(True)
        self._guide_timer.timeout.connect(self.update)
        self.scale_angle_overlay: list[dict[str, Any]] = []
        self.metric_plane = None
        self._metric_axis_signature = None
        self._metric_grid_cache = MetricGridPathCache()
        self.metric_grid_overlay_visible = False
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
        self.local_view = None
        self._local_scene = None
        self._painting_local = False
        self.mpv_source_size = None
        self.video_to_display_matrix: np.ndarray | None = None
        self.display_to_video_matrix: np.ndarray | None = None
        self.overlay_gpu_enabled = False
        self.gl_overlay_renderer = GlOverlayRenderer()
        self.gl_tracking_renderer = GlOverlayRenderer()
        self.gl_tracking_error = ''
        self.gl_static_overlay_renderer = GlOverlayRenderer()
        self.gl_video_renderer = GlVideoFrameRenderer()
        self.gl_video_enabled = False
        self.gl_video_last_error = ""
        self.gl_video_source_to_output: np.ndarray | None = None
        self.gl_video_output_size: tuple[int, int] | None = None
        self.exact_paused_video_active = False
        self.gl_overlay_packet: FrameOverlayPacket | None = None
        self.presentation_epoch = 0
        self.gl_overlay_epoch = 0
        self._composite_seek_generation = 0
        self._last_composite_request: tuple[int, int] | None = None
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
        self.gl_tracking_error = ''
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
        self.mpv_stage_epoch = int(self.presentation_epoch)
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
        self.mpv_stage_render_epoch = int(getattr(self, "mpv_stage_epoch", self.presentation_epoch))
        token = int(self.mpv_stage_render_token)
        serial = int(self.mpv_stage_render_serial)
        if self.mpv_stage_auto_promote and (
                math.isfinite(self.mpv_stage_time_pos) or self.mpv_stage_estimated_frame is not None):
            self.promote_mpv_staging(token, request_update=False)
        # Queuing this avoids changing MainWindow state re-entrantly during
        # QOpenGLWidget.paintGL().
        QTimer.singleShot(0, self, lambda: self.mpvFrameStaged.emit(serial, token))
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
        if (source is None or not source.isValid() or self.mpv_committed_serial <= 0
                or (source.width(), source.height()) != (width, height)):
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
        self.annotation_canvas_size = self.annotation_source_size = None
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
                viewport=self.physical_viewport(pixel_ratio),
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
        presentation_epoch: int | None = None,
    ) -> bool:
        epoch = self.presentation_epoch if presentation_epoch is None else int(presentation_epoch)
        if epoch != self.presentation_epoch:
            return False
        if self._composite_commit_active:
            pending = self._pending_composite_state
            if pending is None or pending.presentation_epoch != epoch:
                return False
            if packet is not None and int(packet.frame_id) != int(pending.frame_id):
                return False
            self._pending_composite_state = CompositeFrameState(
                frame_id=pending.frame_id,
                stage_token=pending.stage_token,
                overlay_packet=packet if enabled else None,
                overlay_generation=int(packet.generation) if packet is not None else 0,
                draw_geometry=bool(draw_geometry),
                draw_trails=bool(draw_trails),
                draw_text=bool(draw_text),
                presentation_epoch=epoch,
                seek_generation=pending.seek_generation,
            )
            return True
        self.gl_overlay_packet = packet
        self.gl_overlay_epoch = epoch
        self.gl_overlay_enabled = bool(enabled and packet is not None)
        self.gl_overlay_draw_geometry = bool(draw_geometry)
        self.gl_overlay_draw_trails = bool(draw_trails)
        self.gl_overlay_draw_text = bool(draw_text)
        self.gl_overlay_renderer.set_packet(packet if self.gl_overlay_enabled else None)
        if not self.defer_mpv_repaint:
            self.update()
        return True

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
        presentation_epoch: int | None = None,
    ) -> bool:
        """Commit one video frame and its retained overlay as one paint state."""
        epoch = self.presentation_epoch if presentation_epoch is None else int(presentation_epoch)
        if epoch != self.presentation_epoch:
            return False
        if self._composite_commit_active:
            if not self.set_gl_overlay_packet(
                packet, enabled=True, draw_geometry=draw_geometry,
                draw_trails=draw_trails, draw_text=draw_text, presentation_epoch=epoch,
            ):
                return False
            if frame_bgr is not None:
                self._prepare_frame_bgr(
                    frame_bgr,
                    source_to_output=source_to_output,
                    output_size=output_size,
                )
            return True
        self.gl_overlay_expected_frame = int(packet.frame_id)
        self.gl_overlay_packet = packet
        self.gl_overlay_epoch = epoch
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
        return True

    def set_composite_seek_generation(self, generation: int) -> None:
        """Advance the request floor before a new seek can publish anything."""
        generation = int(generation)
        if generation <= self._composite_seek_generation:
            return
        self._composite_seek_generation = generation
        pending = self._pending_composite_state
        if pending is not None and pending.seek_generation < generation:
            self.cancel_composite_commit(
                pending.frame_id, pending.stage_token,
                presentation_epoch=pending.presentation_epoch,
                seek_generation=pending.seek_generation,
            )

    def begin_composite_commit(
        self, frame_id: int, stage_token: int, *,
        presentation_epoch: int | None = None, seek_generation: int | None = None,
    ) -> bool:
        """Stage Overlay writes until the matching retained mpv FBO is ready."""
        epoch = self.presentation_epoch if presentation_epoch is None else int(presentation_epoch)
        generation = self._composite_seek_generation if seek_generation is None else int(seek_generation)
        request_order = (generation, int(stage_token))
        if (
            epoch != self.presentation_epoch
            or generation != self._composite_seek_generation
            or int(stage_token) != int(self.mpv_stage_render_token)
            or int(getattr(self, "mpv_stage_render_epoch", epoch)) != epoch
            or (self._last_composite_request is not None and request_order < self._last_composite_request)
        ):
            return False
        pending = self._pending_composite_state
        key = (epoch, int(frame_id), int(stage_token), generation)
        if pending is not None and pending.key == key:
            return True
        # The current request owns this transition. Late begin(A) cannot
        # replace pending B, even if both requests are in the same epoch.
        if self._last_composite_request == request_order:
            return False
        self._last_composite_request = request_order
        self._composite_commit_active = True
        self._pending_composite_state = CompositeFrameState(
            frame_id=int(frame_id),
            stage_token=int(stage_token),
            overlay_packet=None,
            overlay_generation=0,
            presentation_epoch=epoch,
            seek_generation=generation,
        )
        self.set_defer_mpv_repaint(True, request_update=False)
        return True

    def cancel_composite_commit(
        self, frame_id: int | None = None, stage_token: int | None = None, *,
        presentation_epoch: int | None = None, seek_generation: int | None = None,
    ) -> bool:
        """Conditionally cancel a request; no arguments is an explicit reset."""
        pending = self._pending_composite_state
        expected = (presentation_epoch, frame_id, stage_token, seek_generation)
        if any(value is not None for value in expected):
            if pending is None or any(
                value is not None and int(value) != int(actual)
                for value, actual in zip(expected, pending.key)
            ):
                return False
        self._pending_composite_state = None
        self._composite_commit_active = False
        self.set_defer_mpv_repaint(False, request_update=False)
        return True

    def commit_composite_state(
        self, frame_id: int, stage_token: int, *,
        presentation_epoch: int | None = None, seek_generation: int | None = None,
    ) -> bool:
        """Publish a retained mpv FBO and its Overlay packet with one repaint."""
        pending = self._pending_composite_state
        epoch = self.presentation_epoch if presentation_epoch is None else int(presentation_epoch)
        generation = self._composite_seek_generation if seek_generation is None else int(seek_generation)
        key = (epoch, int(frame_id), int(stage_token), generation)
        if (
            not self._composite_commit_active
            or pending is None
            or pending.key != key
            or epoch != self.presentation_epoch
            or generation != self._composite_seek_generation
        ):
            return False
        if not self.promote_mpv_staging(int(stage_token), request_update=False):
            self.cancel_composite_commit(
                frame_id, stage_token, presentation_epoch=epoch, seek_generation=generation,
            )
            return False
        packet = pending.overlay_packet
        self.gl_overlay_expected_frame = int(frame_id)
        self.gl_overlay_packet = packet
        self.gl_overlay_epoch = epoch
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
        """Immediately revoke visible GL data, including during a staged commit.

        Preserve the pending frame/token for a Qt-only native presentation,
        but never leave an old visible packet behind if that stage is cancelled.
        """
        self.gl_overlay_packet = None
        self.gl_overlay_enabled = False
        self.gl_overlay_expected_frame = None
        self.gl_overlay_renderer.set_packet(None)
        self.gl_tracking_renderer.set_packet(None)
        pending = self._pending_composite_state
        if pending is not None:
            self._pending_composite_state = CompositeFrameState(
                frame_id=pending.frame_id, stage_token=pending.stage_token,
                overlay_packet=None, overlay_generation=0,
                draw_geometry=pending.draw_geometry, draw_trails=pending.draw_trails,
                draw_text=pending.draw_text, presentation_epoch=pending.presentation_epoch,
                seek_generation=pending.seek_generation,
            )
        if not self.defer_mpv_repaint:
            self.update()

    def reset_overlay_presentation(self, *, discard_baked_video: bool = False) -> int:
        """Start a new backend/session epoch before pumping any UI events."""
        self.presentation_epoch += 1
        self._last_composite_request = None
        self.cancel_composite_commit()
        self.clear_gl_overlay()
        self.gl_overlay_epoch = self.presentation_epoch
        self.overlay_items = []
        self.overlay_trails = []
        self.overlay_ribbons = ()
        self.overlay_manual_points = []
        self._vector_box_cache = None
        self._qt_trail_source_cache = None
        self._qt_trail_raster_cache = None
        self.mpv_stage_requested = False
        self.mpv_stage_auto_promote = False
        if discard_baked_video:
            # Old CPU geometry may have been baked into this display image.
            # Keep its dimensions but never show it under a new GL packet.
            self.clear_gl_video()
            if self._image is not None:
                self._image = QImage(self._image.size(), QImage.Format.Format_RGB888)
                self._image.fill(QColor(18, 18, 18))
        self.overlay_geometry_rasterized = False
        self.update()
        return int(self.presentation_epoch)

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
            if self.gl_tracking_error:
                return False
            renderer.set_packet(packet)
        if not self.gl_overlay_enabled or packet is None:
            return False
        if self.gl_overlay_epoch != self.presentation_epoch:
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
                viewport=self.physical_viewport(pixel_ratio),
                framebuffer=int(self.defaultFramebufferObject()),
                source_to_output=self.video_to_display_matrix,
                output_size=self.picture_size,
                pixel_ratio=pixel_ratio * self.display_scale() if self.file_preview_active() else pixel_ratio,
                output_pixels=self.file_preview_active(),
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
            renderer.set_packet(None)
            if tracking_packet is not None:
                # Tracking has its own Qt drawing path. Leave the playback packet and GL state enabled.
                self.gl_tracking_error = str(exc) or type(exc).__name__
                window = self.window()
                if hasattr(window, 'report_trail_shader_status'):
                    message = 'Shader fallback: Tracking (Qt) · ' + self.gl_tracking_error
                    QTimer.singleShot(0, window, lambda: window.report_trail_shader_status(message))
                return False
            self.gl_overlay_last_error = str(exc)
            self.gl_overlay_enabled = False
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

    def set_axis_origin_point(self, point: tuple[float, float] | None) -> None:
        if point != self.axis_origin_point:
            self.axis_origin_point = point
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
        image_size = self.picture_size or (0, 0)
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
            self.picture_size is not None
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
            self._rects_key,
            self.video_to_display_matrix is not None,
            self._metric_axis_signature,
            self.axis_origin_point,
            self.axis_preview_point,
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
        if (size := self.picture_size) is None:
            return None
        width, height = size
        trail_segments: list[tuple[float, float, float, float]] = []
        trail_colors: list[tuple[int, int, int, int]] = []
        trail_widths: list[float] = []
        trail_styles: list[int] = []
        text: list[TextInstance] = []

        origin, axes, ticks = self.metric_axes_for_view()
        if origin is not None:
            axis_color = QColor(self.overlay_axis_color)
            axis_color.setAlpha(self.overlay_axis_alpha)
            axis_rgba = self._qcolor_rgba(axis_color)
            label_color = QColor(self.overlay_axis_label_color)
            label_color.setAlpha(self.overlay_axis_alpha)
            label_rgba = self._qcolor_rgba(label_color)
            outline_rgba = (0, 0, 0, int(self.overlay_axis_alpha))

            def add_segment(segment, rgba, line_width):
                trail_segments.append(segment)
                trail_colors.append(rgba)
                trail_widths.append(max(0.5, float(line_width)))
                trail_styles.append(0)

            if self.overlay_axis_width > 0:
                if self.overlay_axis_outline_width > 0:
                    outline_width = self.overlay_axis_width + self.overlay_axis_outline_width * 2
                    for segment in axes:
                        add_segment(segment, outline_rgba, outline_width)
                for segment in axes:
                    add_segment(segment, axis_rgba, self.overlay_axis_width)

            text.append(TextInstance(*origin, "origin (0,0)", label_rgba,
                                     self.overlay_axis_label_font_size, 500, (0, 0, 0, 255),
                                     self.overlay_axis_label_outline_width, 6., -6.))
            for segment, point, value, horizontal in ticks:
                add_segment(segment, axis_rgba, max(0.5, self.overlay_axis_width - 1.0))
                label = f"{value:g}"
                text.append(TextInstance(
                    *point, label, label_rgba, self.overlay_axis_label_font_size, 500, outline_rgba,
                    self.overlay_axis_label_outline_width,
                    *axis_label_offset(label, self.overlay_axis_label_font_size,
                                       self.overlay_axis_tick_len, horizontal=horizontal, pixel_font=True,
                                       outline_width=self.overlay_axis_label_outline_width),
                ))

        if not trail_segments and not text:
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
            manual_points=np.empty((0, 2), dtype=np.float32),
            manual_colors=np.empty((0, 4), dtype=np.uint8),
            manual_sizes=np.empty(0, dtype=np.float32),
            manual_shapes=np.empty(0, dtype=np.uint8),
            manual_flags=np.empty(0, dtype=np.uint16),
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
                viewport=self.physical_viewport(pixel_ratio),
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

    @Slot(object)
    def handle_mpv_frame_ready(self, renderer: LibMpvOpenGLRenderer) -> None:
        if self.mpv_gl_renderer is not renderer:
            return
        self.mpv_ready_serial += 1
        if not self.native_video_mode and not self.defer_mpv_repaint:
            self.update()
        self.mpvFrameReady.emit()

    def set_defer_mpv_repaint(self, enabled: bool, *, request_update: bool = True) -> None:
        self.defer_mpv_repaint = bool(enabled)
        if not self.defer_mpv_repaint and request_update:
            self.update()

    def set_native_video_mode(self, enabled: bool) -> None:
        self.native_video_mode = bool(enabled)
        if not self.native_video_mode:
            self.mpv_source_size = None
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
        # The native callback may run on any thread, including inside a libmpv call.
        renderer.set_update_callback(lambda: self.mpvUpdateRequested.emit(renderer))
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

    @property
    def picture_size(self) -> tuple[int, int] | None:
        if self.annotation_canvas_size is not None:
            return self.annotation_canvas_size
        if self._image is not None and not self._image.isNull():
            return self._image.width(), self._image.height()
        return None

    def set_annotation_canvas(self, size: tuple[int, int], source_size: tuple[int, int] | None) -> None:
        if (self.annotation_canvas_size, self.annotation_source_size) == (size, source_size):
            return
        self.annotation_canvas_size, self.annotation_source_size = size, source_size
        self._image = None
        self.clear_gl_video()
        self.invalidate_gl_static_overlay()
        self.refresh_gl_static_overlay_packet()

    def set_video_dimensions(self, width: int, height: int) -> None:
        self.annotation_canvas_size = self.annotation_source_size = None
        width = max(1, int(width or 1))
        height = max(1, int(height or 1))
        # A paused libmpv surface can still be displaying the exact decoder's
        # source texture. Reproject it even when no new picture was decoded.
        if self.native_video_mode and self.exact_paused_video_active and self.gl_video_enabled:
            self.gl_video_source_to_output = self.video_to_display_matrix
            self.gl_video_output_size = (width, height)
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
        old_size = self.picture_size
        self.annotation_canvas_size = self.annotation_source_size = None
        self._image = image
        if old_size != self.picture_size:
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
        trail_ribbons: tuple = (),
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
        text_style: OverlayStyle | None = None,
        request_update: bool = True,
    ) -> None:
        self._vector_box_cache = None
        self.overlay_items = list(items or [])
        self.overlay_class_counts = dict(class_counts) if class_counts is not None else None
        self.overlay_selected_uids = set(selected_uids or set())
        self.overlay_trails = list(trails or [])
        self.overlay_ribbons = trail_ribbons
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
        self.overlay_text_style = text_style or OverlayStyle(
            show_ids=show_ids, show_confidence=show_confidence, id_font_size=self.overlay_id_font_size,
            id_font_weight=self.overlay_id_font_weight, id_outline_width=self.overlay_id_outline_width,
            id_outline_rgba=self.overlay_id_outline_color.getRgb(), id_colors=self.overlay_id_colors,
        )
        self.overlay_manual_id_colors = {str(key): tuple(int(v) for v in value[:3]) for key, value in dict(manual_id_colors or {}).items()}
        self.overlay_frame_id = max(1, int(frame_id or 1))
        self.overlay_total_frames = max(1, int(total_frames or 1))
        self.overlay_video_info = dict(video_info or {})
        self.overlay_show_axes = bool(show_axes)
        axis_settings = dict(axis_settings or {})
        self.overlay_axis_width = max(0.0, float(axis_settings.get("width", 3) or 0.0))
        self.overlay_axis_color = self.tuple_qcolor(axis_settings.get("color", (255, 255, 255)))
        self.overlay_axis_alpha = max(0, min(255, safe_int(axis_settings.get("alpha"), 220)))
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
        if self.metric_plane is None:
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
        if item.get('_preview_key') and not item.get('detected', 1) and not is_interpolated(item):
            return QColor(70, 130, 255)
        cls = str(item.get("class", "")).strip().casefold()
        return QColor(*self.overlay_text_style.class_colors.get(cls,(255,255,255)))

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
        projected = item.get('projected_center_px')
        center = self.video_to_widget_float(*projected) if projected is not None else rect.center()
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
        quarters = self.overlay_text_style.show_track_ends and is_interpolated(item)
        if cls == "hornet" and not quarters:
            if self.overlay_box_thickness > 0:
                painter.drawLine(QPointF(center.x() - radius, center.y() - radius), QPointF(center.x() + radius, center.y() + radius))
                painter.drawLine(QPointF(center.x() - radius, center.y() + radius), QPointF(center.x() + radius, center.y() - radius))
        else:
            circle = QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2)
            painter.drawEllipse(circle)
            if quarters and self.overlay_box_thickness > 0:
                pen = painter.pen()
                pen.setColor(QColor(70,130,255))
                pen.setCapStyle(Qt.FlatCap)
                painter.setPen(pen)
                for angle in (0,180):
                    painter.drawArc(circle,angle*16,90*16)

    def draw_vector_trails(self, painter: QPainter) -> None:
        if self.picture_size is None or not (self.overlay_ribbons or self.overlay_trails):
            self._qt_trail_source_cache = None
            self._qt_trail_raster_cache = None
            return
        self._update_rects()
        scale = self.display_scale()
        # set_overlay installs an immutable list snapshot. Repaints caused by
        # selection/HUD timers can reuse the value signature and owning QImage.
        source = getattr(self, '_qt_trail_source_cache', None)
        geometry = self.overlay_ribbons or self.overlay_trails
        if source is None or source[0] is not geometry:
            ribbons = self.overlay_ribbons
            if not ribbons:
                resolved = []
                for segment in self.overlay_trails:
                    if 'color' in segment:
                        resolved.append(segment)
                    else:
                        color = self.track_qcolor(segment.get('track_id'))
                        resolved.append(dict(segment, color=(color.red(), color.green(), color.blue())))
                ribbons = ribbons_from_trails(resolved)
            source = (geometry, ribbons, ribbon_signature(ribbons))
            self._qt_trail_source_cache = source
        exporting = self._export_clip is not None
        dpr = 1. if exporting else max(.1, float(painter.device().devicePixelRatioF()))
        size = self.picture_size if exporting else self.physical_viewport(dpr)
        transform = np.array(((scale * dpr, 0., self._draw_rect.x() * dpr),
                              (0., scale * dpr, self._draw_rect.y() * dpr),
                              (0., 0., 1.)), dtype=float)
        key = (source[2], size, dpr, tuple(transform.ravel()))
        cached = getattr(self, '_qt_trail_raster_cache', None)
        if cached is None or cached[0] != key:
            layer = rasterize_ribbons_roi(source[1], size, transform, width_scale=dpr)
            image = qimage_for_ribbon_layer(layer, device_pixel_ratio=dpr)
            cached = (key, image, QPointF(layer.bounds[0] / dpr, layer.bounds[1] / dpr))
            self._qt_trail_raster_cache = cached
        if not cached[1].isNull():
            painter.save()
            if not exporting:
                painter.resetTransform()
            painter.setOpacity(1.)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.drawImage(cached[2], cached[1])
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
            if self._export_clip is None and self.manual_point_key(point) in self.overlay_selected_manual_keys:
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
            if self._export_clip is None and idx is not None and self.selected_camera_anchor_index == int(idx):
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
                layer = QImage(*self.physical_viewport(dpr),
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

    @staticmethod
    def paint_box_outline(painter, rect, quad, fill=None, padding=0):
        if fill is not None:
            painter.setBrush(fill)
        if quad is None:
            painter.drawRect(rect.adjusted(-padding, -padding, padding, padding))
        else:
            if padding:
                transform = QTransform()
                source = QPolygonF([rect.topLeft(), rect.topRight(), rect.bottomRight(), rect.bottomLeft()])
                if QTransform.quadToQuad(source, quad, transform):
                    quad = transform.map(QPolygonF(rect.adjusted(-padding, -padding, padding, padding)))
            painter.drawPolygon(quad)
        if fill is not None:
            painter.setBrush(Qt.BrushStyle.NoBrush)

    def draw_vector_boxes(self, painter: QPainter) -> None:
        # The current frame's boxes/text are unchanged by pending-box movement.
        # Keep trails and transient markers outside this single-frame cache.
        for item in self.overlay_items:
            rect = self.item_rect(item)
            if rect is None:
                continue
            uid = str(item.get("_review_uid") or item.get("row_uid") or "")
            selected = self._export_clip is None and bool(uid and uid in self.overlay_selected_uids)
            color = self.class_qcolor(item)
            if item.get('_preview_discarded'):
                color = QColor(0,0,0)
            elif item.get('Source') and not item.get('detected',1) and not is_interpolated(item):
                color = QColor(70,130,255)
            painter.setOpacity(0.3 if item.get('_preview_dim') else 1.0)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.overlay_marker_mode == "point":
                if selected or not self.overlay_geometry_rasterized:
                    self.draw_marker_symbol(painter, item, rect, selected)
                self.draw_box_text(painter, item, rect, color)
                continue
            corners = item.get('projected_corners_px')
            quad = QPolygonF([QPointF(self.video_to_widget_float(*p)) for p in corners]) if corners else None
            if self.overlay_marker_mode == "none":
                if selected:
                    selected_fill = QColor(color)
                    selected_fill.setAlpha(SELECTED_BOX_FILL_ALPHA)
                    painter.setPen(QPen(color, 3))
                    self.paint_box_outline(painter, rect, quad, selected_fill)
                self.draw_box_text(painter, item, rect, color)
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
                    self.paint_box_outline(painter, rect, quad)
                self.draw_box_text(painter, item, rect, color)
                continue
            rgb, width = self.box_marker_styles.get(safe_int(item.get('track_id'), None), (None, None))
            box_color = QColor(*rgb) if rgb is not None and not item.get('_preview_discarded') else color
            box_width = self.overlay_box_thickness if width is None else width
            if selected:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                selected_fill = QColor(box_color)
                selected_fill.setAlpha(SELECTED_BOX_FILL_ALPHA)
                painter.setPen(QPen(box_color, 3))
                self.paint_box_outline(painter, rect, quad, selected_fill)
            if self.overlay_geometry_rasterized:
                self.draw_box_text(painter, item, rect, color)
                continue
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if self.overlay_text_style.show_track_ends and box_width > 0 and safe_int(item.get("is_first_frame"), 0):
                painter.setPen(QPen(QColor(0, 240, 240), 2))
                self.paint_box_outline(painter, rect, quad, padding=2)
            if self.overlay_text_style.show_track_ends and box_width > 0 and safe_int(item.get("is_last_frame"), 0):
                painter.setPen(QPen(QColor(0, 0, 0), max(3.0, box_width + 2.0)))
                self.paint_box_outline(painter, rect, quad, padding=-2)
            if box_width > 0:
                manual_status = str(item.get("manual_match_status", "")).strip().lower()
                manual_matched = bool(
                    merge_final
                    or manual_status == "manual_hornet"
                    or manual_status == "matched_preview"
                    or (safe_int(item.get("_binding_candidate_preview"), 0) == 1)
                )
                display_thickness = box_width * (2.0 if manual_matched else 1.0)
                # The export packet adds half a pixel to each nonzero box outline.
                painter.setPen(QPen(box_color, display_thickness + (.5 if self._export_clip is not None else 0.)))
                self.paint_box_outline(painter, rect, quad)
                if self.overlay_text_style.show_track_ends and is_interpolated(item):
                    corners = list(quad)[:4] if quad is not None else (
                        rect.topLeft(),rect.topRight(),rect.bottomRight(),rect.bottomLeft())
                    pen = painter.pen()
                    pen.setColor(QColor(70,130,255))
                    painter.setPen(pen)
                    for a,b in corner_segments(corners):
                        painter.drawLine(a,b)
                if manual_matched:
                    diagonal_color = color if merge_final else self.manual_identity_color(item, color)
                    diagonal_thickness = (
                        display_thickness
                        if merge_final
                        else max(1.0, self.overlay_box_thickness * 2.0)
                    )
                    painter.setPen(QPen(diagonal_color, diagonal_thickness))
                    if quad is not None:
                        painter.drawLine(quad[0], quad[2])
                        painter.drawLine(quad[3], quad[1])
                    else:
                        painter.drawLine(rect.topLeft(), rect.bottomRight())
                        painter.drawLine(rect.bottomLeft(), rect.topRight())
            self.draw_box_text(painter, item, rect, color)
        painter.setOpacity(1.0)

    def draw_box_text(self, painter, item, rect, color):
        style = self.overlay_text_style
        if not style.show_ids and not style.show_confidence and not style.track_labels:
            return
        flags = int(FLAG_DETECTED) if safe_int(item.get('detected'), 0) == 1 else 0
        if safe_int(item.get('merge_original_preview'), 0) == 1:
            flags |= int(FLAG_MERGE_ORIGINAL)
        if item.get('_preview_discarded'):
            flags |= int(FLAG_RAW_DISCARDED)
        if item.get('Source') == 'Raw' or item.get('_raw_id_label'):
            flags |= int(FLAG_RAW_ID)
        track_id = safe_int(item.get('track_id'), -1)
        text = track_text_instances((rect.left(), rect.top(), rect.right(), rect.bottom()),
                                    track_id, safe_float(item.get('confidence')), flags, color.getRgb(),
                                    style, id_label=display_track_id(track_id) + str(item.get('_lab_marker', '')),
                                    id_rgb=self.track_qcolor(track_id).getRgb()[:3])
        for instance in text:
            if self._export_clip is not None:
                from rendering.hud_renderer import draw_text_instance
                draw_text_instance(painter, instance, QPointF(instance.x, instance.y))
                continue
            for pos, part, weight, italic in positioned_text_runs(painter, instance, QPointF(instance.x, instance.y)):
                self.draw_outlined_text(painter, pos, part, QColor(*instance.rgba), size=instance.size,
                                        weight=weight, outline=QColor(*instance.outline_rgba),
                                        outline_width=instance.outline_width, italic=italic)

    def display_scale(self) -> float:
        if (size := self.picture_size) is None:
            return 1.0
        self._update_rects()
        return self._draw_rect.width() / size[0]

    def nice_cm_step(self, screen_px_per_cm: float) -> float:
        for step in [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]:
            if step * screen_px_per_cm >= self.overlay_axis_tick_min_spacing:
                return float(step)
        return 1000.0

    def metric_overlay_view(self):
        """Map the visible canvas, including the area beside a fixed video."""
        self._update_rects()
        clip = QRectF(self._export_clip if self._export_clip is not None else self.rect())
        if self.video_to_display_matrix is not None:
            clip = clip.intersected(self._draw_rect)
        scale = max(self.display_scale(), 1e-9)
        view = QTransform()
        view.translate(self._draw_rect.x(), self._draw_rect.y())
        view.scale(scale, scale)
        return view, clip, view.inverted()[0].mapRect(clip), scale

    def metric_axes_for_view(self):
        origin = self.axis_preview_point or self.axis_origin_point
        if (not self.overlay_show_axes and self.axis_preview_point is None) or origin is None or self.picture_size is None:
            return None, [], []
        plane = self.metric_plane
        if plane is None or not plane['has_origin']:
            fallback = safe_float(self.overlay_video_info.get("scale") or self.overlay_video_info.get("scale_px_per_cm"))
            calibration = normalize_calibration(self.overlay_video_info.get("scale_calibration"), fallback)
            plane = dict(calibration=calibration, origin=origin, transform=np.eye(3))
        _, _, bounds, scale = self.metric_overlay_view()
        axes, ticks = metric_axis_geometry(
            plane['calibration'] if self.overlay_axis_width > 0 else None,
            plane['origin'], plane['transform'], bounds,
            lambda px_per_cm: self.nice_cm_step(px_per_cm * scale), self.overlay_axis_tick_len / scale,
            scope=plane.get('scope', 'canvas'), axis_rotation=plane.get('axis_rotation'),
        )
        return origin, axes, ticks

    def set_scale_bar_overlay(
        self,
        bars: list[dict[str, Any]] | None,
        *,
        visible: bool = True,
        angles: list[dict[str, Any]] | None = None,
    ) -> None:
        self.scale_bar_overlay = [dict(bar) for bar in list(bars or [])]
        self.scale_bar_overlay_visible = bool(visible and (self.scale_bar_overlay or getattr(self, 'suggested_bar', None)))
        self.scale_angle_overlay = [dict(item) for item in list(angles or [])]
        self.update()

    def set_metric_overlay(self, plane):
        axis_signature = (plane['signature'], plane['transform'].tobytes()) if plane is not None else None
        if axis_signature != self._metric_axis_signature:
            self._metric_axis_signature = axis_signature
            self.invalidate_gl_static_overlay()
        was_visible = self.metric_grid_overlay_visible
        self.metric_plane = plane
        self.metric_grid_overlay_visible = bool(plane and plane.get('style'))
        if was_visible or self.metric_grid_overlay_visible:
            self.update()

    def draw_metric_grid_overlay(self, painter):
        if not self.metric_grid_overlay_visible or self.picture_size is None:
            return
        view, clip, bounds, _ = self.metric_overlay_view()
        plane = self.metric_plane
        path = self._metric_grid_cache.path(plane, bounds, plane['transform'])
        draw_metric_grid(painter, view.map(path), plane['style'], clip)
        outline = plane.get('preview_bounds')
        if outline is not None:
            from core.camera_geometry import projection_domain_mask, transform_points_homography
            if len(outline) == 4 and np.ndim(outline) == 1:
                x1, y1, x2, y2 = outline
                outline = [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]
            if projection_domain_mask([plane['transform']], outline)[0]:
                polygon = QPolygonF([view.map(QPointF(x, y))
                                     for x, y in transform_points_homography(outline, plane['transform'])])
                painter.save()
                painter.setClipRect(clip, Qt.ClipOperation.IntersectClip)
                painter.setPen(QPen(QColor(255, 195, 55), 1.5, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolygon(polygon)
                painter.restore()

    def draw_scale_bar_overlay(self, painter: QPainter) -> None:
        if not self.scale_bar_overlay_visible or self.picture_size is None:
            return
        suggestion = getattr(self, 'suggested_bar', None)
        if suggestion and all(point is not None for point in suggestion):
            a, b = [self.video_to_widget_float(*p) for p in suggestion]
            painter.save()
            painter.setPen(QPen(QColor('#48ffbc'), 2.5, Qt.PenStyle.DashLine))
            painter.drawLine(a, b)
            for point in (a, b):
                painter.drawEllipse(QPointF(point), 6., 6.)
            painter.drawText(QPointF(a) + QPointF(6., -10.), tr('Click or drag to add a bar'))
            painter.restore()
        focused = any(bar.get('angle_guide') and (bar.get('selected_line') or bar.get('selected_point') is not None)
                      for bar in self.scale_bar_overlay)
        for bar in self.scale_bar_overlay:
            severity = bar.get('review_severity')
            blue = QColor(bar.get('color') or ('#ef5350' if severity == 'error' else '#facc15' if severity == 'warning' else '#38bdf8'))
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

            selected = bar.get('selected_line') or bar.get('selected_point') is not None
            show_guide = selected or (not focused if bar.get('angle_guide') else self._guide_timer.isActive())
            if bar.get('guide') and show_guide:
                guide = [self.video_to_widget_float(*p) for p in bar['guide']]
                painter.save()
                painter.setPen(QPen(blue, 2., Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                # A length guide lies on the ruler. Offset it so the solid stroke cannot cover it.
                if guide[0] == first and guide[-1] == last:
                    offset = QPoint(round(-nx*18), round(-ny*18))
                    for point in guide:
                        painter.drawLine(point, point + offset)
                    guide = [p + offset for p in guide]
                painter.drawLine(guide[0], guide[-1])
                for point in guide:
                    painter.drawEllipse(point, 7., 7.)
                painter.restore()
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

            if bar.get('review_label'):
                label = bar['review_label'] + (' ×' if bar.get('excluded') else ' !' if severity in ('error', 'warning') else '')
                at = QPoint(int((first.x() + last.x()) / 2 + nx * 22), int((first.y() + last.y()) / 2 + ny * 22))
                self.draw_outlined_text(painter, at, label, blue, size=12, weight=700,
                                        outline=QColor(0, 0, 0, 220), outline_width=2)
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
                severity = bar.get('point_severities', {}).get(index)
                point_color = (QColor('#ef5350') if severity == 'error' else
                               QColor('#facc15') if severity == 'warning' else blue)
                painter.setPen(QPen(point_color, 2.0))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(QRectF(point.x() - 6, point.y() - 6, 12, 12))
                if bar.get('show_point_labels') or index == selected or severity:
                    self.draw_outlined_text(painter,
                        QPoint(int(round(point.x() - nx * 13)), int(round(point.y() - ny * 13))),
                        f"{bar.get('line_id', '')}:P{index + 1}", point_color, size=9, weight=600,
                        outline=QColor(0, 0, 0, 220), outline_width=1)
        for angle in self.scale_angle_overlay:
            severity = angle.get('review_severity')
            angle_color = QColor(239, 83, 80) if severity == 'error' else QColor(250, 204, 21) if severity == 'warning' else QColor(255, 255, 255, 220)
            raw_curve = list(angle.get("curve", []) or [])
            curve = [
                self.video_to_widget_float(float(p[0]), float(p[1]))
                for p in raw_curve
                if isinstance(p, (list, tuple)) and len(p) >= 2
            ]
            if len(curve) >= 2:
                painter.setPen(QPen(angle_color, 2.5 if severity else 1.0, Qt.PenStyle.SolidLine))
                for a, b in zip(curve[:-1], curve[1:]):
                    painter.drawLine(a, b)
            label_raw = angle.get("label_point")
            label = str(angle.get("label", "") or "")
            if isinstance(label_raw, (list, tuple)) and len(label_raw) >= 2 and label:
                wp = self.video_to_widget_float(float(label_raw[0]), float(label_raw[1]))
                self.draw_outlined_text(
                    painter, QPoint(int(round(wp.x())), int(round(wp.y()))), label,
                    angle_color, size=10, weight=600,
                    outline=QColor(0, 0, 0, 210), outline_width=1,
                )

    def draw_coordinate_axes(self, painter: QPainter) -> None:
        origin, axes, ticks = self.metric_axes_for_view()
        if origin is None:
            return
        view, clip, _, _ = self.metric_overlay_view()
        axis_color = QColor(self.overlay_axis_color)
        axis_color.setAlpha(self.overlay_axis_alpha)
        label_color = QColor(self.overlay_axis_label_color)
        label_color.setAlpha(self.overlay_axis_alpha)
        outline = QColor(0, 0, 0, self.overlay_axis_alpha)

        def draw_line(line):
            x1, y1, x2, y2 = line
            painter.drawLine(view.map(QPointF(x1, y1)), view.map(QPointF(x2, y2)))

        painter.save()
        try:
            painter.setClipRect(clip, Qt.ClipOperation.IntersectClip)
            if self.overlay_axis_width > 0:
                if self.overlay_axis_outline_width > 0:
                    painter.setPen(QPen(outline, self.overlay_axis_width + self.overlay_axis_outline_width * 2))
                    for line in axes:
                        draw_line(line)
                painter.setPen(QPen(axis_color, self.overlay_axis_width))
                for line in axes:
                    draw_line(line)
            self.draw_outlined_text(
                painter, view.map(QPointF(*origin)) + QPointF(6, -6), "origin (0,0)", label_color,
                size=self.overlay_axis_label_font_size, weight=500, outline=QColor(0, 0, 0),
                outline_width=self.overlay_axis_label_outline_width,
            )
            for line, point, value, horizontal in ticks:
                painter.setPen(QPen(axis_color, max(.5, self.overlay_axis_width - 1)))
                draw_line(line)
                label = f"{value:g}"
                offset = axis_label_offset(label, self.overlay_axis_label_font_size, self.overlay_axis_tick_len,
                    horizontal=horizontal, device=painter.device(), outline_width=self.overlay_axis_label_outline_width)
                self.draw_outlined_text(
                    painter, view.map(QPointF(*point)) + QPointF(*offset), label, label_color,
                    size=self.overlay_axis_label_font_size, weight=500, outline=outline,
                    outline_width=self.overlay_axis_label_outline_width,
                )
        finally:
            painter.restore()

    def file_preview_active(self):
        crop = getattr(self, 'export_crop_controller', None)
        return crop is not None and crop.preview()

    def draw_export_preview(self, painter, gl_overlay_drawn):
        # Resolve sizes, label offsets and line patterns before zooming the whole output.
        from rendering.export_annotations import draw_export_axes
        controller = self.export_crop_controller
        target = self._draw_rect
        painter.save()
        try:
            painter.translate(target.topLeft())
            painter.scale(self.display_scale(), self.display_scale())
            self._draw_rect = QRectF(0, 0, *self.picture_size)
            self._export_clip = self._draw_rect if self._painting_local else controller.output_rect()
            painter.setClipRect(self._draw_rect, Qt.IntersectClip)
            painter.setRenderHint(QPainter.Antialiasing)
            if not gl_overlay_drawn:
                self.draw_vector_trails(painter)
                self.draw_manual_points(painter)
                self.draw_vector_boxes(painter)
                painter.setOpacity(1.)
            if getattr(self, 'pose_panel', None):
                painter.save()
                self.pose_panel.paint(painter, exporting=True)
                painter.restore()
            self.draw_camera_motion_marker(painter)
            if self.overlay_video_info.get('camera_frame_status') not in ('source_fallback', 'unregistered', 'review_unresolved'):
                self.draw_metric_grid_overlay(painter)
                plane = self.metric_plane
                if self.overlay_show_axes and plane and plane['has_origin']:
                    draw_export_axes(painter, self._export_clip, plane, plane['transform'],
                                     dict(axis_settings=controller.window.export_axis_settings()))
        finally:
            self._draw_rect = target
            self._export_clip = None
            painter.restore()

    def draw_fixed_hud(self, painter: QPainter) -> None:
        if self.picture_size is None:
            return
        from rendering.hud_renderer import draw_hud
        counts = self.overlay_class_counts
        if counts is None:
            counts = count_classes(self.overlay_items)
        crop = getattr(self, 'export_crop_controller', None)
        if crop is not None and crop.preview():
            crop.draw_hud(painter, counts)
            return
        painter.save()
        bounds = (*self.widget_to_video_float(QPoint(0, 0), allow_outside=True, output=True),
                  *self.widget_to_video_float(QPoint(self.width(), self.height()), allow_outside=True, output=True))
        if not hasattr(self, '_scale_hud_memory'):
            self._scale_hud_memory = {}
        info = dict(self.overlay_video_info, scale_viewport=bounds, scale_picture_size=self.picture_size,
                    scale_hud_memory=self._scale_hud_memory)
        if self.local_view is not None:
            info.update(scale_calibration=self.local_view.scale, scale_px_per_cm=self.local_view.scale)
            info.pop('scale_content', None)
        draw_hud(painter, self.width(), self.height(), self.overlay_frame_id, self.overlay_total_frames,
                 info, counts, self.overlay_camera_motion,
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
        if self.picture_size is None:
            return
        if anchor is None:
            anchor = self.rect().center()
        old_zoom = float(self.zoom)
        old_pan = QPoint(self.pan)
        before = self.widget_to_video_float(anchor, allow_outside=True, output=True)
        self.zoom = min(12.0, max(0.15, self.zoom * float(factor)))
        self._update_rects()
        after = self.video_to_widget_float(*before, output=True)
        self.pan += QPoint(int(anchor.x() - after.x()), int(anchor.y() - after.y()))
        if self.zoom != old_zoom or self.pan != old_pan:
            self.invalidate_gl_static_overlay()
            self.refresh_gl_static_overlay_packet()
        self.viewChanged.emit()
        self.update()

    def physical_viewport(self, device_pixel_ratio: float) -> tuple[int, int]:
        # Use Qt's device-size rounding, including exact half-pixels on odd
        # widget sizes. The QOpenGLWidget framebuffer uses the same QSize rule.
        size = self.size() * device_pixel_ratio
        return max(1, size.width()), max(1, size.height())

    def _update_rects(self) -> None:
        if (size := self.picture_size) is None:
            self._base_rect = QRectF()
            self._draw_rect = QRectF()
            self._rects_key = None
            return
        if self._painting_local or self._export_clip is not None:
            return
        img_w, img_h = size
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

    def _draw_mpv_canvas(self, context, fbo, width, height, direct):
        """Keep the video-only, frame-identified mpv FBO separate from the view."""
        sw, sh = self.mpv_source_size
        if not self._ensure_mpv_framebuffers(sw, sh):
            raise RuntimeError(self.mpv_gl_last_error)
        source = self._mpv_committed_fbo
        if direct:
            self._restore_mpv_gl_state(context, int(source.handle()), sw, sh)
            self.mpv_gl_renderer.render(int(source.handle()), sw, sh)
            self.mpv_committed_serial += 1
            self.mpv_direct_render_once = False
        elif self.mpv_stage_requested:
            self._render_mpv_staging(context, sw, sh)
            source = self._mpv_committed_fbo
        self._restore_mpv_gl_state(context, fbo, width, height)
        if self.mpv_committed_serial > 0:
            flip = np.array([[1., 0., 0.], [0., -1., sh], [0., 0., 1.]])
            matrix = self.video_to_display_matrix
            self.gl_video_renderer.render(
                draw_rect=tuple(v*self.devicePixelRatioF() for v in self._draw_rect.getRect()),
                viewport=(width, height), framebuffer=fbo, output_size=self.picture_size,
                external_texture=source.texture(), external_size=(sw, sh),
                source_to_output=flip if matrix is None else matrix @ flip, collect_metrics=False)

    def _finish_local_scene(self, painter, image):
        # Resample video, annotations, grid and trails together. HUD and crop
        # controls remain in screen coordinates and are drawn afterwards.
        self._painting_local = False
        dpr = self.devicePixelRatioF()
        x, y, w, h = (v*dpr for v in self._draw_rect.getRect())
        self._update_rects()
        if image is not None:
            painter.end()
            pixels = np.frombuffer(image.bits(), np.uint8).reshape(image.height(), image.width(), 4)
            pixels = self.local_view.warp(pixels, (x, y, w, h))
            painter.begin(self)
            painter.fillRect(self.rect(), Qt.GlobalColor.black)
            painter.drawImage(self._draw_rect, QImage(pixels.data, pixels.shape[1], pixels.shape[0],
                                                      QImage.Format.Format_RGB32))
            return
        painter.beginNativePainting()
        try:
            width, height = self.physical_viewport(dpr)
            if self._local_scene is None or self._local_scene.size().toTuple() != (width, height):
                self._local_scene = QOpenGLFramebufferObject(width, height)
            fbo = int(self.defaultFramebufferObject())
            gl = QOpenGLContext.currentContext().extraFunctions()
            gl.glDisable(0x0C11)
            gl.glBindFramebuffer(0x8CA8, fbo)
            gl.glBindFramebuffer(0x8CA9, int(self._local_scene.handle()))
            gl.glBlitFramebuffer(0, 0, width, height, 0, 0, width, height, 0x4000, 0x2600)
            gl.glBindFramebuffer(0x8D40, fbo)
            gl.glClearColor(0., 0., 0., 1.)
            gl.glClear(0x4000)
            sw, sh = self.picture_size
            to_texture = np.array([[w/sw, 0., x], [0., -h/sh, height-y], [0., 0., 1.]])
            self.gl_video_renderer.render(
                draw_rect=tuple(v*dpr for v in self._draw_rect.getRect()),
                viewport=(width, height), framebuffer=fbo, output_size=(sw, sh),
                external_texture=self._local_scene.texture(), external_size=(width, height),
                source_to_output=np.linalg.inv(to_texture), lookup=self.local_view.lookup,
                collect_metrics=False)
        finally:
            painter.endNativePainting()

    def paint_canvas(self) -> None:
        native_render_error: Exception | None = None
        image = None
        self._update_rects()
        self._painting_local = self.local_view is not None and self.picture_size is not None
        if self._painting_local:
            self._draw_rect = self._base_rect
            self._rects_key = None
            if not isinstance(self, QOpenGLWidget):
                image = QImage(self.size()*self.devicePixelRatioF(), QImage.Format.Format_RGB32)
                image.setDevicePixelRatio(self.devicePixelRatioF())
        painter = QPainter(image if image is not None else self)
        native_backend = bool(self.native_video_mode and self.mpv_gl_renderer is not None)
        display_exact_video = bool(
            native_backend
            and self.exact_paused_video_active
            and self.gl_video_enabled
            and self.gl_video_renderer.has_frame
        )
        if native_backend:
            dpr = max(1.0, float(self.devicePixelRatioF()))
            physical_width, physical_height = self.physical_viewport(dpr)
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
                    if self.mpv_source_size and not display_exact_video:
                        self._draw_mpv_canvas(qt_context, fbo, physical_width, physical_height, direct_render)
                    elif direct_render:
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

            size = self.picture_size
            if size is None:
                painter.setPen(QPen(QColor(180, 180, 180)))
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, tr("Open a video or an annotation file"))
                return

            self._update_rects()
            if not self.native_video_mode or display_exact_video:
                if self._image is not None and not self.render_gl_video(painter):
                    painter.drawImage(self._draw_rect, self._image)
            if self.annotation_source_size is not None:
                width, height = self.annotation_source_size
                corners = [(0, 0), (width, 0), (width, height), (0, height)]
                boundary = QPolygonF([QPointF(self.video_to_widget_float(*self.source_to_display_float(x, y)))
                                      for x, y in corners])
                painter.setPen(QPen(QColor(155, 155, 155), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolygon(boundary)
            if not self.overlay_display_enabled:
                if self._painting_local:
                    self._finish_local_scene(painter, image)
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
            panel = getattr(self,'region_panel',None)
            if panel is not None and not self.file_preview_active():
                panel.paint_mask(painter)
            gl_overlay_drawn = self.render_gl_overlay(painter)
            if self.file_preview_active():
                self.draw_export_preview(painter, gl_overlay_drawn)
                if self._painting_local:
                    self._finish_local_scene(painter, image)
                self.draw_fixed_hud(painter)
                self.export_crop_controller.paint(painter)
                return
            self.refresh_gl_static_overlay_packet()
            gl_static_overlay_drawn = self.render_gl_static_overlay(painter)
            for point, style in self.coordinate_markers:
                if point is not None:
                    draw_coordinate_marker(painter, self.video_to_widget_float(*point), style)
            if self.marker_preview is not None:
                point, style = self.marker_preview
                draw_coordinate_marker(painter, self.video_to_widget_float(*point), style)
            self.draw_camera_motion_marker(painter)
            self.draw_metric_grid_overlay(painter)
            if not gl_static_overlay_drawn:
                self.draw_coordinate_axes(painter)
            self.draw_scale_bar_overlay(painter)
            if self.allow_outside_click and (self.annotation_canvas_size is None or self.annotation_source_size):
                origin = self.video_to_widget_float(0, 0)
                x_axis = self.video_to_widget_float(size[0], 0)
                y_axis = self.video_to_widget_float(0, size[1])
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
            for panel in (getattr(self, 'region_panel', None), getattr(self, 'pose_panel', None)):
                if panel is not None:
                    painter.save()
                    try:
                        panel.paint(painter)
                    finally:
                        painter.restore()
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
                x1, y1 = self._draw_start_video
                x2, y2 = self._draw_current_video
                polygon = QPolygonF([QPointF(self.video_to_widget_float(*self.source_to_display_float(x, y)))
                                     for x, y in ((x1,y1), (x2,y1), (x2,y2), (x1,y2))])
                painter.save()
                painter.setOpacity(0.20)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 230, 0, 80))
                painter.drawPolygon(polygon)
                painter.restore()
                painter.setPen(QPen(QColor(255, 230, 0), 2, Qt.PenStyle.DashLine))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolygon(polygon)
            if self._painting_local:
                self._finish_local_scene(painter, image)
            self.draw_fixed_hud(painter)
            if hasattr(self, "tracking_overlay"):
                self.tracking_overlay(painter)
            if hasattr(self, 'export_crop_controller'):
                self.export_crop_controller.paint(painter)
            if hasattr(self, 'identity_review_paint'):
                self.identity_review_paint(painter)
            if hasattr(self, 'draw_marker_arrows'):
                self.draw_marker_arrows(painter)
            if self.pick_hint:
                painter.save()
                rect = painter.fontMetrics().boundingRect(self.pick_hint).adjusted(-8, -5, 8, 5)
                rect.moveBottomLeft(QPoint(8, self.height()-8))
                painter.fillRect(rect, QColor(0, 0, 0, 215))
                painter.setPen(QColor('#ffe600'))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.pick_hint)
                painter.restore()
        finally:
            self._painting_local = False
            painter.end()
            if self.picture_size is not None and native_render_error is None:
                self.last_painted_frame = self.overlay_frame_id

    def widget_to_video_float(self, pos: QPoint, *, allow_outside: bool = False, output=False) -> tuple[float, float]:
        self._update_rects()
        size = self.picture_size
        if size is None or self._draw_rect.width() <= 0 or self._draw_rect.height() <= 0:
            return 0.0, 0.0
        if not allow_outside and not self._draw_rect.contains(pos) and (
                self.annotation_canvas_size is None or self.annotation_source_size is not None):
            raise ValueError("outside video")
        x = (pos.x() - self._draw_rect.x()) / self._draw_rect.width() * size[0]
        y = (pos.y() - self._draw_rect.y()) / self._draw_rect.height() * size[1]
        if self.local_view is not None and not self._painting_local and not output:
            # Even an outside-video annotation needs a valid inverse mapping.
            return self.local_view.inverse(x, y)
        return x, y

    def widget_to_source_float(self, pos: QPoint, *, allow_outside: bool = False) -> tuple[float, float]:
        x, y = self.widget_to_video_float(pos, allow_outside=allow_outside)
        return self.display_to_source_float(x, y)

    def widget_to_video(self, pos: QPoint, *, allow_outside: bool = False) -> tuple[int, int] | None:
        try:
            x, y = self.widget_to_source_float(pos, allow_outside=allow_outside)
        except ValueError:
            return None
        if not allow_outside and (self.annotation_canvas_size is None or self.annotation_source_size):
            width, height = self.annotation_source_size or self.picture_size or (0, 0)
            source_w = safe_int(self.overlay_video_info.get("source_width"), None) or safe_int(self.overlay_video_info.get("video_width"), None) or safe_int(self.overlay_video_info.get("original_width"), None) or width
            source_h = safe_int(self.overlay_video_info.get("source_height"), None) or safe_int(self.overlay_video_info.get("video_height"), None) or safe_int(self.overlay_video_info.get("original_height"), None) or height
            x = min(max(0, x), max(0, source_w - 1))
            y = min(max(0, y), max(0, source_h - 1))
        return int(round(x)), int(round(y))

    def video_to_widget_float(self, x: float, y: float, *, output=False) -> QPoint:
        self._update_rects()
        if (size := self.picture_size) is None:
            return QPoint()
        if self.local_view is not None and not self._painting_local and not output:
            x, y = self.local_view.forward(x, y)
        wx = self._draw_rect.x() + float(x) / size[0] * self._draw_rect.width()
        wy = self._draw_rect.y() + float(y) / size[1] * self._draw_rect.height()
        return QPoint(int(round(wx)), int(round(wy)))

    def hit_scale_point_marker(self, pos: QPoint) -> tuple[int, int] | None:
        if not self.scale_bar_edit_enabled or not self.scale_bar_overlay_visible:
            return None
        best = None
        for bi, bar in enumerate(self.scale_bar_overlay):
            preferred = bar.get("selected_line") or bar.get("selected_point") is not None
            for pi, raw in enumerate(list(bar.get("points", []) or [])):
                if not isinstance(raw, (list, tuple)) or len(raw) < 2:
                    continue
                wp = self.video_to_widget_float(float(raw[0]), float(raw[1]))
                dist = math.hypot(float(pos.x()-wp.x()), float(pos.y()-wp.y()))
                candidate = (not preferred, dist, bi, pi)
                if dist <= 12.0 and (best is None or candidate < best):
                    best = candidate
        return None if best is None else best[2:]

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position().toPoint()
        if self.scale_bar_overlay_visible and any(bar.get("guide") for bar in self.scale_bar_overlay):
            if not self._guide_timer.isActive():
                self.update()
            self._guide_timer.start(650)
        if self._middle_drag:
            delta = pos - self._last_mouse
            self.pan += delta
            self._last_mouse = pos
            self.viewChanged.emit()
            self.update()
            event.accept()
            return
        if self._active_scale_point is not None or self._active_handle or self._active_camera_anchor_index is not None:
            try:
                x, y = self.widget_to_source_float(pos, allow_outside=True)
            except ValueError:
                return
        if self._active_scale_point is not None:
            self._active_scale_point_position = (float(x), float(y))
            bi, pi = self._active_scale_point
            self.scalePointDragged.emit(int(bi), int(pi), float(x), float(y))
            return
        if self._active_handle:
            self.drag_pending_handle(self._active_handle, x, y)
            return
        if self._active_camera_anchor_index is not None:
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
            try:
                coord = self.widget_to_source_float(event.position(), allow_outside=True)
                ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self.mouseVideoRightClicked.emit(coord[0], coord[1], ctrl, shift)
            except ValueError:
                self.confirmRequested.emit()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self.marker_pick_active or self.allow_outside_click:
                if self.picture_size is not None:
                    coord = self.widget_to_video(pos, allow_outside=True)
                    if coord is not None:
                        self.mouseVideoClicked.emit(*coord, False, False)
                event.accept()
                return
            try:
                source = self.widget_to_source_float(event.position(), allow_outside=True)
            except ValueError:
                return
            # Ctrl+click is reserved for whole-line selection (e.g. real-angle
            # constraints).  Even when the pointer is over an endpoint/middle
            # point, let the normal click path reach MainWindow so the owning
            # line is selected instead of starting a point drag.
            scale_point = None
            if not (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                scale_point = self.hit_scale_point_marker(pos)
            if scale_point is not None:
                x, y = source
                self._active_scale_point = (int(scale_point[0]), int(scale_point[1]))
                self._active_scale_point_position = (float(x), float(y))
                self.scalePointDragStarted.emit(int(scale_point[0]), int(scale_point[1]), float(x), float(y))
                event.accept()
                return
            camera_anchor = self.hit_camera_anchor_marker(pos)
            if camera_anchor is not None:
                self.cameraAnchorSelected.emit(int(camera_anchor))
                self._active_camera_anchor_index = int(camera_anchor)
                self._active_camera_anchor_position = source
                self.cameraAnchorDragStarted.emit(int(camera_anchor))
                return
            handle = self.hit_pending_handle(pos)
            if handle is not None:
                self._active_handle = handle
                return
            if self.draw_mode:
                coord = tuple(round(v) for v in source)
                self._drawing = True
                self._draw_start_video = coord
                self._draw_current_video = coord
                self.update()
            else:
                ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                self.mouseVideoClicked.emit(*source, ctrl, shift)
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
        if self.scale_bar_edit_enabled and event.button() == Qt.MouseButton.LeftButton:
            try:
                source = self.widget_to_source_float(event.position(), allow_outside=True)
            except ValueError:
                return
            self.scaleSegmentDoubleClicked.emit(*source)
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
            x2, y2 = self.widget_to_video(event.position().toPoint(), allow_outside=True) or self._draw_current_video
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


class ZoomVideoCanvas(_VideoCanvasMixin, QOpenGLWidget):
    """Video and annotations composited into the OpenGL window surface."""

    def paintGL(self):
        self.paint_canvas()


class RasterVideoCanvas(_VideoCanvasMixin, QWidget):
    """A regular QWidget keeps the entire window independent of OpenGL."""
    frameSwapped = Signal()
    render_gpu_name = "Qt raster (CPU)"

    def paintEvent(self, event):
        self.paint_canvas()
        self.frameSwapped.emit()

    def isValid(self):
        return True

    def refresh_gl_static_overlay_packet(self, *, force=False):
        return False
