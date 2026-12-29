from app.i18n import tr
from workers.annotation_edit import EditCancelled
from ui.help_text import help_message, set_help
import copy
import math
import time
from bisect import bisect_left
from collections import deque
from uuid import uuid4
from dataclasses import replace
from tracking.tracking_geometry import rotate_offset

from PySide6.QtCore import QObject, QTimer, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication

from core.camera_geometry import FLOAT_CAMERA
from core.reviewer_core import safe_float
from tracking.tracking_models import TrackingBuffer, centered_box
from tracking.tracking_worker import TrackingWorker
from tracking.yolo_client import YoloROIClient


RECENT_TRACKING_SEED_FRAMES = 6


class TrackingController(QObject):
    def __init__(self, window, panel):
        super().__init__(window)
        self.window = window
        self.closed = False
        self.panel = panel
        self.buffer = None
        self.manual_active = False
        self.template_box = None
        self.template_size = (19, 19)
        self.search_size = (90, 90)
        self.search_offset = (0., 0.)
        self.fixed_search_center = None
        self._search_placement = None
        self._seed_preview_frame = None
        self.session = None
        self.path = ""
        self.generation = 0
        self.engine_token = ""
        self.engine = None
        self.template_bank = {}
        self.template_namespace = None
        self.template_identity = None
        self.background_box = None
        self.template_ready = False
        self.armed = self.running = self.held = self.busy = False
        self.cursor = None
        self.internal_display = False
        self.worker = TrackingWorker(self)
        self.refiner = TrackingWorker(self)
        self.worker.completed.connect(self.accept)
        self.refiner.completed.connect(self.accept_refine)
        self.yolo = YoloROIClient(self)
        self.yolo.completed.connect(self.accept_refine)
        self.yolo.status.connect(self.status)
        self.yolo.busyChanged.connect(lambda busy:self.window.set_background_progress('tracking-yolo',
            (((tr('Refining with YOLO...') if self.yolo.ready else tr('Loading YOLO model...')) if busy else None))))
        self.timer = QTimer(self)
        self.timer.setInterval(5)
        self.timer.timeout.connect(self.tick)
        self.pending_result = None
        self.last_display_time = 0.
        # Auto can process ahead; the visible frame remains tied to its image.
        self._run_frame = None
        self._preview_pending = None
        self._preview_count = 0
        self._preview_pose = None
        self.rate_points = deque()
        self.blocked_frame = None
        self.overwrite_run = False
        self.curve_preview = None
        self.completed_track_id = None
        self.auto_paused = False
        self.rate_limited = False
        self.camera_anchor = None
        self.failure = None
        self.manual_recovery_frame = None
        self.curve_busy = False
        self.curve_committing = False
        self.alt_state = None
        self.alt_release_pending = False
        self.guided_keyboard = False
        self.rapid_manual = False
        self.rapid_last_frame = None
        self.rapid_next_due = 0.
        self.rapid_timer = QTimer(self)
        self.rapid_timer.setInterval(5)
        self.rapid_timer.timeout.connect(self.rapid_tick)
        from tracking.trajectory_worker import TrajectoryWorker
        self.curve_worker = TrajectoryWorker(self)
        self.curve_worker.completed.connect(self.accept_curve)
        from ui.point_tracking import PointTracking
        self.points = PointTracking(self)

    def status(self, text, *, frame_only=False):
        text=tr(text)
        self.window.set_background_progress('tracking-curve',((text if self.curve_busy else None)))
        count = len(self.buffer.rows) + len(self.buffer.deleted) if self.buffer else 0
        self.panel.status.setText(tr('{v0}  Pending: {v1}', v0=(text), v1=(count)))
        self.panel.status.setToolTip(tr(self.panel.status.text()))
        self.window.trajectory_panel.setToolTip(tr(self.panel.status.text()))
        if self.window.command_mode_tabs.currentWidget() is self.window.edit_tab_widget:
            self.window.statusBar().showMessage(tr(self.panel.status.text()))
        if frame_only:
            self.window.update_tracking_result_controls()
        else:
            self.window.update_tracking_controls()

    def refresh_choices(self):
        if self.buffer:
            return
        session = self.window.session
        df = session.working_df
        key = (id(session), id(df), session.navigation_revision, tuple(self.window.class_names))
        if getattr(self, '_class_choices_key', None) == key:
            return
        names = getattr(session, 'annotation_classes', None)
        if names is None and "class" in df:
            names = df["class"].dropna().astype(str).unique()
        if names is not None:
            for name in dict.fromkeys([*self.window.class_names, *names]):
                if self.panel.class_name.findText(name) < 0:
                    self.panel.class_name.addItem(name)
        self._class_choices_key = key

    def new_id(self):
        self.window._tracking_selection_id = None
        self.panel.track_id.setText(str(max(0, self.window.session.max_numeric_track_id) + 1))

    def retain_templates(self):
        if self.template_identity is not None:
            if self.engine is not None and self.engine.templates:
                from media.video_timeline import get_video_timeline
                book = get_video_timeline(self.window.session.video_path)
                if book is not None and not book.active:
                    frame = self.engine.predictor.frame
                    self.engine._predictor_picture_ref = (frame, book.reference(frame))
                self.template_bank[self.template_identity] = (self.engine, self.template_box,
                    self.fixed_search_center, self.search_offset, self.background_box)
            else:
                self.template_bank.pop(self.template_identity, None)

    def sync_idle_templates(self):
        if self.buffer is not None:
            return
        namespace = (self.window.session, str(self.window.session.video_path))
        if namespace != self.template_namespace:
            self.completed_track_id = None
            self.template_bank.clear()
            self.template_namespace = namespace
            self.template_identity = None
            self.engine = None
            self.template_box = self.fixed_search_center = self.background_box = None
            self.search_offset = (0., 0.)
            self.template_ready = False
            self.engine_token = ''
        text = self.panel.track_id.text().strip()
        identity = ('camera', self.camera_anchor) if self.camera_anchor is not None else ('track', int(text)) if text.isdecimal() else None
        if identity == self.template_identity:
            return
        self.retain_templates()
        self.template_identity = identity
        saved = self.template_bank.get(identity)
        self.engine, self.template_box, self.fixed_search_center, self.search_offset, self.background_box = saved or (None, None, None, (0., 0.), None)
        self.template_ready = self.engine is not None
        self.engine_token = uuid4().hex if self.engine is not None else ''

    def begin(self, mode):
        if not self.window.require_video_index():
            return False
        if self.buffer:
            self.buffer.mode = mode
            return True
        if not self.finish():
            return False
        window = self.window
        if not window.session.video_path or window.session.width <= 0 or window.session.height <= 0:
            self.status(tr("Open a video first."))
            return False
        track_id = 0 if self.camera_anchor is not None else window.confirm_tracking_id(
            setup=mode in ('Manual', 'Auto') and not self.points.active, confirm_existing=mode != 'Delete')
        if track_id is None:
            return False
        self.sync_idle_templates()
        if not window.prepare_for_annotation_edit():
            return False
        if window.finalize_continuous_change() is False:
            return False
        if window.playback_is_running():
            window.toggle_play()
        window.cancel_exact_paused_request(clear_visible=False)
        window.clear_mpv_gl_pending_seek()
        window.begin_processing(tr('Preparing tracking...'))
        try:
            if track_id < 0:
                raise ValueError("Track ID must be non-negative")
            if self.camera_anchor is not None:
                from tracking.camera_tracking import CameraAnchorBuffer
                self.buffer = CameraAnchorBuffer(self.camera_snapshot["camera_motion_keyframes"], self.camera_anchor,
                                                 floating=self.camera_snapshot.get('camera_geometry_version') == FLOAT_CAMERA)
                self.buffer.video_path = window.session.video_path
            else:
                self.buffer = TrackingBuffer(window.session, track_id, self.panel.class_name.currentText(), mode)
        except ValueError as exc:
            self.status(str(exc))
            return False
        finally:window.end_processing()
        self.session, self.path = window.session, str(window.session.video_path)
        self.previous_selection = (set(window.selected_track_ids), window.active_track_id)
        if self.camera_anchor is None:
            window.selected_track_ids = {track_id}
            window.active_track_id = track_id
        window.invalidate_manual_overlay_caches()
        self.generation += 1
        for widget in self.panel.identity:
            widget.setEnabled(False)
        return True

    def start_manual(self):
        if self.points.active:
            return self.points.begin()
        if self.buffer and self.buffer.mode == "Manual" and self.manual_active:
            self.manual_active = False
            self.pause()
            self.status(tr("Manual paused. Resume continues adding points."))
            return
        if self.curve_preview is not None:
            self.status(tr("Apply or discard the curve preview first."))
            return
        if self.begin("Manual"):
            self.pause()
            self.window.reset_tracking_canvas_tools()
            self.manual_active = True
            self.status(tr("Click target centers. Finish commits the whole session."))
            if self.panel.assist.currentText() == "YOLO":
                self.prepare_yolo()
        self.window.update_tracking_controls()

    def prepare_yolo(self):
        spec = self.window.tracking_yolo_launch_spec()
        if spec is None:
            return False
        self.yolo.configure(spec)
        return True

    def assist_changed(self, text):
        self.refiner.cancel_pending()
        self.window.set_background_progress('tracking-refine')
        self.yolo.cancel_pending()
        if text != "YOLO":
            self.yolo.stop_then()
        elif self.manual_active:
            self.prepare_yolo()

    def continuation_rows(self, track_id=None):
        """Return the recent directional seed and the closest box for size defaults."""
        if self.camera_anchor is not None:
            return None, None
        current = self.window.current_frame
        session = self.window.session
        if track_id is None:
            if self.buffer is None:
                return None, None
            pending = self.buffer.merged_rows()
            frames = sorted(pending)
        else:
            pending = None
            frames = session.track_frames(track_id, kept_only=False)
        split = bisect_left(frames, current)
        nearby = frames[max(0, split - 1):split + 2]
        seed, nearest = None, None
        for frame in sorted(nearby, key=lambda frame: (abs(frame - current), (frame - current) * self.direction)):
            if pending is not None:
                row = pending[frame]
            else:
                rows = session.frame_rows(frame)
                rows = rows.loc[rows.track_id.eq(track_id)] if 'track_id' in rows else rows.iloc[:0]
                if rows.empty:
                    continue
                row = rows.iloc[0]
            width, height = (safe_float(row[key], 0) for key in ("w", "h"))
            if min(width, height) <= 0:
                continue
            if nearest is None:
                nearest = row
            x, y = (safe_float(row[key]) for key in ("x", "y"))
            if (0 <= (current - frame) * self.direction <= RECENT_TRACKING_SEED_FRAMES
                    and -width / 2 < x < session.width + width / 2
                    and -height / 2 < y < session.height + height / 2):
                seed = row
                break
        return seed, nearest

    def arm_keyframe(self, *, reuse_existing=True):
        if self.points.active:
            return self.points.start(seed_only=True)
        if self.curve_preview is not None:
            self.status(tr("Apply or discard the curve preview first."))
            return
        if self.armed:
            self.armed = False
            self.template_ready = self.engine is not None
            self.status(tr("Template selection canceled."))
            return
        if self.begin("Auto"):
            self.pause()
            self.window.reset_tracking_canvas_tools()
            self.armed = True
            self.template_ready = False
            self.manual_active = False
            seed, nearest = self.continuation_rows()
            if reuse_existing and seed is not None:
                self.set_keyframe(seed, source_frame=int(seed['frame']))
                return
            if nearest is not None:
                row = seed if seed is not None else nearest
                self.template_size = (float(row['w']), float(row['h']))
            self.status(tr("Click target center to set template and fixed search center."))
        self.window.update_tracking_controls()

    @property
    def direction(self):
        return -1 if self.panel.reverse.isChecked() else 1

    def direction_changed(self, _checked):
        self.pause()
        self.manual_recovery_frame = None
        self.blocked_frame = None
        self.resume_current = False
        self.status(((tr("Reverse selected: track toward frame 1.") if self.direction < 0 else tr("Forward selected: track toward the end."))))
        self.window.canvas.update()

    def start_auto(self, *, from_keyboard=False):
        if self.rapid_manual:
            self.stop_rapid_manual()
            return
        if self.running:
            self.pause()
            self.status(tr("Auto paused. Resume continues from the current frame."))
            return
        if self.curve_preview is not None:
            self.status(tr("Apply or discard the curve preview before running Auto."))
            return
        if self.points.active:
            return self.points.start()
        new_session = self.buffer is None
        if new_session and not self.begin('Auto'):
            return
        if self.window.playback_is_running():
            self.window.toggle_play()
        if self.busy and not self.template_ready:
            return
        if self.armed:
            self.status(tr("Click target center to set template and fixed search center."))
            return
        if self.camera_anchor is None and (new_session or (self.engine is None and not self.manual_active)):
            seed, nearest = self.continuation_rows()
            if seed is not None:
                self.set_keyframe(seed, source_frame=int(seed['frame']), start_after=from_keyboard)
                return
            if nearest is not None and self.engine is not None:
                self.arm_keyframe(reuse_existing=False)
                return
        if self.engine is None:
            self.start_manual()
            return
        if not any(sample.get("enabled", True) for sample in self.engine.templates):
            self.status(tr("Enable at least one template in Templates."))
            return
        if not self.buffer:
            self.status(tr("Set a template first."))
            return
        self.confirm_candidate()
        self.manual_recovery_frame = None
        self.template_ready = True
        self.window.reset_tracking_canvas_tools()
        current = self.window.current_frame
        step = self.direction
        row=self.buffer.merged_rows().get(current)
        max_lag = RECENT_TRACKING_SEED_FRAMES if self.camera_anchor is None else 1
        resume = (current not in self.buffer.rows and 0 < (current - self.engine.predictor.frame) * step <= max_lag)
        target = current if resume else current + step
        if not resume and self.engine.predictor.frame!=current and row is not None:
            if (current-self.engine.predictor.frame)*step<0:
                for sample in self.engine.templates: sample['template']=sample['original'].copy()
            self.engine.correct_position(row['x'],row['y'],current)
            self.template_box=dict(self.engine.box)
            self.reset_fixed_search_center()
        if self.failure is not None and self.failure['frame']==current:
            target=current
        if self.blocked_frame in (current, current + step):
            target = self.blocked_frame
        if self.blocked_frame == target and not self.panel.overwrite.isChecked():
            if not self.window.confirm_tracking_overwrite(self.blocked_frame):
                self.held = False
                return
            self.overwrite_run = True
        self.blocked_frame = None
        self.resume_current = target == current
        self.buffer.mode = "Auto"
        self.manual_active = False
        self.armed = False
        if from_keyboard and self.panel.guided.isChecked() and self.cursor is not None:
            self.held = self.guided_keyboard = True
        if self.panel.guided.isChecked() and not self.held:
            self.status(tr("Hold left mouse button near the target."))
            return
        self.auto_paused = False
        self.running = True
        self._run_frame = None
        self._preview_count = 0
        self._preview_pose = (current, *self.region_boxes())
        self.last_display_time = time.perf_counter()
        self.rate_points.clear()
        self.rate_points.append((self.last_display_time, self.window.current_frame))
        self.timer.start()
        self.status(((tr("Auto running in reverse.") if self.direction < 0 else tr("Auto running."))))
        self.tick()

    def pause(self, *, flush_preview=True):
        self.rapid_manual = False
        self.rapid_timer.stop()
        self.guided_keyboard = False
        if self.running:
            self.auto_paused = True
        if self.busy and not self.template_ready and self.engine is not None:
            self.template_box=dict(self.engine.box)
        self.template_ready=self.engine is not None
        self.pending_result = None
        self.overwrite_run = False
        self.running = self.held = self.busy = False
        self.timer.stop()
        self.generation += 1
        self.worker.cancel_pending()
        self.refiner.cancel_pending()
        self.yolo.cancel_pending()
        self.window.set_background_progress('tracking-work')
        self.window.set_background_progress('tracking-refine')
        if flush_preview:
            self.flush_preview()
        else:
            self._preview_pending = None
            self._preview_count = 0
        self._run_frame = None
        self._preview_pose = None
        self.window.update_tracking_controls()

    def preview_stride_changed(self, _value):
        self.flush_preview()

    def flush_preview(self):
        pending, self._preview_pending = self._preview_pending, None
        self._preview_count = 0
        if pending is not None and not self.closed:
            self.display(*pending)
            self._preview_pose = (pending[0], *self.region_boxes())
        self._run_frame = None

    def request(self, action, frame, *, origin=None, **extra):
        self.busy = True
        message={'keyframe':'Preparing tracking template...','weights':'Calculating tracking weights...',
                 'match':'Tracking target...','decode':'Loading tracking frame...'}.get(action,'Tracking...')
        self.window.set_background_progress('tracking-work',message)
        source_engine = extra.pop('engine', self.engine)
        settings = self.settings()
        if action == 'keyframe' and extra.get('reuse_annotation'):
            settings = replace(settings, mark_offset=(0., 0.))
        if action=='match':
            self._search_placement = None
            engine=copy.copy(source_engine);engine.settings=settings
            center=engine.search_center(frame,extra.get('cursor'))
            extra['search_box']=dict(x=center[0],y=center[1],w=self.search_size[0],h=self.search_size[1])
            rotation = engine.search_rotation()
            if rotation:
                extra['search_box']['rotation'] = rotation
        self.worker.submit(dict(action=action, frame=frame,
            origin=self.window.current_frame if origin is None else origin,
            direction=self.direction,
            generation=self.generation, path=self.path, engine_token=self.engine_token,
            settings=settings, engine=source_engine, **extra))

    def tick(self, *, origin=None):
        if self.internal_display:
            return
        if self.pending_result is not None:
            if time.perf_counter() >= self.last_display_time + self.match_interval():
                result, self.pending_result = self.pending_result, None
                self.accept(result, paced=True)
            return
        if not self.running or self.busy or not self.buffer:
            return
        if self.points.active:
            self.points.tick()
            return
        if self.panel.guided.isChecked() and (not self.held or self.cursor is None):
            self.pause()
            return
        current = (self.window.current_frame if self._run_frame is None else self._run_frame) if origin is None else origin
        target = current + (0 if getattr(self, "resume_current", False) else self.direction)
        if not 1 <= target <= self.window.session.total_frames:
            if origin is not None:
                return
            self.pause()
            self.status(((tr("Start of video. Finish to commit.") if target < 1 else tr("End of video. Finish to commit."))))
            return
        if target not in self.buffer.deleted and (target in self.buffer.original or target in self.buffer.rows) and not (self.panel.overwrite.isChecked() or self.overwrite_run):
            if origin is not None:
                return
            self.pause()
            self.blocked_frame = target
            self.status(tr('Frame {v0} already has this ID. Run Auto to confirm overwriting, or enable Overwrite.', v0=(target)))
            return
        self.resume_current = False
        self.request("match", target, origin=current, cursor=self.cursor if self.panel.guided.isChecked() else None)

    def settings(self):
        return replace(self.window.tracking_settings(),
            search_width=int(round(self.search_size[0])), search_height=int(round(self.search_size[1])),
            search_offset=self.search_offset, fixed_center=self.fixed_search_center)

    def reset_fixed_search_center(self):
        x, y = self.engine.box['x'], self.engine.box['y']
        dx, dy = rotate_offset(*self.search_offset, self.engine.search_rotation())
        self.fixed_search_center = x + dx, y + dy

    def placed_search_center(self):
        placement = self._search_placement
        return placement[1] if placement is not None and placement[0] == self.window.current_frame else None

    def set_keyframe(self, box, *, source_frame=None, start_after=None, search_center=None):
        if search_center is None and source_frame in (None, self.window.current_frame):
            search_center = self.placed_search_center()
            if search_center is None and self.panel.edit_template.isChecked():
                search = self.search_box()
                if search is not None:
                    search_center = search['x'], search['y']
        self._search_placement = None
        self._seed_preview_frame = None
        self.pause()
        self.failure = None
        self.manual_recovery_frame = None
        self.armed = False
        self.template_ready = False
        self.template_box = self.box(box["x"], box["y"], round(box["w"]), round(box["h"]))
        self.template_size = (self.template_box["w"], self.template_box["h"])
        if self.camera_anchor is not None:
            row = self.buffer.merged_rows().get(self.window.current_frame)
            if row:
                for edit,key in ((self.panel.offset_x,'x'),(self.panel.offset_y,'y')):
                    edit.blockSignals(True)
                    edit.setValue(row[key]-self.template_box[key])
                    edit.blockSignals(False)
        x, y = self.template_box['x'], self.template_box['y']
        if search_center is not None:
            self.search_offset = (search_center[0] - x, search_center[1] - y)
        self.fixed_search_center = (x + self.search_offset[0], y + self.search_offset[1])
        self.engine_token = uuid4().hex
        self.window.update_tracking_controls()
        if source_frame is None:
            self.request("keyframe", self.window.current_frame, box=self.template_box)
        else:
            self.request("keyframe", source_frame, box=self.template_box,
                         reuse_annotation=True, start_after=start_after)

    def region_boxes(self):
        """Describe the template reference and its search window on the same picture."""
        frame = self.window.current_frame
        editing_template = self.panel.edit_template.isChecked()
        template = self.template_box
        drag = self.window.tracking_input.drag
        center = None
        search = None
        rotation = 0.
        if self.armed and self.cursor is not None:
            template = self.box(*self.cursor, *self.template_size)
            center = self.placed_search_center()
        elif template is None:
            return None, None
        elif self.failure is not None and self.failure['frame'] == frame and not editing_template:
            search = dict(self.failure['search'])
            rotation = search.get('rotation', 0.)
        elif self.engine is not None and not (self.busy and not self.template_ready):
            engine = copy.copy(self.engine)
            engine.settings = self.settings()
            if editing_template:
                # The new template is sampled in the source image axes.
                engine.settings = replace(engine.settings, rotation_range=0.)
            rotation = engine.search_rotation()
            guided = self.panel.guided.isChecked() and not (editing_template or self.panel.edit_search.isChecked())
            center = engine.search_center(frame, self.cursor if guided else None)
        if search is None:
            dx, dy = rotate_offset(*self.search_offset, rotation)
            if editing_template:
                if drag is not None and drag['kind'] == 'template':
                    center = drag['search_center']
                else:
                    center = self.placed_search_center() or center
            if center is None:
                center = template['x'] + dx, template['y'] + dy
            search = dict(x=float(center[0]), y=float(center[1]), w=self.search_size[0], h=self.search_size[1])
            if rotation:
                search['rotation'] = rotation

        if (drag is not None and drag['kind'] == 'template') or (self.armed and self.cursor is not None):
            return dict(template), search
        dx, dy = rotate_offset(*self.search_offset, rotation)
        reference = dict(template, x=search['x'] - dx, y=search['y'] - dy)
        if rotation and self.engine is not None:
            sample = self.engine.templates[self.engine.active_template]['box']
            reference.update(w=sample['w'] * self.engine.last_scale, h=sample['h'] * self.engine.last_scale,
                             rotation=rotation)
        return reference, search

    def search_box(self):
        return self.region_boxes()[1]

    def template_area_box(self):
        return self.region_boxes()[0]

    def set_search_box(self, box, *, template_center=None):
        self.fixed_search_center = (box["x"], box["y"])
        self.search_size = (max(2, round(box["w"])), max(2, round(box["h"])))
        if template_center is not None:
            dx = box['x'] - template_center[0]
            dy = box['y'] - template_center[1]
            self.search_offset = rotate_offset(dx, dy, -box.get('rotation', 0.))
            self._search_placement = (self.window.current_frame, self.fixed_search_center)
        if self.template_box is not None:
            dx, dy = rotate_offset(*self.search_offset, box.get('rotation', 0.))
            self.template_box = dict(self.template_box,
                x=box['x']-dx, y=box['y']-dy)
            if self.engine is not None:
                engine = copy.copy(self.engine)
                engine.box = dict(self.engine.box)
                engine.weight_state = copy.deepcopy(self.engine.weight_state)
                mark_x, mark_y = engine.offset_vector()
                engine.correct_position(self.template_box['x']+mark_x, self.template_box['y']+mark_y, self.window.current_frame)
                self.engine = engine
        if self.failure is not None:
            self.failure['search']=dict(box)
            self.failure['template']=dict(self.template_box)
            self.failure['match']=None
        self.window.canvas.update()

    def box(self, x, y, width, height):
        return centered_box(x, y, width, height, self.session.width, self.session.height,
                            allow_outside=self.camera_anchor is None)

    def manual_box_size(self):
        if self.engine is not None and self.buffer.mode == 'Auto' and self.panel.box_mode.currentText()!='Fixed box':
            return self.engine.box['w'], self.engine.box['h']
        width, height = self.panel.manual_width.value(), self.panel.manual_height.value()
        if self.panel.box_mode.currentText() == "Previous box":
            frame = self.window.current_frame
            previous = [f for f in self.buffer.rows.keys() | self.buffer.original.keys() if (frame - f) * self.direction > 0]
            if previous:
                key = min(previous, key=lambda f: abs(frame - f))
                row = self.buffer.rows.get(key) or self.buffer.original[key][0]
                width, height = row["w"], row["h"]
        return width, height

    def output_box(self, box, rotation=0.):
        if self.camera_anchor is not None or self.panel.box_mode.currentText()!='Fixed box':return box
        width,height=self.panel.manual_width.value(),self.panel.manual_height.value()
        angle=math.radians(rotation);c,s=abs(math.cos(angle)),abs(math.sin(angle))
        return self.box(box['x'],box['y'],c*width+s*height,s*width+c*height)

    def box_size_changed(self, *_args):
        if self.buffer is None or self.camera_anchor is not None:return
        self.flush_preview()
        row=self.buffer.rows.get(self.window.current_frame)
        if row is not None and self.panel.box_mode.currentText()=='Fixed box':
            row.update(self.output_box(row,float(row.get('match_rotation_deg',0.) or 0.)))
            self.buffer.touch(self.window.current_frame);self.buffer.amend(self.window.current_frame)
        self.window.schedule_tracking_overlay_refresh()

    def manual_point(self, x, y, *, advance=None, recover=True):
        if self.points.active:
            return self.points.mark((x,y))
        if self.window.playback_is_running():
            self.window.toggle_play()
        frame = self.window.current_frame
        self.blocked_frame = None
        retry_engine = (copy.deepcopy(self.engine) if recover and self.engine is not None
            and (self.failure is not None or self.manual_recovery_frame is not None) else None)
        width, height = self.manual_box_size()
        box = self.box(x, y, width, height)
        if self.camera_anchor is not None:
            box.update(x=min(max(0.,x),self.session.width-1),y=min(max(0.,y),self.session.height-1))
        row = self.buffer.put(frame, box, "manual_point")
        if self.engine:
            self.template_ready=True
            self.engine.correct_position(row["x"], row["y"], frame)
            self.reset_fixed_search_center()
            self.template_box = dict(self.engine.box)
        self.auto_paused = self.engine is not None
        self.window.schedule_recovery_snapshot("tracking-pending")
        self.window.schedule_tracking_overlay_refresh()
        self.status(tr('Marked frame {v0}. Space toggles tracking; right-click/Enter finishes.', v0=(frame)))
        next_frame = frame + self.direction
        auto_next = self.panel.auto_next.isChecked() if advance is None else advance
        if retry_engine is not None:
            advance_frame=next_frame if auto_next and 1<=next_frame<=self.session.total_frames else None
            self.request('match',frame,engine=retry_engine,recovery=dict(box),advance_after=advance_frame)
            self.status(tr('Manual correction recorded; retrying near the clicked position...'))
        elif auto_next and 1 <= next_frame <= self.session.total_frames:
            self.request("decode", next_frame)
        self.submit_assist(frame, row, anchor=(x, y))

    def start_rapid_manual(self):
        if self.rapid_manual:
            return True
        if not self.manual_active or self.buffer is None or self.armed or self.curve_preview is not None:
            return False
        self.pause()
        self.failure = None
        self.manual_recovery_frame = None
        if self.alt_state is not None:
            self.alt_state.update(new=False, running=False, manual=True)
        self.rapid_manual = True
        self.rapid_last_frame = None
        self.rapid_next_due = 0.
        self.rapid_timer.start()
        self.rapid_tick()
        return True

    def stop_rapid_manual(self):
        if self.rapid_manual:
            self.rapid_manual = False
            self.rapid_timer.stop()
            self.status(tr('Continuous manual input paused; pending points retained.'))

    def rapid_tick(self):
        if not self.rapid_manual:
            return
        required = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        if QApplication.keyboardModifiers() & required != required:
            self.stop_rapid_manual()
            return
        if self.busy or time.perf_counter() < self.rapid_next_due:
            return
        if self.buffer is None or not self.manual_active or self.closed:
            self.stop_rapid_manual()
            return
        if self.rapid_last_frame == self.window.current_frame:
            if not 1 <= self.window.current_frame+self.direction <= self.session.total_frames:
                self.stop_rapid_manual()
            return
        canvas = self.window.canvas
        pos = canvas.mapFromGlobal(QCursor.pos())
        point = (self.window.tracking_input.source_point(pos, allow_outside=self.camera_anchor is None)
                 if canvas.rect().contains(pos) else None)
        if point is None:
            self.stop_rapid_manual()
            return
        self.rapid_last_frame = self.window.current_frame
        self.rapid_next_due = time.perf_counter()+self.match_interval()
        self.manual_point(*point, advance=True, recover=False)

    def confirm_candidate(self):
        failure = self.failure
        match = failure.get('match') if failure and failure['frame'] == self.window.current_frame else None
        if match is None or self.engine is None or self.buffer is None:
            return False
        if not all(math.isfinite(value) for value in (match.x, match.y, match.best_score)):
            return False
        self.pause()
        engine = self.engine
        engine.active_template = next((i for i, sample in enumerate(engine.templates)
                                       if sample['frame'] == match.template_frame), engine.active_template)
        engine.last_rotation, engine.last_scale = match.rotation, match.scale
        engine.box = self.box(match.x, match.y, match.width or failure['template']['w'], match.height or failure['template']['h'])
        box = engine.marked_box(self.session.width, self.session.height)
        box=self.output_box(box,match.rotation)
        engine.correct_position(box['x'], box['y'], self.window.current_frame)
        self.template_box = dict(engine.box)
        self.reset_fixed_search_center()
        row = self.buffer.put(self.window.current_frame, box, 'manual_box', best_score=match.best_score,
                              second_score=match.second_score, margin=match.margin, template_frame=match.template_frame,
                              match_rotation_deg=match.rotation, match_scale=match.scale, recognition_x=match.x, recognition_y=match.y)
        self.failure = None
        self.submit_assist(self.window.current_frame, row)
        self.window.schedule_recovery_snapshot('tracking-pending')
        self.window.schedule_tracking_overlay_refresh()
        return True

    def assist_region(self):
        panel = getattr(self.window, 'region_panel', None)
        if panel is None:
            return None, {}
        panel.refresh()
        if not panel.region:
            return None, {}
        from ui.pose_profiles import model_id, profiles_for
        model = self.window.inference_ui.model_info
        if model_id(model) and model_id(model) == model_id(self.session.metadata):
            model = self.session.metadata
        return panel.config, profiles_for(self.window, model) if panel.region.keypoint else {}

    def submit_assist(self, frame, row, anchor=None):
        self.refresh_camera_preview(frame)
        if self.camera_anchor is not None:
            return
        assist = self.panel.assist.currentText()
        x, y, w, h = (row[k] for k in ("x", "y", "w", "h"))
        if (x - w / 2 < 0 or x + w / 2 > self.session.width
                or y - h / 2 < 0 or y + h / 2 > self.session.height):
            return  # Refining the visible fragment would replace the full box.
        refine = dict(action="refine", frame=frame, path=self.path, generation=self.generation, anchor=anchor,
            buffer_token=self.buffer.token, row_token=self.buffer.revisions[frame],
            box={key: float(row[key]) for key in ("x", "y", "w", "h")}, box_seed={key: float(row[key]) for key in ("x", "y", "w", "h")}, class_name=self.buffer.class_name, assist=assist)
        if assist == "YOLO":
            from media.video_timeline import get_video_timeline
            book = get_video_timeline(self.path)
            if book is not None and not book.active:
                ref = book.reference(frame)
                if 'seconds' in ref:
                    refine['picture_seconds'] = ref['seconds']
            if self.prepare_yolo():
                roi, profiles = self.assist_region()
                if roi:
                    refine.update(inference_roi=roi, pose_profiles=profiles)
                self.yolo.submit(refine)
        elif assist == "Edge":
            self.window.set_background_progress('tracking-refine',tr('Refining box edges...'))
            self.refiner.submit(refine)

    def valid(self, result):
        return (self.buffer is not None and result["generation"] == self.generation
                and self.session is self.window.session
                and self.path == str(self.window.session.video_path))

    def accept_refine(self, result):
        if result.get('pose_target'):
            if self.valid(result):
                self.points.accept(result)
            return
        if not self.valid(result) or result.get("assist") != self.panel.assist.currentText():
            return
        self.window.set_background_progress('tracking-refine')
        if result.get("error"):
            self.status(tr('{v0} assist: {v1}; fixed box retained.', v0=(result['assist']), v1=(result['error'])))
            return
        if not result.get("box"):
            return
        row = self.buffer.rows.get(result["frame"])
        if row is None or self.buffer.revisions[result["frame"]] != result["row_token"] or self.buffer.token != result["buffer_token"]:
            return
        from tracking.local_refine import bounded_assist_box
        refined = bounded_assist_box(result["box"], result["box_seed"] if "box_seed" in result else {k: row[k] for k in ("x", "y", "w", "h")}, self.session.width, self.session.height, result.get('anchor'))
        if refined is None:
            return
        if result['assist'] == 'YOLO':
            if (result.get('inference_roi'), result.get('pose_profiles', {})) != self.assist_region():
                return
        # The ROI point is evidence for this candidate only. Keep manual pose annotations unchanged.
        anchor = result['box'].get('roi_point')
        if not self.inside_region(dict(x=anchor[0], y=anchor[1]) if anchor else refined,result['frame']):
            return
        row.update(refined, position_source="yolo_assist" if result["assist"] == "YOLO" else "edge_assist")
        row.update(self.output_box(row,float(row.get('match_rotation_deg',0.) or 0.)))
        panel = getattr(self.window, 'region_panel', None)
        if self.camera_anchor is None and panel and panel.region:
            panel.region.at(result['frame']).constrain(row)
        if "assist_confidence" in result["box"]:
            row["assist_confidence"] = result["box"]["assist_confidence"]
        self.buffer.touch(result["frame"])
        self.buffer.amend(result["frame"])
        if self.engine and self.engine.predictor.frame == result["frame"]:
            self.engine.correct_position(row["x"], row["y"], result["frame"],
                human=row.get('position_source') in {'manual_point','manual_box'})
            self.reset_fixed_search_center()
            self.template_box = dict(self.engine.box)
        self.window.schedule_recovery_snapshot("tracking-refined")
        self.window.schedule_tracking_overlay_refresh()

    def recovery_session(self, deferred=False):
        if deferred and self.camera_anchor is None and self.buffer is not None:
            from tracking.tracking_models import DeferredTrackingRecovery
            key = (id(self.window.session), self.window._annotation_revision)
            if getattr(self, '_recovery_base_key', None) != key:
                self._recovery_base = self.window.session.copy_for_recovery()
                self._recovery_base_key = key
            buffer = self.buffer
            return DeferredTrackingRecovery(self._recovery_base, buffer.original,
                buffer.frozen_blocks(), frozenset(buffer.deleted), buffer.track_id, buffer.class_name, buffer.mode)
        snapshot = self.window.session.copy_for_recovery()
        if self.camera_anchor is None and self.buffer and (self.buffer.rows or self.buffer.deleted):
            snapshot.add_command(self.buffer.command())
        return snapshot

    def inside_region(self, box, frame=None):
        panel = getattr(self.window, 'region_panel', None)
        return (panel is None or self.camera_anchor is not None or
                panel.allows(box['x'], box['y'],frame))

    def accept(self, result, paced=False):
        if not self.valid(result):
            return
        if result["action"] == "match" and self.running and not paced:
            waiting_for_speed = time.perf_counter() < self.last_display_time + self.match_interval()
            if self.internal_display or waiting_for_speed:
                self.rate_limited = waiting_for_speed
                self.pending_result = result
                return
        if result["action"] == "match" and not paced:
            self.rate_limited = False
        self.busy = False
        self.window.set_background_progress('tracking-work')
        origin = self.window.current_frame if self._run_frame is None else self._run_frame
        visible_moved = (self._run_frame is not None and self._preview_pose is not None
                         and self.window.current_frame != self._preview_pose[0])
        if result["origin"] != origin or visible_moved:
            self.pause(flush_preview=False)
            if self.alt_release_pending:self.end_alt(resume=False)
            return
        if result.get("error"):
            if result.get('recovery'):
                self.manual_recovery_frame = None
            self.pause()
            self.status(result["error"])
            if self.alt_release_pending:self.end_alt(resume=False)
            return
        action, frame = result["action"], result["frame"]
        if action.startswith('pose_'):
            self.points.accept(result)
            return
        if action == 'weights':
            self.engine = result['engine']
            self.window.show_tracking_weights()
            self.status(help_message('weights.recalculated'))
            return
        if self.camera_anchor is not None and result.get('box') is not None and action in ('keyframe','match'):
            engine=result['engine']
            dx,dy=engine.offset_vector()
            x, y = engine.box['x'] + dx, engine.box['y'] + dy
            if action == 'match' and not (0 <= x < self.session.width and 0 <= y < self.session.height):
                result.update(box=None, match=None, stop=True)
            else:
                if action == 'keyframe':
                    x = min(max(0., x), self.session.width - 1)
                    y = min(max(0., y), self.session.height - 1)
                result['box'] = dict(result['box'], x=x, y=y)
        if action == "keyframe":
            self.engine = result["engine"]
            for field,key in ((self.panel.manual_width,'w'),(self.panel.manual_height,'h')):
                field.blockSignals(True);field.setValue(round(self.engine.box[key]));field.blockSignals(False)
            from media.video_timeline import get_video_timeline
            book = get_video_timeline(self.path)
            if book is not None and not book.active:
                self.engine.templates[self.engine.active_template]['_picture_ref'] = book.reference(frame)
            self.template_box = dict(self.engine.box)
            self.template_size = (self.template_box["w"], self.template_box["h"])
            self.template_ready = True
            if result.get('reuse_annotation'):
                # The sampled frame may precede the visible frame. Keep its saved row and the current view.
                self._seed_preview_frame = self.window.current_frame
                self.status(tr('Template F{v0} ready ({v1} total). Run Auto or hold in Guided mode.',
                               v0=frame, v1=len(self.engine.templates)))
                self.window.schedule_tracking_overlay_refresh()
                if result.get('start_after') is not None:
                    self.start_auto(from_keyboard=result['start_after'])
                return
            row = self.buffer.put(frame, self.output_box(result["box"]), "manual_box")
            self.submit_assist(frame, row)
            self.status(tr('Template F{v0} ready ({v1} total). Run Auto or hold in Guided mode.', v0=(frame), v1=(len(self.engine.templates))))
        elif action == "match":
            if result.get('box') and self.camera_anchor is None:
                output = self.output_box(result['box'], result['match'].rotation)
                if not self.inside_region(output,frame):
                    self.pause(flush_preview=False)
                    self.status(tr('Automatic match outside ROI. Adjust manually or change ROI.'))
                    return
            self._seed_preview_frame = None
            recovery=result.get('recovery')
            near=True
            if recovery and result['box']:
                near=all(abs(result['box'][axis]-recovery[axis])<=max(3.,recovery[size]/2) for axis,size in (('x','w'),('y','h')))
                if not near:
                    result['box']=None
            if not recovery or result['box'] is not None:
                self.engine = result["engine"]
            self.template_ready=True
            self.template_box = dict(self.engine.box)
            match = result["match"]
            self.window.show_tracking_match(match)
            if result["box"]:
                scores=dict(best_score=match.best_score, second_score=match.second_score, margin=match.margin,
                    match_rotation_deg=match.rotation, match_scale=match.scale, template_frame=match.template_frame,
                    recognition_x=match.x, recognition_y=match.y)
                if recovery:
                    row=self.buffer.rows[frame]
                    row.update(scores)
                    self.buffer.touch(frame);self.buffer.amend(frame)
                    self.engine.correct_position(row['x'],row['y'],frame)
                    self.template_box = dict(self.engine.box)
                else:
                    panel = getattr(self.window, 'region_panel', None)
                    if self.camera_anchor is not None:
                        output = self.output_box(result["box"], match.rotation)
                    elif panel and panel.region and panel.region.anchor == 'fit_box':
                        output = dict(output)
                        panel.region.at(frame).constrain(output)
                    row = self.buffer.put(frame, output, "guided_track" if self.panel.guided.isChecked() else "template_track",**scores)
                self.submit_assist(frame, row)
                self.failure=None
                if recovery:
                    confirmed = self.manual_recovery_frame == frame - self.direction
                    self.manual_recovery_frame = None if confirmed else frame
                    if confirmed and self.alt_state is not None:
                        self.alt_state['running'] = True
                    self.running = (confirmed and self.alt_state is None
                        and (not self.panel.guided.isChecked() or self.held))
                    self.manual_active = not confirmed or self.alt_state is not None
                    self.auto_paused = not self.running
                    if self.running:self.timer.start()
            scores = f"score {match.best_score*100:.1f}%, second {match.second_score*100:.1f}%, margin {match.margin*100:.1f}%" if match else "No match"
            if match and match.width is not None:
                scores += f" · {match.rotation:+.1f}° / {match.scale:.3f}x"
            if result["stop"] or (recovery and not result['box']):
                self.manual_recovery_frame = None
                self.pause(flush_preview=False)
                candidate=dict(self.template_box)
                if match:
                    candidate.update(x=match.x,y=match.y,w=match.width or candidate['w'],h=match.height or candidate['h'])
                self.failure=dict(frame=frame,template=candidate,search=result.get('search_box') or self.search_box(),
                                  match=match if near else None)
                self.template_box=dict(candidate)
                reason='Candidate is outside the manual box.' if not near else scores
                confirm = ' Resume confirms this candidate.' if match is not None and near else ''
                self.status(tr('Paused at {v0}: {v1}.{v2} Alt+click to correct; Add Template updates appearance.', v0=(frame), v1=(reason), v2=(confirm)))
            else:
                detail = (' · manual position confirmed; mark the next frame to verify recovery.'
                    if recovery and self.manual_recovery_frame is not None else
                    " · rejected, no row" if not result["box"] else "")
                self.status(tr('Frame {v0}: {v1}', v0=(frame), v1=(scores)) + detail,
                            frame_only=self.running and not recovery)
        self.window.schedule_recovery_snapshot("tracking-pending")
        self._run_frame = frame if action == "match" and self.running else None
        if (
            action == "match" and self.running and not result.get("recovery")
            and result.get("advance_after") is None and not self.alt_release_pending
            and not self.panel.guided.isChecked()
        ):
            # The accepted engine can start the next frame while Qt prepares this one.
            self.tick(origin=frame)
        display_started = time.perf_counter()
        if action == "match":
            # Presentation work counts toward the interval between frames.
            self.last_display_time = display_started
        self._preview_pending = (frame, result["image"])
        self._preview_count += 1
        force_preview = (action != "match" or not self.running or result.get("recovery")
                         or result.get("advance_after") is not None or self.alt_release_pending)
        if force_preview or self._preview_count >= self.panel.preview_stride.value():
            self.flush_preview()
        if action == "match":
            now = time.perf_counter()
            self.rate_points.append((now, frame))
            while len(self.rate_points) > 2 and now-self.rate_points[0][0] > 2:
                self.rate_points.popleft()
            first_time, first_frame = self.rate_points[0]
            speed = abs(frame-first_frame)/max(.001, now-first_time)/max(1., self.session.fps)
            self.panel.rate_label.setText(tr('{v0:.2f}x', v0=(speed)) + tr(f" (limit {self.window.playback_speed():g}x)" if self.rate_limited else ""))
            set_help(self.panel.rate_label, help_message(
                'tracking_controller.rate_label', v0=result.get('decode_wait_ms', 0),
                v1=result.get('compute_ms', 0), v2=(now - display_started) * 1000,
            ))
            if result.get('advance_after') is not None:
                self.request('decode',result['advance_after'],resume_match=self.running)
            elif self.running:
                self.tick()
        elif action=='decode' and result.get('resume_match') and self.running:
            self.resume_current=True
            self.tick()
        if self.alt_release_pending and not self.busy:
            self.end_alt()

    def match_interval(self):
        return 1./max(1.,self.session.fps)/self.window.playback_speed()

    def display(self, frame, image):
        self.internal_display = True
        self.window.cancel_exact_paused_request(clear_visible=False)
        canvas = self.window.canvas
        canvas.set_defer_mpv_repaint(True, request_update=False)
        try:
            self.window.show_frame(frame, update_panels=False, frame_override=image, force_gl_video=True)
        finally:
            canvas.set_defer_mpv_repaint(False, request_update=True)
            self.internal_display = False
            self.window.update_tracking_timeline()

    def choose_template(self, index):
        if self.engine is None or not 0 <= index < len(self.engine.templates):
            return
        self.pause()
        self.engine.active_template = index
        sample = self.engine.templates[index]
        self.engine.box = dict(sample["box"])
        self.engine.last_rotation, self.engine.last_scale = 0., 1.
        self.engine.correct_position(sample["box"]["x"]+sample["offset"][0], sample["box"]["y"]+sample["offset"][1], sample["frame"])
        self.template_box = dict(sample["box"])
        self.reset_fixed_search_center()
        self.window.seek_frame(sample["frame"])
        self.window.update_tracking_controls()

    def quick_correct(self, x, y):
        """Manual takeover uses exactly the normal manual insertion path."""
        if self.curve_preview is not None:
            self.status(tr("Apply or discard the curve preview first."))
            return
        if self.buffer is None and not self.begin("Manual"):
            return
        if self.window.playback_is_running():
            self.window.toggle_play()
        previous_mode_auto = self.engine is not None
        self.pause()
        self.window.reset_tracking_canvas_tools()
        self.armed = False
        self.manual_active = True
        if previous_mode_auto:
            width, height = self.manual_box_size()
            self.panel.manual_width.setValue(round(width))
            self.panel.manual_height.setValue(round(height))
            self.auto_paused = True
        self.manual_point(x, y)

    def alt_point(self, x, y):
        if self.curve_preview is not None or self.camera_anchor is not None:
            return
        if self.alt_state is None:
            self.alt_state = dict(new=self.buffer is None, running=self.running,
                manual=self.manual_active, guided=self.guided_keyboard, steps=len(self.buffer.undo_steps) if self.buffer else 0,
                engine=copy.deepcopy(self.engine), overwrite=self.overwrite_run)
        self.alt_release_pending = False
        self.quick_correct(x, y)
        if self.buffer is None:
            self.alt_state = None

    def end_alt(self, cancel=False, resume=True):
        state = self.alt_state
        if state is None:
            return
        if self.busy and not cancel:
            # Let Auto next show the requested frame before resuming or committing.
            self.alt_release_pending = True
            if not resume:state['running'] = False
            return
        self.alt_state = None
        self.alt_release_pending = False
        if self.buffer is None:
            return
        if cancel:
            self.pause()
            if state['new']:
                self.cancel()
                return
            while len(self.buffer.undo_steps) > state['steps']:
                self.buffer.undo()
            self.engine = state['engine']
            self.template_box = dict(self.engine.box) if self.engine else None
            self.manual_active = state['manual']
            self.window.schedule_tracking_overlay_refresh()
            self.status(tr('Temporary corrections canceled; earlier pending points retained.'))
        elif state['new']:
            self.manual_active = True
            self.status(tr('Manual marking active; Finish commits the pending session.'))
        else:
            self.manual_active = state['manual'] or state['running']
            self.overwrite_run = state['overwrite']
            if resume and state['running'] and self.failure is None:
                self.start_auto(from_keyboard=state.get('guided', False))
            else:
                self.manual_active = True
                self.status(tr('Manual takeover ended; pending points retained.'))

    def undo_point(self, redo=False):
        if self.buffer is None:
            return False
        if self.curve_preview is not None:
            self.window._trajectory_smooth_timer.stop()
            self.curve_worker.cancel()
            self.curve_busy = False
            self.curve_preview.end_edit()
            changed = self.curve_preview.undo(redo=redo)
            self.window.canvas.update()
            self.status((((tr("Preview redo.") if redo else tr("Preview undo.")) if changed else tr("No more preview steps."))))
            return True
        if getattr(self, 'curve_applied', False) and not self.buffer.undo_steps and not self.buffer.redo_steps:
            return False
        self.pause()
        frame = self.buffer.undo(redo=redo)
        if frame is not None:
            if self.points.active:
                self.points.engines.clear()
                if self.points.drawer.isVisible():
                    self.points.refresh_table()
            self.refresh_camera_preview()
            row = self.buffer.merged_rows().get(frame)
            if row and self.engine:
                self.engine.correct_position(row["x"], row["y"], frame)
                self.template_box = dict(self.engine.box)
                self.reset_fixed_search_center()
            self.window.schedule_recovery_snapshot("tracking-local-undo")
            buffer = self.buffer
            QTimer.singleShot(0, lambda: self.window.seek_frame(frame, browse=False) if self.buffer is buffer else None)
            self.window.schedule_tracking_overlay_refresh()
        self.status(((tr("Local redo.") if redo else (tr("Local undo.") if frame is not None else tr("No more pending steps to undo.")))))
        return True

    def delete_point(self):
        if self.buffer is None:
            return False
        if self.curve_preview is not None:
            self.status(tr("Apply or discard the curve preview before deleting a point."))
            return True
        self.pause()
        if self.points.active and self.points.key:
            if self.points.current().get('nodes',{}).get(self.points.key,{}).get('state')=='visible':
                self.points.mark(state='missing',drag=True)
            return True
        self.buffer.delete(self.window.current_frame)
        self.refresh_camera_preview()
        self.window.schedule_recovery_snapshot("tracking-local-delete")
        self.window.schedule_tracking_overlay_refresh()
        self.status(tr("Deleted this frame's point. Undo restores it."))
        return True

    def delete_ranges(self,ranges):
        if self.curve_preview is not None or (self.buffer is None and not self.begin('Delete')):
            return False
        self.pause()
        count=self.buffer.delete_ranges(ranges)
        self.refresh_camera_preview()
        self.window.schedule_recovery_snapshot('tracking-delete-range')
        self.window.schedule_tracking_overlay_refresh()
        self.status(tr('Deleted {v0} pending/existing positions. Ctrl+Z restores this range; Finish commits.', v0=(count)))
        return True

    def offset_changed(self):
        offset = (self.panel.offset_x.value(), self.panel.offset_y.value())
        self.pause()
        if self.engine:
            self.engine.templates[self.engine.active_template]["offset"] = offset
            if self.engine.predictor.frame == self.window.current_frame:
                self.buffer.put(self.window.current_frame, self.marked_box(), "manual_box")
                self.refresh_camera_preview()
                self.window.schedule_recovery_snapshot("tracking-offset")
        self.window.update_tracking_controls()
        self.window.canvas.update()

    def set_mark_offset(self, x, y):
        if not self.engine:
            return
        if self.engine.predictor.frame != self.window.current_frame:
            self.status(tr("Set a template on this frame before marking its target offset."))
            return
        self.pause()
        dx, dy = x-self.engine.box["x"], y-self.engine.box["y"]
        angle = math.radians(self.engine.last_rotation)
        scale = max(.01, self.engine.last_scale)
        ox, oy = (math.cos(angle)*dx-math.sin(angle)*dy)/scale, (math.sin(angle)*dx+math.cos(angle)*dy)/scale
        for edit, value in ((self.panel.offset_x, ox), (self.panel.offset_y, oy)):
            edit.blockSignals(True)
            edit.setValue(value)
            edit.blockSignals(False)
        self.engine.templates[self.engine.active_template]["offset"] = (ox, oy)
        self.panel.mark_offset.setChecked(False)
        if self.engine.predictor.frame == self.window.current_frame:
            self.buffer.put(self.window.current_frame, self.marked_box(), "manual_box")
            self.refresh_camera_preview()
            self.window.schedule_recovery_snapshot("tracking-offset")
        self.status(tr("Target offset updated for this template."))
        self.window.canvas.update()

    def marked_box(self):
        box=self.engine.marked_box(self.session.width,self.session.height)
        if self.camera_anchor is not None:
            dx,dy=self.engine.offset_vector()
            box.update(x=min(max(0.,self.engine.box['x']+dx),self.session.width-1),
                y=min(max(0.,self.engine.box['y']+dy),self.session.height-1))
        return box

    def start_camera(self, slot):
        if not self.finish():
            return False
        if not self.window.session.video_path:
            self.status(tr("Open a video first."))
            return False
        self.camera_anchor = int(slot)
        self.camera_snapshot = self.window.camera_state_snapshot(include_session_df=False)
        self.object_controls = (self.panel.track_id.text(), self.panel.class_name.currentText(), self.panel.assist.currentText())
        if not self.begin("Camera anchor"):
            self.camera_anchor = None
            return False
        self.panel.track_id.setText(self.window.camera_anchor_name(slot))
        self.panel.class_name.setCurrentText("camera anchor")
        self.panel.assist.setCurrentText("None")
        self.window.command_mode_tabs.setCurrentWidget(self.panel)
        self.panel.subtabs.setCurrentIndex(0)
        self.arm_keyframe()
        self.status(tr('Camera Anchor {v0}: select its background template. Finish applies Camera changes.', v0=self.window.camera_anchor_name(slot)))
        return True

    def correct_camera(self):
        if self.camera_anchor is None:
            return
        self.pause()
        self.window.reset_tracking_canvas_tools()
        self.armed = False
        self.manual_active = True
        self.status(tr('Click to correct Camera Anchor {v0}; Resume continues.', v0=self.window.camera_anchor_name(self.camera_anchor)))

    def refresh_camera_preview(self, frame=None):
        if self.camera_anchor is None or self.buffer is None:
            return
        keyframes = self.window.camera_motion_keyframes
        if frame is None:
            updated = self.buffer.merge(self.camera_snapshot["camera_motion_keyframes"])
            if updated == keyframes:
                return
            self.window.camera_motion_keyframes = updated
        elif not self.buffer.merge_frame(keyframes, frame):
            return
        self.window.invalidate_camera_motion_interpolator(invalidate_canvas=False)

    def finish_camera(self, commit):
        window, buffer, snapshot = self.window, self.buffer, self.camera_snapshot
        self.pause()
        keyframes = buffer.merge(snapshot["camera_motion_keyframes"], compact=True)
        changed = keyframes != snapshot["camera_motion_keyframes"]
        window.restore_camera_state(snapshot)
        if commit and changed:
            window.camera_undo_stack.append(snapshot)
            window.camera_redo_stack.clear()
            window.camera_motion_keyframes = keyframes
            window.add_history_event("camera_track", f"Track {window.camera_anchor_name(self.camera_anchor)}",
                ids=window.camera_anchor_name(self.camera_anchor), frames=", ".join(map(str,sorted(buffer.rows.keys() | buffer.deleted))), kind="camera")
            window.recompute_camera_motion_from_keyframes(refresh=False)
            window.mark_camera_motion_modified("Camera anchor tracking")
        self.camera_anchor = None
        track_id, class_name, assist = self.object_controls
        self.clear()
        self.panel.track_id.setText(track_id)
        self.panel.class_name.setCurrentText(class_name)
        self.panel.assist.setCurrentText(assist)
        window.selected_track_ids, window.active_track_id = self.previous_selection
        window.refresh_display()
        self.status(((tr("Camera tracking applied as one Undo.") if commit and changed else (tr("Camera preview discarded.") if not commit else tr("Camera positions unchanged.")))))
        return True

    def start_curve(self):
        from tracking.trajectory_edit import CurvePreview
        panel = self.window.trajectory_panel
        if self.camera_anchor is not None:
            self.status(tr("Finish or cancel Camera tracking before editing an object trajectory."))
            return
        ranges = self.window.trajectory_common_ranges()
        bounds = (ranges[0][0], ranges[-1][1]) if ranges else self.window.trajectory_range()
        if bounds is None:
            self.status(tr("Set a Range, set A and B, or enable the frame window / All frames before Preview."))
            return
        own_buffer = self.buffer is None
        if own_buffer and not self.begin("Curve"):
            return
        self.pause()
        self.window.reset_tracking_canvas_tools()
        self.manual_active = False
        try:
            start,end = bounds
            rows=self.buffer.merged_rows()
            fill=panel.fill_gaps.isChecked() and panel.tool.currentText()=="Edit"
            whole = panel.whole_curve.isChecked()
            if whole and rows:
                start,end=min(rows),max(rows)
            options = getattr(self.window,'pose_panel',None)
            reference = getattr(options,'reference',None)
            scope = getattr(options,'curve_scope','whole')
            poses = any(r.get('pose_json') for r in rows.values() if isinstance(r.get('pose_json'),str))
            if poses:
                if any(start<=f<=end and len(group)>1 for f,group in self.buffer.original.items()):
                    raise ValueError('Resolve duplicate IDs before editing the trajectory.')
                from core.pose_edit import curve_inputs
                rows,originals,added = curve_inputs(rows,start,end,reference,scope,fill,ranges or [bounds])
            self.curve_preview=CurvePreview(rows,start,end,mode=panel.curve_mode.currentText(),
                mapping=panel.mapping.currentText(),fill=fill and not poses,scope=bounds if whole else None,
                ranges=ranges or None,camera_motion=self.window.trail_camera_motion())
            if poses:
                self.curve_preview.source_rows = originals
                self.curve_preview.reference = reference
                self.curve_preview.pose_scope = scope
                self.curve_preview.added.update(added)
        except ValueError as exc:
            if own_buffer:
                self.clear()
            self.status(str(exc))
            return
        self.status(tr("Preview preserves the original path. Drag a point or segment; Apply writes one Undo."))
        self.window.canvas.update()

    def curve_anchor(self, remove=False):
        if self.curve_preview is None:
            return
        self.window._trajectory_smooth_timer.stop()
        self.curve_worker.cancel()
        self.curve_busy=False
        try:
            if remove:
                self.curve_preview.remove_anchor(self.curve_preview.selected)
            else:
                self.curve_preview.add_anchor(self.window.current_frame)
        except ValueError as exc:
            self.status(str(exc))
            return
        self.window.update_tracking_controls()
        self.window.canvas.update()

    def smooth_curve(self):
        import numpy as np
        from core.camera_geometry import inverse_camera_matrices
        if self.curve_preview is None:
            self.start_curve()
        preview = self.curve_preview
        if preview is None:
            return
        panel=self.window.trajectory_panel
        if getattr(self,'curve_fit_revision',None)!=(id(preview),preview.revision):
            self.curve_fit_source=preview.edit_positions()
        if len(preview.edit_frames)<2:
            self.status(tr("The current window needs at least two trajectory positions."))
            return
        xy=self.curve_fit_source.copy()
        matrices=None
        motion = preview.camera_motion
        if panel.stabilized.isChecked():
            if not self.window.camera_motion_enable_check.isChecked():
                self.status(tr("Enable Camera compensation before smoothing in stabilized coordinates."))
                return
            if motion is None and (live_motion := self.window.trail_camera_motion()) is not None:
                matrices = live_motion.matrices(preview.edit_frames)
                xy = live_motion.to_reference(preview.edit_frames, xy)
        elif motion is not None:
            matrices = inverse_camera_matrices(motion.matrices(preview.edit_frames))
            xy = motion.from_reference(preview.edit_frames, xy)
        if not np.isfinite(xy).all():
            self.status(tr("Camera transform cannot map this trajectory."))
            return
        settings=dict(frames=preview.edit_frames,xy=xy,method=panel.algorithm.currentText(),
            window=panel.smooth_window.value(),order=panel.smooth_order.value(),
            strength=panel.strength.value(),tolerance=panel.tolerance.value(),
            max_deviation=panel.max_deviation.value(),preserve_corners=panel.corners.isChecked(),
            locked=[i for i,f in enumerate(preview.edit_frames) if f in preview.anchors and preview.anchors[f]['locked']])
        self.curve_worker.submit(dict(preview_id=id(preview),revision=preview.revision,settings=settings,matrices=matrices))
        self.curve_busy=True
        self.status(tr("Computing trajectory preview in the background..."))

    def transform_curve(self):
        import numpy as np
        if self.curve_preview is None:self.start_curve()
        preview=self.curve_preview
        if preview is None:return
        if len(preview.edit_frames)<2:
            self.status(tr("The current window needs at least two trajectory positions."))
            return
        panel=self.window.trajectory_panel
        if getattr(self,'transform_revision',None)!=(id(preview),preview.revision):
            self.transform_source=preview.edit_positions()
        if not getattr(panel,'center_ready',False):
            center=(self.transform_source.min(axis=0)+self.transform_source.max(axis=0))/2
            for field,value in ((panel.center_x,center[0]),(panel.center_y,center[1])):
                field.blockSignals(True);field.setValue(value);field.blockSignals(False)
            panel.center_ready=True
        settings=dict(xy=self.transform_source.copy(),offset=(panel.translate_x.value(),panel.translate_y.value()),
            center=(panel.center_x.value(),panel.center_y.value()),scale=panel.transform_scale.value()/100,
            rotation=panel.transform_rotation.value())
        self.curve_worker.submit(dict(kind='transform',preview_id=id(preview),revision=preview.revision,settings=settings,matrices=None))
        self.curve_busy=True
        self.status(tr('Computing transform preview; source centers only, box sizes retained.'))

    def accept_curve(self,result):
        import numpy as np
        preview=self.curve_preview
        if self.closed:return
        if result.get('fit_serial',self.curve_worker.serial)!=self.curve_worker.serial:
            return
        self.curve_busy=False
        self.window.set_background_progress('tracking-curve')
        if preview is None or id(preview)!=result["preview_id"] or preview.revision!=result["revision"]:
            self.window.update_tracking_controls();return
        if "error" in result:
            self.status(result["error"])
            return
        xy=result["xy"]
        if result["matrices"] is not None:
            hom=np.einsum('nij,nj->ni',result["matrices"],np.column_stack((xy,np.ones(len(xy)))))
            if np.any(np.abs(hom[:,2])<1e-9):
                self.status(tr("Camera inverse mapping failed; preview unchanged."))
                return
            xy=hom[:,:2]/hom[:,2,None]
        if not np.isfinite(xy).all():
            self.status(tr("Fit produced invalid coordinates; preview unchanged."))
            return
        original = preview.original[preview.edit_indices]
        source = xy
        if preview.camera_motion is not None:
            original = preview.camera_motion.from_reference(preview.edit_frames, original)
            source = preview.camera_motion.from_reference(preview.edit_frames, xy)
            if not np.isfinite(source).all():
                self.status(tr("Camera inverse mapping failed; preview unchanged."))
                return
        preview.set_positions(xy,result.get("control_tolerance",result["settings"].get("tolerance",1.)))
        if result.get('kind')=='transform':self.transform_revision=(id(preview),preview.revision)
        elif result.get('kind')=='redistribute':self.redistribute_revision=(id(preview),preview.revision)
        else:self.curve_fit_revision=(id(preview),preview.revision)
        delta=np.linalg.norm(source-original,axis=1)
        self.status(tr('Preview: {v0} frames, {v1} controls; max {v2:.2f} px, RMS {v3:.2f} px. Apply to commit.', v0=(len(preview.frames)), v1=(len(preview.anchors)), v2=(delta.max()), v3=(np.sqrt(np.mean(delta**2)))))
        self.window.canvas.update()

    def redistribute_curve(self):
        import numpy as np
        if self.curve_preview is None:
            self.start_curve()
        preview = self.curve_preview
        if preview is None:
            return
        panel = self.window.trajectory_panel
        if getattr(self, 'redistribute_revision', None) != (id(preview), preview.revision):
            self.redistribute_source = preview.edit_positions()
        if len(preview.edit_frames)<2:
            self.status(tr("The current window needs at least two trajectory positions."))
            return
        settings = dict(frames=preview.edit_frames, xy=self.redistribute_source.copy(),
            preset=panel.redistribute_preset.currentText(), influence=panel.influence.value()/100,
            acceleration=panel.acceleration.value()/100, turns=panel.turns.value()/100,
            transition=panel.transition.value()/100, endpoints=panel.endpoints.currentText(),
            locked=[i for i,f in enumerate(preview.edit_frames) if f in preview.anchors and preview.anchors[f]['locked']])
        self.curve_worker.submit(dict(kind='redistribute', preview_id=id(preview), revision=preview.revision,
            settings=settings, matrices=None))
        self.curve_busy = True
        self.status(tr('Redistributing picture positions along the current path...'))

    def draw_curve(self, stroke):
        import numpy as np
        preview = self.curve_preview
        if preview is None or len(stroke) < 2 or len(preview.edit_frames)<2:
            return
        panel = self.window.trajectory_panel
        settings = dict(frames=preview.edit_frames, xy=preview.edit_positions(),
            stroke=np.asarray(stroke),
            lock_endpoints=panel.draw_endpoints.isChecked(),
            locked=[i for i,f in enumerate(preview.edit_frames) if f in preview.anchors and preview.anchors[f]['locked']])
        self.curve_worker.submit(dict(kind='draw', preview_id=id(preview), revision=preview.revision,
            settings=settings, matrices=None, control_tolerance=panel.draw_tolerance.value()))
        self.curve_busy = True
        self.status(tr('Fitting the drawn path; mouse speed does not change frame timing.'))

    def discard_curve(self):
        self.window._trajectory_smooth_timer.stop()
        self.curve_worker.cancel()
        self.curve_busy=False
        self.window.set_background_progress('tracking-curve')
        self.curve_preview=None
        self.window.tracking_input.set_preview_hover(None)
        if self.buffer is not None and self.buffer.mode == 'Curve' and not self.buffer.rows and not self.buffer.deleted:
            self.clear()
        self.status(tr("Curve preview discarded; positions unchanged."))
        self.window.canvas.update()

    def apply_curve(self):
        window = self.window
        if self.curve_committing or window.annotation_commit_busy():
            return False
        if getattr(window, 'filter_edit_rows', None) is not None and window.filter_edit_guard():
            return False
        preview, buffer = self.curve_preview, self.buffer
        if preview is None or buffer is None:
            return
        if self.curve_busy:
            self.status(tr("Wait for the preview, or Discard it."))
            return
        window._trajectory_smooth_timer.stop()
        self.curve_committing = True
        try:
            window.begin_processing(tr('Applying trajectory...'))
            if preview is not self.curve_preview or buffer is not self.buffer:
                return
            positions = preview.changed_positions()
            if not positions:
                self.discard_curve()
                return
            if preview.camera_motion is not None:
                import numpy as np
                source = preview.camera_motion.from_reference(list(positions), list(positions.values()))
                if not np.isfinite(source).all():
                    self.status(tr("Camera inverse mapping failed; preview unchanged."))
                    return False
                positions = dict(zip(positions, source))
            adjusted = {}
            if hasattr(preview,'source_rows'):
                from core.pose_edit import curve_result
                try:
                    for f,xy in positions.items():
                        result = curve_result(preview.source_rows[f],xy,preview.reference,preview.pose_scope,
                                              window.session.width,window.session.height)
                        if result is not None:
                            adjusted[f] = result
                except ValueError as exc:
                    self.status(tr(str(exc)))
                    return False
                positions = {f:positions[f] for f in adjusted}
                if not positions:
                    self.status(tr("No unlocked keypoints to move."))
                    return False
            track_id, class_name, mode = buffer.track_id, buffer.class_name, buffer.mode
            engine, template_box, template_size = self.engine, self.template_box, self.template_size
            search_offset, fixed_center = self.search_offset, self.fixed_search_center
            reuse = mode == 'Curve' and not buffer.rows and not buffer.deleted
            if reuse:
                edit = buffer
            else:
                self.curve_preview = None
                if not self._finish_pending():
                    self.curve_preview = preview
                    window.update_trajectory_controls()
                    return
                edit = TrackingBuffer(window.session, track_id, class_name, 'Curve')
            pending = {}
            for n, (frame, (x, y)) in enumerate(positions.items()):
                if n % 128 == 0:
                    window.processing_checkpoint()
                row = preview.rows[frame]
                box = dict(x=float(x), y=float(y), w=float(row['w']), h=float(row['h']))
                if frame in adjusted:
                    box = adjusted[frame]
                if getattr(preview,'pose_scope',None)=='point':
                    pending[frame] = dict(preview.source_rows[frame],**box)
                    continue
                pending[frame] = edit.position_row(frame, box, 'curve_fill' if frame in preview.added else 'curve_edit')
                if frame in adjusted:
                    if frame in preview.added:
                        pending[frame].update(pose_json=row.get('pose_json',''),pose_review='interpolated')
                    pending[frame].update(box)
                pending[frame]['class'] = row['class']
            command = edit.command(pending)
            if getattr(preview,'pose_scope',None)=='point':
                command.params['points_only']=True
            if getattr(preview, 'ranges', None):
                command.params['curve_ranges'] = preview.ranges
            try:
                window.session.add_command(command)
            except Exception as exc:
                self.buffer = edit
                edit.mode = mode
                self.curve_preview = preview
                self.engine, self.template_box, self.template_size = engine, template_box, template_size
                self.search_offset, self.fixed_search_center = search_offset, fixed_center
                self.template_ready = engine is not None
                for widget in self.panel.identity:
                    widget.setEnabled(False)
                if isinstance(exc, EditCancelled):
                    window.handle_edit_cancelled()
                else:
                    self.status(tr('Commit failed; pending data retained: {v0}', v0=exc))
                return False
            self.curve_preview = None
            if reuse:
                self.clear()
            window.after_model_changed(command.describe(), command=command)
            self.curve_applied = True
            if mode != 'Curve':
                self.buffer = TrackingBuffer(window.session, track_id, class_name, mode)
                self.session = window.session
                self.engine, self.template_box, self.template_size = engine, template_box, template_size
                self.search_offset, self.fixed_search_center = search_offset, fixed_center
                self.template_ready = engine is not None
                for widget in self.panel.identity:
                    widget.setEnabled(False)
            window.tracking_input.set_preview_hover(None)
            self.status(tr('Applied {v0} curve positions. One Undo restores the segment.', v0=len(positions)))
            window.canvas.update()
        except EditCancelled:
            window.handle_edit_cancelled()
            return False
        finally:
            self.curve_committing = False
            window.end_processing()


    def navigation(self):
        if self.buffer and not self.internal_display:
            if self.alt_state is not None:
                self.alt_state['running'] = False
            self.window.tracking_input.set_hover(None)
            self.pause(flush_preview=False)
            self.armed = False
            self.window.tracking_input.cancel_drag()
            self._search_placement = None
            self._seed_preview_frame = None
            self.status(tr("Navigation paused tracking; pending rows retained."))

    def finish(self):
        if self.buffer is not None and self.window.annotation_commit_busy():
            return False
        return self._finish_pending()

    def _finish_pending(self):
        # Applying a curve already owns the processing guard.
        if self.curve_preview is not None:
            self.status(tr("Apply or discard the curve preview before finishing/saving."))
            return False
        if self.buffer is None:
            return True
        if self.camera_anchor is not None:
            return self.finish_camera(True)
        self.pause()
        command = self.buffer.command()
        if command is not None:
            self.window.begin_processing()
            try:
                self.session.add_command(command)
            except EditCancelled:
                self.window.handle_edit_cancelled()
                return False
            except Exception as exc:
                self.status(tr('Commit failed; pending data retained: {v0}', v0=(exc)))
                return False
            finally:
                self.window.end_processing()
            if self.buffer.mode in ('Manual', 'Auto'):
                self.completed_track_id = self.buffer.track_id
        self.clear()
        if command is not None:
            self.window.after_model_changed(command.describe(), command=command)
        else:
            self.window.invalidate_manual_overlay_caches()
            self.window.refresh_display()
        return True

    def clear(self):
        self.points.engines.clear()
        self.points.drag = None
        self.points.pending.clear()
        self.panel.point_set.setChecked(False)
        self.retain_templates()
        self.window.tracking_input.set_preview_hover(None)
        self.alt_state = None
        self.alt_release_pending = False
        self.window._trajectory_smooth_timer.stop()
        self.curve_worker.cancel()
        self.curve_busy = False
        self.window.set_background_progress('tracking-curve')
        self.window.tracking_input.cancel_drag()
        self.window.reset_tracking_canvas_tools()
        self.buffer = None
        self._run_frame = self._preview_pending = self._preview_pose = None
        self._preview_count = 0
        self.curve_applied = False
        self.curve_preview = None
        self.blocked_frame = None
        self.failure = None
        self.manual_recovery_frame = None
        self.armed = self.template_ready = self.manual_active = False
        self.template_box = None
        self.fixed_search_center = None
        self._search_placement = None
        self._seed_preview_frame = None
        self.search_offset = (0., 0.)
        self.engine_token = ""
        self.engine = None
        self.template_identity = None
        self.auto_paused = False
        self.background_box = None
        for widget in self.panel.identity:
            widget.setEnabled(True)
        self.sync_idle_templates()
        self.window.schedule_tracking_overlay_refresh()
        self.status(tr("Session finished."))

    def cancel(self):
        if self.camera_anchor is not None and self.buffer is not None:
            return self.finish_camera(False)
        had_session = self.buffer is not None
        self.pause()
        self.clear()
        if had_session:
            self.window.selected_track_ids, self.window.active_track_id = self.previous_selection
            self.window.invalidate_manual_overlay_caches()
            self.window.refresh_display()
        self.status(tr("Pending session discarded."))

    def shutdown(self):
        self.curve_worker.close()
        self.closed = True
        self.pause(flush_preview=False)
        self.worker.close()
        self.refiner.close()
        self.yolo.stop_then()
