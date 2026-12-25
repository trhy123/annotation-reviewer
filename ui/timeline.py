from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QEvent
from PySide6.QtCore import QPointF
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtGui import QPainter
from PySide6.QtGui import QPen
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QWidget
from collections import Counter, OrderedDict
from matching.manual_track_matching import manual_points_by_frame
from pathlib import Path
from core.reviewer_core import contiguous_ranges, display_track_id
from core.reviewer_core import bool_keep_mask
from core.reviewer_core import normalize_frame_ranges
from core.reviewer_core import safe_int
from media.video_timeline import UnresolvedPicture
from media.video_timeline import capture_picture_refs
from media.video_timeline import get_video_timeline
from media.video_timeline import reconcile_session
from media.video_timeline import reconcile_staged_steps
from media.video_timeline import remap_camera_keyframes
from media.video_timeline import remap_manual_bundle
from media.video_timeline import resolve_picture_refs
from media.video_timeline import session_has_picture_refs
import copy
import pandas as pd
from media.mpv import PlaybackState
from ui.help_text import help_message, set_help


class TrajectoryTimelineMarker(QWidget):
    def __init__(self, slider):
        super().__init__(slider)
        self.frame = None
        self.color = QColor()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        slider.installEventFilter(self)
        self.setGeometry(slider.rect())
        self.show()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(obj.rect())
        return False

    def paintEvent(self, event):
        slider=self.parentWidget()
        painter=QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.frame is None:
            return
        x=slider.x_for_frame(self.frame)
        painter.setPen(QPen(self.color,2))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(x,slider.height()/2),5,5)
        painter.drawLine(QPointF(x,slider.height()/2+6),QPointF(x,slider.height()-1))


class TimelineMixin:
    def video_index_pending(self):
        book = get_video_timeline(self.session.video_path)
        return book is not None and not book.active

    def preview_frame_editable(self, book):
        if book is None or book.active or book.preview_picture_known(self.current_frame):
            return True
        return not getattr(self, '_timeline_index_error', '') and book.can_edit(self.current_frame)

    def require_video_index(self):
        book = get_video_timeline(self.session.video_path)
        if self.preview_frame_editable(book):
            return True
        self.statusBar().showMessage(tr("No picture timestamp yet. Wait for indexing or seek again."), 4000)
        return False

    def picture_save_choice(self):
        from ui.widgets import QMessageBox
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr("Frame mapping pending"))
        dialog.setText(tr("Indexing is in progress. Wait to save with exact frame numbers, or save a separate SQLite copy using the current estimates. The copy will not be corrected automatically."))
        wait = dialog.addButton(tr("Wait and save"), QMessageBox.ButtonRole.AcceptRole)
        snapshot = dialog.addButton(tr("Save estimated copy"), QMessageBox.ButtonRole.ActionRole)
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(wait)
        dialog.exec()
        return 'wait' if dialog.clickedButton() is wait else 'copy' if dialog.clickedButton() is snapshot else 'cancel'

    def stop_video_index(self):
        from media.video_pts_index import cancel_video_pts_index
        cancel_video_pts_index(getattr(self, "video_pts_future", None))
        self.video_pts_future = None
        self.video_pts_poll_timer.stop()
        self.set_background_progress("video-index")
        if hasattr(self, "index_retry_btn"):
            self.index_retry_btn.hide()

    def update_index_interface(self, *, force=False):
        pending = self.video_index_pending()
        book = get_video_timeline(self.session.video_path) if pending else None
        editable = self.preview_frame_editable(book)
        state = (pending, editable)
        if force or state != getattr(self, "_index_ui_pending", None):
            self._index_ui_pending = state
            for name in ("edit_tab_widget", "filter_tab_widget", "match_tab_widget", "calibrate_tab_widget"):
                widget = getattr(self, name, None)
                if widget is not None:
                    widget.setEnabled(editable)
            self.tracking_controller.panel.setEnabled(editable)
            saving = getattr(self, "annotation_save_thread", None) is not None
            for name in ("save_btn", "save_current_btn", "export_btn"):
                widget = getattr(self, name, None)
                if widget is not None:
                    widget.setEnabled(not saving and (name != 'export_btn' or not pending))
        future = self.video_pts_future
        error = getattr(self, "_timeline_index_error", "")
        if hasattr(self, "index_retry_btn"):
            self.index_retry_btn.setVisible(bool(pending and error))
        if not pending:
            self.set_background_progress("video-index")
            return
        info = getattr(future, "progress", {}) or {}
        frames = int(info.get("frames", 0))
        if error:
            text = tr("Video indexing failed. Retry to enable annotation editing.")
            value = None
        elif info.get("stage") in ("finalizing", "ready"):
            text = tr("Finalizing video index...")
            value = None
        else:
            value = min(99., frames * 100. / max(1, self.session.max_frame))
            text = tr("Indexing video: {v0:.1f}% ({v1:,} frames)", v0=value, v1=frames)
        if book is not None and not book.preview_picture_known(self.current_frame):
            text += ' · ' + tr("Estimated frames")
        self.set_background_progress("video-index", text, value=value)
        self.processing_label.setToolTip(error or (tr(
            "Frame numbers may be estimates. Edits follow the picture when indexing finishes. Exact export waits for indexing.")
            + "\n" + tr("Index workers: {v0}", v0=getattr(future, "index_workers", 1))))

    def reconcile_picture_timeline(self, book, index):
        mapper = book.mapper(index)
        frame = mapper(book.reference(self.current_frame))
        controller = self.tracking_controller
        buffer = controller.buffer.remapped(book, mapper) if controller.buffer is not None else None
        curve = controller.curve_preview.remapped(mapper) if controller.curve_preview is not None else None
        engines = {}

        def remap_engine(original):
            if original is None:
                return None
            if id(original) not in engines:
                mapped = copy.deepcopy(original)
                reference = mapped.__dict__.pop('_predictor_picture_ref', None)
                if reference is not None and reference[0] == mapped.predictor.frame:
                    predictor_ref = reference[1]
                else:
                    predictor_ref = next((sample['_picture_ref'] for sample in mapped.templates
                        if sample['frame'] == mapped.predictor.frame and '_picture_ref' in sample), book.reference(mapped.predictor.frame))
                mapped.predictor.frame = mapper(predictor_ref)
                for sample in mapped.templates:
                    sample['frame'] = mapper(sample.pop('_picture_ref', book.reference(sample['frame'])))
                engines[id(original)] = mapped
            return engines[id(original)]

        if buffer is not None:
            engine = remap_engine(controller.engine)
        else:
            try:
                engine = remap_engine(controller.engine)
            except UnresolvedPicture:
                engine = None  # An idle template cache must not block annotation output.
        template_bank = {}
        for key, saved in controller.template_bank.items():
            try:
                template_bank[key] = (remap_engine(saved[0]), *saved[1:])
            except UnresolvedPicture:
                pass
        cached = OrderedDict()
        for old, image in self.frame_cache.items():
            try:
                cached[mapper(book.reference(old))] = image
            except UnresolvedPicture:
                pass  # An unused preview is not an annotation transaction.
        # Check all staged commands before modifying committed History.
        staged = []
        for command in self._continuous_change_commands:
            params = copy.deepcopy(command.params)
            capture_picture_refs(params, book)
            staged.append((command, resolve_picture_refs(params, mapper)))
        manual_bundle = remap_manual_bundle(self.manual_bundle, mapper)
        def remap_snapshot(snapshot):
            result = dict(snapshot)
            if snapshot.get('manual_bundle') is not None:
                bundle = remap_manual_bundle(snapshot['manual_bundle'], mapper)
                result['manual_bundle'] = bundle
                if bundle is not snapshot['manual_bundle']:
                    alignment = copy.copy(self.current_manual_alignment())
                    alignment.frame_shift = int(snapshot.get('match_controls', {}).get('shift', alignment.frame_shift))
                    result['manual_points_by_frame'] = manual_points_by_frame(bundle.tracks, alignment)
                    result['_manual_rows_cache_key'] = None
            refs = snapshot.get('camera_picture_refs', {})
            if refs:
                result['camera_motion_keyframes'] = remap_camera_keyframes(
                    snapshot.get('camera_motion_keyframes', {}), snapshot.get('camera_timeline_base', {}), refs, mapper)
                result['camera_motion_by_frame'] = {}
                result['camera_picture_refs'] = {}
                result['camera_timeline_base'] = {}
            if '_picture_session_commands' in snapshot:
                if 'session_working_df' in snapshot:
                    shadow = copy.copy(self.session)
                    shadow.base_df = snapshot.get('session_base_df', self.session.base_df)
                    shadow.working_df = snapshot['session_working_df']
                    shadow.commands = copy.deepcopy(snapshot['_picture_session_commands'])
                    shadow.redo_commands = copy.deepcopy(snapshot.get('session_redo_commands', []))
                    reconcile_session(shadow, book, index)
                    result['session_working_df'] = shadow.working_df
                    if 'session_commands' in snapshot:
                        result['session_commands'] = shadow.commands
                        result['session_redo_commands'] = shadow.redo_commands
                result.pop('_picture_session_commands', None)
            return result
        history = {name: [remap_snapshot(item) for item in getattr(self, name)]
                   for name in ('manual_undo_stack', 'manual_redo_stack', 'camera_undo_stack', 'camera_redo_stack')}
        camera = remap_camera_keyframes(self.camera_motion_keyframes,
            getattr(self, '_camera_timeline_base', {}), getattr(self, '_camera_picture_refs', {}), mapper)
        camera_snapshot = remap_snapshot(controller.camera_snapshot) if controller.camera_anchor is not None else None
        was_playing = self.playback_resume_intent()
        pending_frame = self.exact_paused_pending_frame
        if pending_frame is None:
            pending_frame = self.mpv_gl_pending_frame
        target = mapper(book.reference(pending_frame)) if pending_frame is not None else frame
        # Resolve/replay into a detached session before publishing any state.
        prepared = copy.copy(self.session)
        prepared.commands = copy.deepcopy(self.session.commands)
        prepared.redo_commands = copy.deepcopy(self.session.redo_commands)
        reconcile_session(prepared, book, index, replay=bool(self._continuous_steps))
        steps = reconcile_staged_steps(prepared, self._continuous_steps, book, mapper)
        redo = []
        if self._continuous_redo_steps:
            shadow = copy.copy(prepared)
            shadow.working_df = prepared.working_df.copy()
            shadow.rebuild_indexes()
            redo = reconcile_staged_steps(shadow, list(reversed(self._continuous_redo_steps)), book, mapper)
        continuous_frames = {mapper(book.reference(f)) for f in self._continuous_change_frames}
        continuous_preview = {mapper(book.reference(f)): box
            for f, box in self._continuous_draw_preview_by_frame.items()}
        blocked = mapper(book.reference(controller.blocked_frame)) if controller.blocked_frame is not None else None
        failure = copy.deepcopy(controller.failure)
        if failure is not None and 'frame' in failure:
            failure['frame'] = mapper(book.reference(failure['frame']))
        curve_bounds = [mapper(book.reference(field.value())) if field.text().strip() else None
            for field in (self.trajectory_panel.curve_start, self.trajectory_panel.curve_end)]
        endpoint_frames = []
        for fields in [*self.anchor_field_edits.values(), *self.swap_field_edits.values()]:
            field = fields['frame']
            value = safe_int(field.text(), None)
            if value is not None and 1 <= value <= self.session.max_frame:
                try:
                    value = mapper(book.reference(value))
                except UnresolvedPicture:
                    value = None
                endpoint_frames.append((field, value))
        interpolation_ranges = None
        if (scope := self.interpolation_range_draft()) is not None:
            try:
                interpolation_ranges = normalize_frame_ranges(
                    tuple(sorted((mapper(book.reference(a)), mapper(book.reference(b))))) for a, b in scope[1]
                )
            except UnresolvedPicture:
                interpolation_ranges = []
        self.session.__dict__.update(prepared.__dict__)
        self.manual_bundle = manual_bundle
        if manual_bundle is not None:
            self.manual_points_by_frame = manual_points_by_frame(manual_bundle.tracks, self.current_manual_alignment())
            self._manual_rows_cache_key = None
        self._continuous_steps = steps
        self._continuous_change_commands = [c for step in steps for c in step['commands']]
        self._continuous_redo_steps = list(reversed(redo))
        self._continuous_change_frames = continuous_frames
        self._continuous_draw_preview_by_frame = continuous_preview
        for name, values in history.items():
            setattr(self, name, values)
        self.camera_motion_keyframes = camera
        self._camera_picture_refs = {}
        self._camera_timeline_base = copy.deepcopy(camera)
        self._camera_timeline_last = copy.deepcopy(camera)
        self.invalidate_camera_motion_interpolator(invalidate_canvas=True)
        if camera_snapshot is not None:
            controller.camera_snapshot = camera_snapshot
        controller.generation += 1
        controller.worker.cancel_pending()
        controller.refiner.cancel_pending()
        controller.curve_worker.cancel()
        controller.busy = controller.curve_busy = False
        controller.pending_result = None
        controller.buffer, controller.engine, controller.curve_preview = buffer, engine, curve
        controller.template_bank = template_bank
        if engine is None:
            controller.template_ready = False
            controller.template_box = None
        if buffer is not None and controller.camera_anchor is None:
            buffer.original = {}
            for row in self.session.track_rows(buffer.track_id).to_dict('records'):
                buffer.original.setdefault(int(row['frame']), []).append(row)
            from tracking.tracking_models import FrameIntervals
            frames = (buffer.original.keys() | buffer.rows.keys()) - buffer.deleted
            buffer.visible_intervals = FrameIntervals(frames)
            buffer.first_frame = min(frames, default=None)
            buffer.last_frame = max(frames, default=None)
        controller.blocked_frame = blocked
        controller.failure = failure
        controller.manual_recovery_frame = None
        self.cancel_exact_paused_request(clear_visible=False)
        self.clear_mpv_gl_pending_seek()
        self.mpv_gl_resume_after_seek = False
        self.exact_paused_decoder.reset()
        self.stop_decode_worker()
        self.browse_history.reconcile(mapper)
        book.activate()
        self.video_pts_index = index
        self.session.total_frames = index.frame_count
        if hasattr(self,'filter_controller'):
            self.filter_controller.invalidate()
        if hasattr(self,'operation_stash'):
            self.operation_stash.reconcile(self.session.video_path,mapper,index.frame_count)
            dialog = getattr(self,'operation_stash_dialog',None)
            if dialog is not None:
                dialog.refresh()
        for field, value in endpoint_frames:
            field.blockSignals(True)
            field.setText(str(value)) if value is not None else field.clear()
            field.blockSignals(False)
        for which, attr in (('a', 'anchor_a'), ('b', 'anchor_b')):
            anchor = getattr(self, attr, None)
            if anchor is not None:
                anchor['frame'] = safe_int(self.anchor_field_edits[which]['frame'].text(), None)
        if interpolation_ranges:
            self.anchor_a['selection_ranges'] = interpolation_ranges
        elif interpolation_ranges is not None:
            self.clear_interpolation_fields()
        for which, attr in (('begin', 'swap_a'), ('end', 'swap_b')):
            anchor = getattr(self, attr, None)
            if anchor is not None:
                anchor['frame'] = safe_int(self.swap_field_edits[which]['frame'].text(), None)
        self.session.video_frame_count_verified = True
        self.session.video_duration_seconds = index.frame_to_pts(index.frame_count) + (1. / max(self.session.fps, 1.))
        self.frame_cache = cached
        self.last_cap_frame = -1
        self.current_frame = frame
        for field, value in zip((self.trajectory_panel.curve_start, self.trajectory_panel.curve_end), curve_bounds):
            field.blockSignals(True)
            field.setValue(value) if value is not None else field.clear()
            field.blockSignals(False)
        self.after_model_changed("Frame index ready; preview edits reconciled.", history_ops=set())
        self.set_navigation_widgets_to_frame(frame)
        self.set_playback_state(PlaybackState.PAUSED)
        if pending_frame is not None:
            self.mpv_gl_resume_after_seek = (
                was_playing and self.native_playback_enabled() and not self.playback_preserves_every_frame()
            )
            self.request_exact_paused_frame(target, update_panels=True, step_seek=False,
                source='index-ready', return_state=PlaybackState.PLAYING if was_playing else PlaybackState.PAUSED)
        elif was_playing:
            self.toggle_play()
        if controller.running:
            controller.timer.start()

    def poll_video_pts_index(self) -> None:
        self.update_index_interface()
        future = self.video_pts_future
        if future is None:
            self.video_pts_poll_timer.stop()
            return
        if not future.done():
            if (self.playback_state == PlaybackState.PAUSED and not self.canvas.overlay_display_enabled
                    and self.exact_paused_pending_frame is None and getattr(self, '_active_document_load', None) is None
                    and QApplication.mouseButtons() == Qt.MouseButton.NoButton):
                book = get_video_timeline(self.session.video_path)
                if book is not None and book.preview_picture_known(self.current_frame):
                    frame = self.frame_cache.get(self.current_frame)
                    if self.native_playback_enabled() and self.mpv_available:
                        frame = None
                    self.show_frame(self.current_frame, frame_override=frame)
            return
        if int(self.video_pts_future_generation) != int(self.video_pts_generation):
            self.video_pts_future = None
            self.video_pts_poll_timer.stop()
            return
        # Publish between gestures/results, never halfway through a mouse drag.
        if (QApplication.mouseButtons() != Qt.MouseButton.NoButton
                or getattr(self, 'annotation_save_snapshot_pending', False) or getattr(self, '_processing_depth', 0)
                or getattr(self, 'scale_edit_active', False) or getattr(self, 'picking_marker_key', None) or getattr(self, 'canvas_pick', None)):
            return
        controller = getattr(self, 'tracking_controller', None)
        if controller is not None and (controller.busy or controller.curve_busy):
            return
        try:
            index = future.result()
            path = self.session.video_path
            if path is None or Path(index.video_path).resolve() != Path(path).resolve():
                self.video_pts_future = None
                return
            book = get_video_timeline(path)
            pending_updates = getattr(self, '_pending_boutlist_updates', [])
            bout_session, bout_document = getattr(self, '_pending_boutlist_document', None) or (
                self.session, getattr(self.session, '_document_generation', 0))
            if bout_session is not self.session or bout_document != getattr(self.session, '_document_generation', 0):
                pending_updates = []
            updates = [(resolve_picture_refs(fields, book.mapper(index)), reason, notify, include)
                for fields, reason, notify, include in pending_updates]
            if book is not None and (not book.active or session_has_picture_refs(self.session)):
                self.reconcile_picture_timeline(book, index)
            else:
                self.video_pts_index = index
                self.session.total_frames = index.frame_count
                self.session.video_frame_count_verified = True
                self.session.video_duration_seconds = index.frame_to_pts(index.frame_count) + (1. / max(self.session.fps, 1.))
                self.refresh_bounds()
        except Exception as exc:
            self.video_pts_poll_timer.setInterval(2000)
            message = help_message('timeline.index_error', v0=exc)
            if message != getattr(self, '_timeline_index_error', ''):
                self._timeline_index_error = message
                self.statusBar().showMessage(tr(message), 10000)
            self.update_index_interface()
            return
        self.video_pts_future = None
        self.video_pts_poll_timer.stop()
        self._timeline_index_error = ''
        self.update_index_interface()
        if hasattr(self, 'file_video_info_label'):
            self.file_video_info_label.setText(self.file_video_info_text())
        if getattr(self, "_video_count_warning", ""):
            self.statusBar().showMessage(tr(self._video_count_warning), 12000)
        self._pending_boutlist_updates = []
        self._pending_boutlist_document = None
        generation = self.video_pts_generation
        for fields, reason, notify, include in updates:
            QTimer.singleShot(0, lambda fields=fields, reason=reason, notify=notify, include=include,
                token=generation, session=bout_session, revision=bout_document:
                self.prompt_update_boutlist_fields(fields, reason=reason, notify_no_changes=notify, include_empty=include)
                if token == self.video_pts_generation and self.session is session
                and getattr(session, '_document_generation', 0) == revision else None)
        pending, self._pending_index_outputs = getattr(self, '_pending_index_outputs', []), []
        origin, document = getattr(self, '_pending_index_output_document', None) or (
            self.session, getattr(self.session, '_document_generation', 0))
        self._pending_index_output_document = None
        generation = self.video_pts_generation
        for action in pending:
            QTimer.singleShot(0, lambda name=action, token=generation, session=origin, revision=document:
                getattr(self, name)() if token == self.video_pts_generation
                and self.session is session and getattr(session, '_document_generation', 0) == revision else None)

    def navigation_frame(self, frame):
        target = max(1, min(int(frame), self.session.max_frame))
        if target != int(frame):
            self.statusBar().showMessage(tr('Frame {v0} is outside the video; showing frame {v1}. CSV rows are retained.', v0=(frame), v1=(target)), 8000)
        return target

    def refresh_bounds(self) -> None:
        max_frame = max(1, int(self.session.max_frame))
        self.slider.setRange(1, max_frame)
        self.frame_spin.setRange(1, max_frame)
        self.update_navigation_units()
        last = int(pd.to_numeric(self.session.working_df['frame'], errors='coerce').max()) if not self.session.working_df.empty else 0
        mismatch = getattr(self.session, 'video_frame_count_verified', False) and last > max_frame
        message = help_message('timeline.frame_count_mismatch', v0=last, v1=max_frame) if mismatch else ''
        set_help(self.frame_count_label, message or help_message('transport.frame_count', v0=max_frame))
        if message and message != getattr(self, '_video_count_warning', ''):
            self.statusBar().showMessage(tr(message), 12000)
        self._video_count_warning = message
        self.update_slider_marks()

    def current_selected_ranges(self) -> list[tuple[int, int]]:
        if (scope := self.local_box_selection_scope()) is not None:
            return list(scope['ranges'])
        manual_names = set(self.selected_manual_names())
        if not manual_names:
            return self._selected_auto_ranges(kept_only=True)
        frames = set(self._selected_auto_frame_data(kept_only=True)[0])
        if manual_names:
            rows = self.manual_track_rows()
            if not rows.empty and "manual_track_name" in rows.columns and "manual_frame_aligned" in rows.columns:
                selected = rows[rows["manual_track_name"].astype(str).isin(manual_names)]
                frames.update(pd.to_numeric(selected["manual_frame_aligned"], errors="coerce").dropna().astype(int).tolist())
        return contiguous_ranges(frames)

    def _selected_auto_ranges(self, *, kept_only: bool) -> list[tuple[int, int]]:
        data = self._selected_auto_frame_data(kept_only=kept_only)
        cache = getattr(self, '_selected_auto_ranges_cache', {})
        entry = cache.get(kept_only)
        if entry is None or entry[0] is not data:
            entry = (data, tuple(contiguous_ranges(data[0])))
            cache[kept_only] = entry
            self._selected_auto_ranges_cache = cache
        return list(entry[1])

    @staticmethod
    def coverage_ranges(counts):
        result=[]
        for frame,count in sorted(counts.items()):
            frame,count=int(frame),min(7,int(count))  # Seven 0.6 layers already round to opaque in 8-bit alpha.
            if result and result[-1][1]+1==frame and result[-1][2]==count:
                result[-1]=(result[-1][0],frame,count)
            else:result.append((frame,frame,count))
        return result

    def selected_timeline_coverage(self):
        if (scope:=self.local_box_selection_scope()) is not None:
            cached=getattr(self,'_timeline_local_coverage',None)
            if cached is not None and cached[0] is scope and cached[1]==self.session.navigation_revision:return cached[2]
            indices=[self.session.uid_index[uid] for uid in scope['uids'] if uid in self.session.uid_index]
            rows=self.session.working_df.loc[indices]
            rows=rows[bool_keep_mask(rows)][['frame','track_id']].drop_duplicates()
            result=self.coverage_ranges(rows.groupby('frame',sort=False).size().to_dict())
            self._timeline_local_coverage=(scope,self.session.navigation_revision,result)
            return result
        names=set(self.selected_manual_names())
        if len(self.selected_track_ids)<=1 and not names:return []
        data=self._selected_auto_frame_data(kept_only=True)
        cached=getattr(self,'_timeline_auto_coverage',None)
        if not names and cached is not None and cached[0] is data:return cached[1]
        counts=Counter(self._selected_auto_counts_cache[1]) if len(self.selected_track_ids)>1 else Counter(data[0])
        if names:
            rows=self.manual_track_rows()
            if not rows.empty:
                rows=rows[rows['manual_track_name'].astype(str).isin(names)][['manual_track_name','manual_frame_aligned']].drop_duplicates()
                counts.update(int(frame) for frame in rows['manual_frame_aligned'].dropna())
        result=self.coverage_ranges(counts)
        if not names:self._timeline_auto_coverage=(data,result)
        return result

    def selected_timeline_segments(self):
        names=set(self.selected_manual_names())
        if len(self.selected_track_ids)+len(names)<2:
            return []
        if (scope:=self.local_box_selection_scope()) is not None:
            cached=getattr(self,'_local_timeline_id_ranges',None)
            if cached is None or cached[0] is not scope or cached[1]!=self.session.navigation_revision:
                indices=[self.session.uid_index[uid] for uid in scope['uids'] if uid in self.session.uid_index]
                rows=self.session.working_df.loc[indices]
                rows=rows[bool_keep_mask(rows)]
                by_id={int(tid):tuple(contiguous_ranges(group['frame'])) for tid,group in rows.groupby('track_id',sort=False)}
                self._local_timeline_id_ranges=(scope,self.session.navigation_revision,by_id)
            else:by_id=cached[2]
        else:
            self._selected_auto_frame_data(kept_only=True)
            by_id=self._selected_auto_ranges_by_id[1]
        result=[(a,b,self.id_rgb(tid)) for tid,ranges in by_id.items() for a,b in ranges]
        if names:
            rows=self.manual_track_rows()
            if not rows.empty:
                for name,group in rows[rows['manual_track_name'].astype(str).isin(names)].groupby('manual_track_name',sort=False):
                    result.extend((a,b,self.manual_name_rgb(name)) for a,b in contiguous_ranges(group['manual_frame_aligned'].dropna()))
        return result

    def ranges_for_track_id(self, track_id: int | None) -> list[tuple[int, int]]:
        if track_id is None:
            return []
        key = (self.session.navigation_revision, int(track_id))
        entry = getattr(self, '_track_ranges_cache', None)
        if entry is None or entry[0] != key:
            entry = (key, tuple(contiguous_ranges(self.session.track_frames(int(track_id), kept_only=True))))
            self._track_ranges_cache = entry
        return list(entry[1])

    def overlap_ranges_for_ids(self, target_id: int | None, source_id: int | None) -> list[tuple[int, int]]:
        if target_id is None or source_id is None:
            return []
        key = (self.session.navigation_revision, int(target_id), int(source_id))
        entry = getattr(self, '_overlap_ranges_cache', None)
        if entry is not None and entry[0] == key:
            return list(entry[1])
        target_frames = set(self.session.track_frames(int(target_id), kept_only=True))
        source_frames = set(self.session.track_frames(int(source_id), kept_only=True))
        ranges = tuple(contiguous_ranges(target_frames & source_frames))
        self._overlap_ranges_cache = (key, ranges)
        return list(ranges)

    def match_page_active(self) -> bool:
        return bool(
            hasattr(self, "command_mode_tabs")
            and hasattr(self, "match_tab_widget")
            and self.command_mode_tabs.currentWidget() is self.match_tab_widget
        )

    def match_selected_frame_sets(self) -> tuple[set[int], set[int]]:
        auto_frames = set(self._selected_auto_frame_data(kept_only=False)[0])
        manual_frames: set[int] = set()
        names = set(self.selected_manual_names())
        if names:
            rows = self.manual_track_rows()
            if not rows.empty:
                selected = rows[rows["manual_track_name"].astype(str).isin(names)]
                manual_frames.update(
                    int(frame)
                    for frame in pd.to_numeric(selected.get("manual_frame_aligned"), errors="coerce").dropna().round().astype(int).tolist()
                )
        return auto_frames, manual_frames

    def match_comparison_slider_ranges(self) -> tuple[list[tuple[int, int]], list[tuple[int, int]], list[tuple[int, int]]]:
        manual_names = self.selected_manual_names()
        if not self.match_page_active() or len(manual_names) > 1:
            return [], [], []
        if not manual_names:
            return self._selected_auto_ranges(kept_only=False), [], []
        auto_frames, manual_frames = self.match_selected_frame_sets()
        return (
            self._selected_auto_ranges(kept_only=False),
            contiguous_ranges(manual_frames),
            contiguous_ranges(auto_frames & manual_frames),
        )

    def _merge_slider_ranges(self, target_id, source_ids):
        key = (self.session.navigation_revision, target_id, tuple(source_ids))
        entry = getattr(self, '_merge_slider_ranges_cache', None)
        if entry is None or entry[0] != key:
            target_frames = (set(self.session.track_frames(int(target_id), kept_only=True))
                             if target_id is not None else set())
            source_frames = set()
            id_ranges={target_id:contiguous_ranges(target_frames)} if target_id is not None else {}
            seen, overlaps = set(target_frames), set()
            for source_id in source_ids:
                if source_id == target_id:
                    continue
                frames = set(self.session.track_frames(int(source_id), kept_only=True))
                id_ranges[source_id]=contiguous_ranges(frames)
                overlaps.update(seen & frames)
                seen.update(frames)
                source_frames.update(frames)
            self._merge_slider_id_ranges=tuple((a,b,tid) for tid,ranges in id_ranges.items() for a,b in ranges)
            data = (tuple(id_ranges.get(target_id,())), tuple(contiguous_ranges(source_frames)),
                    tuple(contiguous_ranges(overlaps)))
            entry = (key, data)
            self._merge_slider_ranges_cache = entry
        return tuple(list(ranges) for ranges in entry[1])

    def scale_placement_frames(self):
        tabs = getattr(self, 'calibrate_tab_widget', None)
        if tabs is None or self.command_mode_tabs.currentWidget() is not tabs:
            return ()
        frames = set()
        bars = self.scale_panel_evidence()[0]
        if not bars and (self.scale_text_user_dirty or self.point_scale_edit.text()):
            placement = self.numeric_scale_frame()
            if placement:
                frames.add(placement)
        for bar in bars:
            observations = bar.get('raw_observations') or ()
            actual = {obs['frame'] for obs in observations if obs and obs.get('frame')}
            frames.update(actual)
            if not actual and bar.get('placement_frame'):
                frames.add(bar['placement_frame'])
        return tuple(sorted(frames))

    def coordinate_placement_marks(self, markers):
        tab = getattr(self, 'markers_tab_widget', None)
        if (tab is None or self.command_mode_tabs.currentWidget() is not self.edit_tab_widget
                or self.edit_tabs.currentWidget() is not tab):
            return ()
        from core.markers import clean_marker_style, marker_coordinate
        from rendering.marker_symbols import SYMBOLS
        marks = []
        for row in sorted(markers, key=lambda m: m['key'] == 'origin'):
            if row['kind'] != 'coordinate':
                continue
            point = marker_coordinate(self.session, row['key'])
            if not point or not point.get('frame'):
                continue
            style = clean_marker_style('coordinate', row.get('style') or {})
            symbol = None if row['key'] == 'origin' else SYMBOLS.get(style['symbol'], style['symbol'])
            marks.append((int(point['frame']), symbol, QColor(style['fill']).getRgb()[:3]))
        return tuple(marks)

    def update_slider_marks(self) -> None:
        if not hasattr(self, "slider"):
            return
        target_id = safe_int(self.merge_target_edit.text(), None) if hasattr(self, "merge_target_edit") else None
        source_ids = (
            sorted(self.parse_id_text(self.merge_source_edit.text()))
            if hasattr(self, "merge_source_edit")
            else []
        )
        show_id_tab_marks = self.id_edit_page_active()
        target_ranges, source_ranges, overlap_ranges = (
            self._merge_slider_ranges(target_id, source_ids) if show_id_tab_marks else ([], [], [])
        )
        merge_candidates = self.identity_review.candidate_segments() if hasattr(self,'identity_review') else []
        match_auto_ranges, match_manual_ranges, match_overlap_ranges = self.match_comparison_slider_ranges()
        event_ranges = (
            [
                (int(event["start"]), int(event["end"]), str(event["type"]))
                for event in self.normalized_info_events() + self.boris_events()
            ]
            if self.info_events_page_active()
            else []
        )
        event_types=list(self.event_type_map().items())
        event_types=sorted(enumerate(event_types),key=lambda item:(safe_int(item[1][1].get('priority'),item[0]+1),item[0]),reverse=True)
        self.slider.event_styles = {key:(tuple(bytes.fromhex(row['color'].lstrip('#'))),5*int(row['band'])+5)
            for _index,(key,row) in event_types if row['enabled'] and int(row['band'])>0}
        if self.info_events_page_active():
            self.slider.event_styles.update({e['type']:((0,139,145),20) for e in self.boris_events()})
        from core.markers import extra_analysis_boundaries

        markers = self.visible_markers()
        marker_keys = {row['key'] for row in markers if row['kind'] == 'frame'}
        self.slider.set_marks(
            id_ranges=self.current_selected_ranges(),
            id_coverage=self.selected_timeline_coverage(),
            id_segments=self.selected_timeline_segments(),
            merge_id_segments=[(a,b,(70,140,255) if tid==target_id else (40,210,80),display_track_id(tid),self.id_rgb(tid))
                               for a,b,tid in self._merge_slider_id_ranges] if show_id_tab_marks else [],
            analysis_start=self.session.working_analysis_start_frame if 'analysis_start_frame' in marker_keys else None,
            analysis_end=self.session.effective_analysis_end() if 'analysis_end_frame' in marker_keys else None,
            capture_frame=self.session.working_capture_frame if 'capture_frame' in marker_keys else None,
            extra_analysis=extra_analysis_boundaries(self.session, markers),
            target_ranges=target_ranges,
            source_ranges=source_ranges,
            overlap_ranges=overlap_ranges,
            merge_candidates=merge_candidates,
            scale_frames=self.scale_placement_frames(),
            coordinate_marks=self.coordinate_placement_marks(markers),
            camera_keyframes=sorted(self.camera_motion_keyframes) if self.camera_keyframe_marks_visible() else [],
            binding_ranges=self.binding_slider_ranges(),
            review_ranges=self.binding_review_slider_ranges(),
            match_auto_ranges=match_auto_ranges,
            match_manual_ranges=match_manual_ranges,
            match_overlap_ranges=match_overlap_ranges,
            event_ranges=event_ranges,
            interpolation_anchors=[
                (which.upper(), frame)
                for which, fields in getattr(self, 'anchor_field_edits', {}).items()
                if hasattr(self, 'interpolate_tab_widget') and self.command_mode_tabs.currentWidget() is self.edit_tab_widget
                and self.edit_tabs.currentWidget() is self.interpolate_tab_widget
                and (frame := safe_int(fields['frame'].text(), None)) is not None
            ],
            swap_anchors=[
                (frame, fields['a'].text().strip(), fields['b'].text().strip())
                for fields in getattr(self, 'swap_field_edits', {}).values()
                if hasattr(self, 'swap_tab_widget') and self.command_mode_tabs.currentWidget() is self.edit_tab_widget
                and self.edit_tabs.currentWidget() is self.swap_tab_widget
                and (frame := safe_int(fields['frame'].text(), None)) is not None
            ],
        )
        self.update_tracking_timeline()

    def update_camera_keyframe_marks(self) -> None:
        """Update only Camera key marks without rebuilding Binding ranges."""
        if not hasattr(self, "slider"):
            return
        self.slider.camera_keyframes = (
            sorted(int(frame) for frame in self.camera_motion_keyframes) if self.camera_keyframe_marks_visible() else []
        )
        self.slider.update()
