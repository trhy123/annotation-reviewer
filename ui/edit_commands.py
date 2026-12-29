from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QTimer, QSignalBlocker, QObject, QEvent, QEventLoop
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
from PySide6.QtWidgets import QVBoxLayout, QWidget
from ui.widgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit
from core.reviewer_core import EditCommand
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
import copy
import math
import pandas as pd
from workers.annotation_edit import AnnotationEditJob, EditCancelled


class ProcessingInputFilter(QObject):
    def __init__(self, window, cancel=None):
        super().__init__(window)
        self.window = window
        self.cancel = cancel if cancel is not None else window.cancel_processing

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return False
        if event.key() != Qt.Key.Key_Escape or QApplication.activeModalWidget() is not None:
            return False
        if obj is not self.window and not (isinstance(obj, QWidget) and self.window.isAncestorOf(obj)):
            return False
        if kind == QEvent.Type.KeyPress:
            self.cancel()
        event.accept()
        return True

class Edit_CommandsMixin:
    def ask_confirm_edit(self, message: str, *, allow_all: bool = False, allow_range: bool = False,
                         default_yes: bool = False, default_range: bool = False) -> str:
        explanation = ('Current Range is not All frames.\n' if allow_all else 'Current scope is All frames.\n' if allow_range else '') + 'Apply this command?'
        if not (allow_all or allow_range) and message.count('\n') < 12 and len(message) < 1600:
            from ui.reviewer_controls import review_question
            answer = review_question(self, tr('Confirm edit'), tr(message) + tr('\n\n') + tr(explanation))
            return 'apply' if answer == QMessageBox.StandardButton.Yes else 'cancel'
        dialog = QDialog(self)
        dialog.setProperty('reviewerPrompt',True)
        dialog.setWindowTitle(tr('Confirm edit'))
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(tr(message))
        text.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        layout.addWidget(text, 1)
        notice = QLabel(tr(explanation));notice.setWordWrap(True);layout.addWidget(notice)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Yes | QDialogButtonBox.StandardButton.No)
        result = {'value': 'cancel'}
        if allow_all:
            apply_all = buttons.addButton(tr('Apply on all'), QDialogButtonBox.ButtonRole.ActionRole)
            buttons.layout().insertWidget(0, apply_all)
            apply_all.clicked.connect(lambda: (result.update(value='all'), dialog.accept()))
        if allow_range:
            apply_range = buttons.addButton(tr('Apply on Range'), QDialogButtonBox.ButtonRole.ActionRole)
            buttons.layout().insertWidget(0, apply_range)
            apply_range.clicked.connect(lambda: (result.update(value='range'), dialog.accept()))
        yes = buttons.button(QDialogButtonBox.StandardButton.Yes)
        yes.clicked.connect(lambda: (result.update(value='apply'), dialog.accept()))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        available = self.screen().availableGeometry()
        body_height = max(90, min(360, (message.count('\n') + 2) * text.fontMetrics().lineSpacing()))
        dialog.resize(min(360, available.width() - 60), min(body_height + buttons.sizeHint().height() + notice.sizeHint().height() + 48, available.height() - 80))
        default = yes
        if allow_range and default_range:
            default = apply_range
        elif allow_all and not default_yes:
            default = apply_all
        default.setDefault(True)
        default.setFocus()
        dialog.exec()
        dialog.deleteLater()
        return result['value']

    def use_range_scope(self, command=None):
        with QSignalBlocker(self.all_frames_check):self.all_frames_check.setChecked(False)
        ranges=self.current_ranges(default_all=False)
        def narrow(params):
            params.pop('_all_frames_scope',None)
            params['ranges']=ranges
            for child in params.get('commands',[]):narrow(child.setdefault('params',{}))
        if command is not None:narrow(command.params)
        self.update_slider_marks()
        return ranges

    def annotation_commit_busy(self) -> bool:
        return bool(getattr(self, '_processing_depth', 0)
                    or getattr(self, '_active_document_load', None) is not None
                    or getattr(self, 'annotation_save_snapshot_pending', False))

    def confirm_and_apply(self, command: EditCommand, *, confirm: bool = True,
                          preview_override: str | None = None, sync_boutlist: bool = True,
                          use_ui_scope: bool = True, combine_with=None) -> bool:
        if self.annotation_commit_busy() or not self.require_video_index():
            return False
        if getattr(self,'_preview_native_edit',False):
            if confirm and QMessageBox.question(self,tr('Edit preview'),tr(command.describe()) + tr('\nApply to this preview source only?')) != QMessageBox.StandardButton.Yes:
                return False
            self.session.working_df = self.session._apply_command(self.session.working_df,command)
            return True
        if getattr(self,'filter_edit_rows',None) is not None and self.filter_edit_guard():
            return False
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            self.statusBar().showMessage(tr('This review-only operation requires Load result. Box and ID edits can use the preview layer.'), 4000)
            return False
        if use_ui_scope:
            self.mark_command_scope(command)
        if confirm:
            try:
                preview = preview_override if preview_override is not None else self.session.preview_command(command,translate=tr)
            except Exception as exc:
                QMessageBox.critical(self, tr("Preview failed"), tr(str(exc)))
                return False
            all_scope=command.params.get('_all_frames_scope',False)
            decision=self.ask_confirm_edit(preview,allow_range=bool(all_scope and command.op in
                {'delete','class','merge','split','set_id','update_box','add','swap_range','batch_edit','change_position'}))
            if decision=='range':self.use_range_scope(command)
            elif decision != 'apply':
                return False
        if not self.prepare_for_annotation_edit():
            return False
        applied = False
        try:
            self.begin_processing()
            previous_capture_frame=self.session.working_capture_frame
            self.session.add_command(command)
            history = self.session.commands
            if (combine_with and len(history)>=2 and history[-2] is combine_with[0]
                    and history[-1] is command):
                # Only join adjacent edits from the same live copy. Replay retains each child.
                children = combine_with[1]
                combined = self.combined_change_command([*children, command])
                combined.note = children[0].note
                combined.history_order = command.history_order
                from media.video_timeline import capture_command_pictures
                capture_command_pictures(self.session, combined)
                history[-2:] = [combined]
                command = combined
            self.after_model_changed(
                command.describe(),
                selection_remap=self.edit_selection_remap_for_command(command),
                command=command,
                history_ops=None if use_ui_scope else {command.op},
                previous_capture_frame=previous_capture_frame,
            )
            applied = True
        except EditCancelled:
            self.handle_edit_cancelled()
            return False
        except Exception as exc:
            QMessageBox.critical(self, tr("Edit failed"), tr(str(exc)))
            return False
        finally:
            self.end_processing()
        if applied and sync_boutlist:
            boutlist_fields = self.boutlist_fields_for_command(command)
            if boutlist_fields:
                reason = tr('Scale calibration changed.') if command.op in ('set_scale', 'set_scale_calibration') else command.describe()
                self.prompt_update_boutlist_fields(boutlist_fields, reason=reason,
                    include_empty=command.op in ('set_window', 'set_capture', 'set_hive', 'set_info_points'))
        return applied

    def set_background_progress(self, key, text=None, *, value=None):
        jobs=getattr(self,'_processing_jobs',None)
        if jobs is None:jobs=self._processing_jobs={}
        values=getattr(self,'_processing_values',None)
        if values is None:values=self._processing_values={}
        if text:
            jobs[key]=text
            values[key]=value
        else:
            jobs.pop(key,None)
            values.pop(key,None)
        visible=bool(jobs)
        if visible:
            current=next(reversed(jobs))
            message=jobs[current]
            progress=values.get(current)
            self.processing_bar.setRange(0,100 if progress is not None else 0)
            if progress is not None:self.processing_bar.setValue(int(progress))
            self.processing_label.setText(tr(message));self.processing_label.setToolTip(tr('\n'.join(jobs.values())))
        self.processing_label.setVisible(visible);self.processing_bar.setVisible(visible)

    def cancel_processing(self) -> bool:
        if not getattr(self, '_processing_depth', 0):
            return False
        self._edit_cancel_requested = True
        worker = getattr(self, '_active_edit_worker', None)
        if worker is not None:
            worker.cancel()
            self._edit_wait_loop.quit()
        self.statusBar().showMessage(tr('Operation canceled.'), 8000)
        return True

    def processing_checkpoint(self) -> None:
        if getattr(self, '_processing_depth', 0):
            QApplication.processEvents()
            if self._edit_cancel_requested:
                raise EditCancelled()

    def run_session_edit(self, method, *args, **kwargs):
        self.processing_checkpoint()
        source = self.session
        revision = source.navigation_revision
        worker = AnnotationEditJob(source, method, args, kwargs)
        loop = QEventLoop(self)
        poll = QTimer(loop)
        poll.setInterval(10)
        poll.timeout.connect(lambda: loop.quit() if worker.done.is_set() else None)
        self._active_edit_worker, self._edit_wait_loop = worker, loop
        try:
            worker.start()
            poll.start()
            loop.exec()
            if (self._edit_cancel_requested or not worker.done.is_set()
                    or source is not self.session or source.navigation_revision != revision):
                worker.cancel()
                raise EditCancelled()
            if worker.error is not None:
                raise worker.error
            source.__dict__.update(worker.changes)
            return worker.result
        finally:
            poll.stop()
            if worker.done.is_set():
                worker.changes = {}
            self._active_edit_worker = self._edit_wait_loop = None
            loop.deleteLater()

    def handle_edit_cancelled(self) -> None:
        # Manual edits already keep their own before-state. Reuse it instead
        # of copying manual data or all previous undo payloads again.
        before = getattr(self, '_processing_manual_state', None)
        if before is not None:
            prior = {id(item) for item in before['undo']}
            added = next((item for item in self.manual_undo_stack if id(item) not in prior), None)
            if added is not None:
                self.restore_manual_state(added)
                self.manual_undo_stack = before['undo']
                self.manual_redo_stack = before['redo']
                self.manual_history_entries = before['history']
                self._history_sequence = before['sequence']
                self.update_history_table()
        self.statusBar().showMessage(tr('Operation canceled.'), 8000)

    def begin_processing(self, text="Processing edit...") -> None:
        if not getattr(self, '_processing_depth', 0):
            self._edit_cancel_requested = False
            self._processing_session = self.session
            self.session._edit_runner = self.run_session_edit
            self._processing_manual_state = dict(undo=list(self.manual_undo_stack), redo=list(self.manual_redo_stack),
                history=[dict(entry) for entry in self.manual_history_entries], sequence=self._history_sequence)
            self._processing_input_filter = ProcessingInputFilter(self)
            QApplication.instance().installEventFilter(self._processing_input_filter)
        self._processing_depth=getattr(self,'_processing_depth',0)+1
        self.set_background_progress('edit',text)
        self.statusBar().showMessage(tr(text))
        QApplication.processEvents()

    def end_processing(self) -> None:
        self._processing_depth=max(0,getattr(self,'_processing_depth',0)-1)
        if not self._processing_depth:
            self.set_background_progress('edit')
            self._processing_session.__dict__.pop('_edit_runner', None)
            QApplication.instance().removeEventFilter(self._processing_input_filter)
            self._processing_input_filter.deleteLater()
            self._processing_manual_state = None

    def linked_id_changes(self, command):
        """Report overlapping references without guessing which animal a partial rename follows."""
        from core.markers import annotation_links
        steps = command.params.get('commands', []) if command.op == 'batch_edit' else [
            dict(op=command.op, params=command.params)]
        changes = []
        for step in steps:
            op, p = step['op'], step['params']
            if op not in ('merge','set_id','split','swap_range','swap_rows'):
                continue
            ids = set(p.get('track_ids') or [])
            ids.update(p[k] for k in ('source_id','target_id','track_id','new_id','id_a','id_b') if k in p)
            ranges = p.get('ranges')
            if op == 'swap_rows':
                ranges = []
                for field in ('uid_a','uid_b'):
                    idx = self.session.uid_index.get(str(p[field]))
                    if idx is not None:
                        row = self.session.working_df.loc[idx]
                        ids.add(int(row['track_id']))
                        ranges.append((int(row['frame']), int(row['frame'])))
            changes.append((ids, ranges))
        if not changes:
            return []
        refs = annotation_links(dict(info_points=self.session.working_info_points,
                                     info_events=self.session.working_info_events,
                                     capture_frame=self.session.working_capture_frame))
        return [ref for ref in refs if any(ids.intersection(ref['ids']) and
                (not ranges or ref['start'] is None or any(a<=ref['end'] and b>=ref['start'] for a,b in ranges))
                for ids, ranges in changes)]

    def after_model_changed(
        self,
        message: str,
        *,
        selection_remap: dict[int, int] | None = None,
        command: EditCommand | None = None,
        history_ops: set[str] | None = None,
        previous_capture_frame: int | None = None,
    ) -> None:
        if history_ops is None:
            if command is not None:
                self.mark_command_scope(command)
            else:
                self.session.invalidate_incremental_save()
        ops = history_ops if history_ops is not None else ({command.op} if command else set())
        if ops and ops <= {'set_info_points', 'set_info_events', 'set_track_label'}:
            self.after_lightweight_metadata_changed(message, command, ops=ops)
            return
        if "set_capture" in ops:
            self.preserve_manual_capture_alignment(previous_capture_frame)
        edit_selection_state = self.capture_edit_selection_state()
        self._annotation_revision += 1
        if hasattr(self,'filter_controller'):
            self.filter_controller.invalidate()
            self.refresh_filter_fields()
        metadata_ops = {
            "set_window", "set_capture", "set_hive", "set_scale", "set_scale_calibration",
            "set_info_points", "set_info_events",
        }
        manual_geometry_changed = False
        if "set_hive" in ops:
            self.update_marker_table()
            if hasattr(self, "canvas"):
                self.canvas.invalidate_gl_static_overlay()
        if ops & {"set_scale", "set_scale_calibration"}:
            change = command.params.get('geometry_change') if command is not None else None
            if change:
                applied = any(item is command for item in self.session.commands)
                state = change['after' if applied else 'before']
                camera = state['camera']
                if camera != self.compact_camera_state():
                    self.load_camera_motion_from_working_df(compact_override=camera,
                                                            resolved_enable=camera.get('enabled', False))
                report = copy.deepcopy(state['report'])
                self.session.geometry_revision = self.session.metadata['geometry_revision'] = report
                self.session.geometry_revision_source = report.get('source')
            self.update_marker_table()
            if not self.scale_edit_active:
                self.set_scale_field_text(self.current_committed_scale_calibration())
            if hasattr(self, "canvas"):
                self.canvas.invalidate_gl_static_overlay()
            self.refresh_scale_bar_overlay()
        if ops & {"set_info_points", "set_window", "set_capture"}:
            self.update_marker_table()
        if "set_info_events" in ops:
            self.update_info_events_table()
        if self.manual_bundle is not None and (ops - metadata_ops or not ops or 'set_capture' in ops):
            affected_frames: set[int] = set()
            affected_uids: set[str] = set()
            affected_auto_ids: set[int] = set()
            affected_manual_names: set[str] = set()
            if (
                command is not None
                and command.op not in metadata_ops
                and command.op != "binding_delta"
            ):
                ranges=list(command.params.get("ranges",[]) or [])+list(command.params.get("gap_ranges",[]) or [])
                # Invalidation needs existing annotation/manual pictures, not every
                # integer in the requested span (an open end can be enormous).
                known_frames=set(self.session.frame_index)
                known_frames.update(self.manual_points_by_frame)
                candidates=self.manual_binding_model.candidates
                if "manual_frame_aligned" in candidates:
                    known_frames.update(pd.to_numeric(candidates["manual_frame_aligned"],errors="coerce").dropna().astype(int))
                affected_frames.update(frame for frame in known_frames
                    if any(min(a,b)<=frame<=max(a,b) for a,b in ranges))
                for key in ("frame", "frame_a", "frame_b"):
                    value = safe_int(command.params.get(key), None)
                    if value is not None:
                        affected_frames.add(int(value))
                for key in ("uid", "uid_a", "uid_b"):
                    uid = str(command.params.get(key, "")).strip()
                    if uid:
                        affected_uids.add(uid)
                affected_uids.update(
                    str(value).strip()
                    for value in [*command.params.get("source_uids", []), *command.params.get("remove_uids", [])]
                    if str(value).strip()
                )
                for key in ("track_id", "source_track_id", "source_id", "target_id", "new_id", "id_a", "id_b"):
                    value = safe_int(command.params.get(key), None)
                    if value is not None:
                        affected_auto_ids.add(int(value))
                affected_auto_ids.update(
                    int(value)
                    for value in command.params.get("track_ids", []) or []
                    if safe_int(value, None) is not None
                )
                affected_manual_names.update(
                    str(value).strip()
                    for value in command.params.get("manual_track_names", []) or []
                    if str(value).strip()
                )
                manual_geometry_changed = bool(affected_manual_names)
                # Preserve the current review colors while the replacement
                # candidates are built. Unknown-scope and metadata edits must
                # never invalidate every manual track.
                if affected_frames or affected_uids or affected_auto_ids:
                    if command.op == "delete" or command.params.get('remove_uids'):
                        invalid_names, invalid_frames = (
                            self.manual_binding_model.invalidate_candidate_sources(
                                source_uids=affected_uids,
                                auto_track_ids=affected_auto_ids,
                                frames=affected_frames,
                            )
                        )
                        affected_manual_names.update(invalid_names)
                        affected_frames.update(invalid_frames)
                    else:
                        self.manual_binding_model.mark_candidates_stale(
                            frames=affected_frames,
                            source_uids=affected_uids,
                        )
                    self.schedule_local_manual_match(
                        frames=affected_frames,
                        source_uids=affected_uids,
                        manual_track_names=affected_manual_names,
                    )
            # Reconcile once after all candidate invalidation. Previously this
            # method built two full Binding snapshots for a single Edit.
            self.manual_binding_model.synchronize_working_state(
                self.session.working_df
            )
            self.manual_match_df = self.manual_binding_model.candidates.copy(
                deep=False
            )
            if self.manual_match_preview_active:
                self.rebuild_manual_match_preview_index(active=True)
                self.rebuild_consumed_source_preview_index()
            self.sync_manual_match_button_state()
            if manual_geometry_changed:
                self.invalidate_manual_overlay_caches(
                    refresh=False,
                    schedule=False,
                )
            else:
                self.invalidate_binding_overlay_caches(
                    refresh=False,
                    schedule=False,
                )
            self.update_manual_match_summary()
            if (
                hasattr(self, "manual_table_widget")
                and self.tabs.currentWidget() is self.manual_table_widget
            ):
                if manual_geometry_changed:
                    self.update_manual_tables()
                else:
                    self.update_manual_frame_table()
                    self.update_manual_binding_table()
        if self.timer.isActive():
            self.timer.stop()
            self.stop_decode_worker()
            self.play_btn.setText(tr("▷"))
        self.operation_label.setText(tr(message))
        self.refresh_bounds()
        self.restore_edit_selection_state(edit_selection_state, id_remap=selection_remap)
        changed_layers: list[str] | None = None
        if ops - metadata_ops:
            changed_layers = ["auto"]
            if manual_geometry_changed:
                changed_layers.append("manual")
            if self.trail_overlay_requested():
                changed_layers.append("trail")
        self.schedule_overlay_snapshot_rebuild(
            message,
            layers=changed_layers,
        )
        self.show_frame(min(self.current_frame, self.session.max_frame), update_panels=True)
        # Sidebar/table rebuilding can emit selection changes after the dataframe
        # received new row UIDs.  Reassert the stable ID selection once more, then
        # refresh the current-frame overlay so selected styling appears immediately.
        self.restore_edit_selection_state(edit_selection_state, id_remap=selection_remap)
        self.update_selected_info()
        # Coalesce the selection repaint with the next Qt event turn.
        QTimer.singleShot(0, self, lambda: self.refresh_display())
        if self.tabs.currentWidget() is not self.history_table.parentWidget():
            self.history_table.clearSelection()
            self._history_table_dirty = True
        else:
            self.update_history_table()
        self.update_window_title()
        links = self.linked_id_changes(command) if command is not None else []
        if links:
            names = ', '.join(dict.fromkeys(ref['key'] for ref in links))
            message = tr('Check {count} marker/event ID references (unchanged): {names}', count=len(links), names=names)
        self.statusBar().showMessage(tr(message))
        QTimer.singleShot(400, self, lambda: self.schedule_recovery_snapshot("model"))

    def after_lightweight_metadata_changed(self, message: str, command: EditCommand, *, ops=None) -> None:
        """Commit non-geometric metadata without rebuilding video/binding layers."""
        ops = ops if ops is not None else {command.op}
        if ops != {'set_track_label'}:
            self._annotation_revision += 1
            if hasattr(self,'filter_controller'):
                self.filter_controller.invalidate()
        if 'set_track_label' in ops:
            if self.tabs.currentWidget() is self.ids_table_widget:
                self.update_ids_table()
            self.track_table_dirty = True
            self.update_selected_info()
            self.refresh_display()
        self.operation_label.setText(tr(message))
        if "set_info_events" in ops:
            self.update_info_events_table()
            self.refresh_active_info_event_hud()
            self.update_slider_marks()
        if "set_info_points" in ops:
            self.update_marker_table()
            changed = command.params.get('values', {}) if command is not None else {}
            if (command is None or 'trk_video_reference' in changed) and hasattr(self, 'match_video_reference_edit'):
                from matching.manual_track_matching import DEFAULT_VIDEO_REFERENCE
                reference = self.session.working_info_points.get('trk_video_reference', DEFAULT_VIDEO_REFERENCE)
                self.match_video_reference_edit.set_reference(reference)
                self.manual_metadata['trk_video_reference'] = reference
            if command is None or {'markers', 'marker_types', 'captor_id_at_capture', 'victim_id_at_capture'} & changed.keys():
                self.refresh_display()
            if command is None or {'markers', 'marker_types'} & changed.keys():
                self.refresh_metric_grid_overlay()
                self.update_slider_marks()
                self.update_selected_info()
        self._history_table_dirty = True
        if (
            hasattr(self, "tabs")
            and hasattr(self, "history_table")
            and self.tabs.currentWidget() is self.history_table.parentWidget()
        ):
            self.update_history_table()
        self.update_window_title()
        self.statusBar().showMessage(tr(message))
        self.schedule_recovery_snapshot("metadata")

    def edit_confirmation_required(self, operation: str) -> bool:
        check = getattr(self, "change_confirm_check", None)
        if check is None:
            return True
        state = check.checkState()
        if state == Qt.CheckState.Checked:
            return True
        if state == Qt.CheckState.PartiallyChecked:
            return str(operation).strip().lower() in {"class", "delete"}
        return False
