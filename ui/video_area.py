from app.i18n import tr
from PySide6.QtWidgets import QWidget, QStackedLayout
from ui.video_canvas import RasterVideoCanvas, ZoomVideoCanvas


class VideoAreaMixin:
    def _build_video_area(self):
        self.video_container = QWidget()
        self.video_stack = QStackedLayout(self.video_container)
        self.video_stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self.video_stack.setContentsMargins(0, 0, 0, 0)
        self.canvas = RasterVideoCanvas() if self.raster_only else ZoomVideoCanvas()
        self.canvas.mouseVideoMoved.connect(self.update_mouse_coord)
        self.canvas.mouseVideoClicked.connect(self.handle_canvas_click)
        self.canvas.mouseVideoDoubleClicked.connect(self.handle_preview_double_click)
        self.canvas.scaleSegmentDoubleClicked.connect(self.handle_scale_double_click)
        self.canvas.mouseVideoRightClicked.connect(self.handle_canvas_right_click)
        self.canvas.confirmRequested.connect(self.handle_canvas_confirm_requested)
        self.canvas.wheelFrame.connect(self.step_frame)
        self.canvas.frameSwapped.connect(self.note_video_presented)
        self.canvas.boxDrawn.connect(self.handle_drawn_box)
        self.canvas.boxDrawRejected.connect(lambda:self.statusBar().showMessage(
            tr('Selection failed: rectangle too small. Selection unchanged.'),5000)
            if self.pending_draw_context == 'select_range' else None)
        self.canvas.boxAdjusted.connect(self.handle_adjusted_box)
        self.canvas.cameraAnchorSelected.connect(self.select_camera_anchor)
        self.canvas.cameraAnchorDragStarted.connect(
            self.begin_camera_motion_anchor_drag
        )
        self.canvas.cameraAnchorMoved.connect(self.move_camera_motion_anchor)
        self.canvas.cameraAnchorDragFinished.connect(
            self.finish_camera_motion_anchor_drag
        )
        self.canvas.scalePointDragStarted.connect(self.begin_scale_point_drag)
        self.canvas.scalePointDragged.connect(self.move_scale_point_drag)
        self.canvas.scalePointDragFinished.connect(self.finish_scale_point_drag)
        self.canvas.viewChanged.connect(self.sync_player_view_to_canvas)
        self.canvas.viewChanged.connect(self.refresh_scale_bar_overlay)
        self.canvas.mpvFrameReady.connect(self.handle_mpv_gl_frame_ready)
        self.canvas.mpvFrameStaged.connect(self.handle_mpv_gl_frame_staged)
        self.canvas.glOverlayFailed.connect(self.handle_gl_overlay_failure)
        self.canvas.glOverlayMetrics.connect(self.handle_gl_overlay_metrics)
        self.canvas.glVideoFailed.connect(self.handle_gl_video_failure)
        self.canvas.glVideoMetrics.connect(self.handle_gl_video_metrics)
        self.video_stack.addWidget(self.canvas)
        self.video_container.installEventFilter(self)
