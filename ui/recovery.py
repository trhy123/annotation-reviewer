from __future__ import annotations
from app.i18n import tr
from app.constants import PERFORMANCE_DEFAULTS
from ui.file_picker import get_open_file_name
from PySide6.QtCore import QProcess
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from ui.widgets import QDialog
from PySide6.QtWidgets import QFileDialog
from PySide6.QtWidgets import QHBoxLayout
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from ui.widgets import QPushButton
from PySide6.QtWidgets import QVBoxLayout
from collections import deque
from matching.manual_binding_model import ManualBindingModel
from matching.manual_track_matching import ManualAlignment
from pathlib import Path
from core.camera_geometry import INTEGER_CAMERA
from core.reviewer_core import V5AnnotationSession
from core.reviewer_core import bout_identifier
from core.reviewer_core import safe_int
from rendering.reviewer_render import rasterize_vector_trails_to_layers
from core.scale_calibration import normalize_calibration
from core.session_recovery import DEFAULT_LAYER_CACHE_DIR
from core.session_recovery import DEFAULT_RECOVERY_DIR
from core.session_recovery import SessionRecoveryStore
from core.session_recovery import runtime_path
from core.session_recovery import snapshot_bout_component
from typing import Any
from media.video_timeline import get_video_timeline, session_has_picture_refs
import copy
import json
import math
import pandas as pd
import tempfile
import time
from app.config import collapse_portable_path, expand_portable_path
from ui.widgets import QComboBox


_CONTINUOUS_RECOVERY_FIELDS = (
    '_continuous_change_track_id', '_continuous_change_commands',
    '_continuous_steps', '_continuous_redo_steps',
    '_continuous_change_manual_snapshot_saved', '_continuous_change_manual_changed',
    '_continuous_change_manual_names', '_continuous_change_frames',
    '_continuous_change_messages', '_continuous_draw_preview_by_frame',
)


class RecoveryMixin:
    def choose_runtime_directory(self, target: str) -> None:
        if str(target) == "recovery":
            edit = self.recovery_dir_edit
            title = "Recovery directory"
        else:
            edit = self.overlay_cache_dir_edit
            title = "Overlay layer cache directory"
        initial = expand_portable_path(edit.text().strip()) or str(Path(tempfile.gettempdir()))
        chosen = QFileDialog.getExistingDirectory(self, tr(title), initial)
        if not chosen:
            return
        edit.setText(collapse_portable_path(chosen))
        if str(target) == "recovery":
            self.recovery_settings_changed()
        else:
            self.idle_layer_cache_settings_changed()

    def save_recovery_snapshot_as(self) -> None:
        initial_dir = self.recovery_store.manual_directory
        initial_dir.mkdir(parents=True, exist_ok=True)
        bout_id = snapshot_bout_component(self.current_recovery_bout_id())
        default_name = f"annotation_reviewer_{bout_id}_{time.strftime('%Y%m%d_%H%M%S')}.pkl"
        chosen, _filter = QFileDialog.getSaveFileName(
            self,
            tr("Save recovery snapshot"),
            str(initial_dir / default_name),
            tr("Recovery snapshots (*.pkl *.pickle)"),
        )
        if not chosen:
            return
        self.begin_loading("Saving recovery snapshot...")
        future = self.recovery_store.save_manual_async(Path(chosen), self.recovery_payload("manual-save-as"))

        def finish_when_ready() -> None:
            if not future.done():
                QTimer.singleShot(100, finish_when_ready)
                return
            self.end_loading()
            try:
                target = future.result()
            except Exception as exc:
                QMessageBox.critical(self, tr("Snapshot save failed"), tr(str(exc)))
                return
            QMessageBox.information(self, tr("Snapshot saved"), tr('Recovery snapshot saved:\n{v0}', v0=(target)))

        QTimer.singleShot(100, finish_when_ready)

    def open_recovery_snapshot(self) -> None:
        initial_dir = self.recovery_store.directory
        initial_dir.mkdir(parents=True, exist_ok=True)
        chosen, _filter = get_open_file_name(
            self,
            tr("Open recovery snapshot"),
            str(initial_dir),
            "Recovery snapshots (*.manifest.json *.pkl *.pickle);;"
            "Incremental manifests (*.manifest.json);;"
            "Manual snapshots (*.pkl *.pickle);;All files (*.*)",
        )
        if not chosen:
            return
        try:
            payload = self.recovery_store.load(Path(chosen))
        except Exception as exc:
            QMessageBox.critical(self, tr("Snapshot open failed"), tr(str(exc)))
            return
        if payload is None:
            QMessageBox.warning(self, tr("Snapshot open failed"), tr("The selected snapshot is empty or unavailable."))
            return
        answer = QMessageBox.question(
            self,
            tr("Open recovery snapshot?"),
            tr("Replace the current in-memory session with the selected snapshot? Unsaved current changes will be replaced."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.restore_recovery_payload(payload)

    def recovery_settings_changed(self, *_args) -> None:
        enabled = bool(self.recovery_enabled_check.isChecked()) if hasattr(self, "recovery_enabled_check") else self._recovery_enabled
        raw_directory = (
            self.recovery_dir_edit.text().strip()
            if hasattr(self, "recovery_dir_edit")
            else collapse_portable_path(DEFAULT_RECOVERY_DIR)
        )
        portable_directory = self.display_file_path(raw_directory or DEFAULT_RECOVERY_DIR)
        directory = runtime_path(portable_directory, DEFAULT_RECOVERY_DIR)
        if hasattr(self, "recovery_dir_edit") and self.recovery_dir_edit.text().strip() != portable_directory:
            self.recovery_dir_edit.setText(portable_directory)
        if directory != self.recovery_store.directory:
            if hasattr(self,'operation_stash'):
                from core.operation_stash import OperationStash
                self.operation_input_history.flush();self.operation_stash.close()
                self.operation_stash=OperationStash(directory/'operation_stash')
                self.operation_input_history.last.clear();self.operation_input_history.before.clear()
            old_store = self.recovery_store
            self.recovery_store = SessionRecoveryStore(directory)
            self._recovery_unclean_session = self.recovery_store.begin_session() if enabled else False
            old_store.release_session()
            old_store.shutdown()
        self._recovery_enabled = enabled
        if enabled:
            if not self.recovery_store.lock_path.exists():
                self._recovery_unclean_session = self.recovery_store.begin_session()
            if hasattr(self, "recovery_timer"):
                self.recovery_timer.start()
        elif hasattr(self, "recovery_timer"):
            self.recovery_timer.stop()
            self.recovery_store.release_session()

    def idle_layer_cache_settings_changed(self, *_args) -> None:
        self.configure_runtime_caches()
        self.cancel_idle_layer_cache(clear_memory=False)
        if not getattr(self, "_loading_display_settings", False):
            self.schedule_idle_layer_cache(self.current_frame)

    def configure_runtime_caches(self) -> None:
        if not hasattr(self, "idle_layer_cache"):
            return
        raw_cache_dir = (
            self.overlay_cache_dir_edit.text().strip()
            if hasattr(self, "overlay_cache_dir_edit")
            else collapse_portable_path(DEFAULT_LAYER_CACHE_DIR)
        )
        portable_cache_dir = self.display_file_path(raw_cache_dir or DEFAULT_LAYER_CACHE_DIR)
        cache_dir = runtime_path(portable_cache_dir, DEFAULT_LAYER_CACHE_DIR)
        if hasattr(self, "overlay_cache_dir_edit") and self.overlay_cache_dir_edit.text().strip() != portable_cache_dir:
            self.overlay_cache_dir_edit.setText(portable_cache_dir)
        entries = max(0, int(self.idle_layer_cache_frames_spin.value()) if hasattr(self, "idle_layer_cache_frames_spin") else 4)
        max_mb = max(32, int(self.idle_layer_cache_mb_spin.value()) if hasattr(self, "idle_layer_cache_mb_spin") else PERFORMANCE_DEFAULTS["display/idle_layer_cache_mb"])
        self.idle_layer_cache.configure(cache_dir, max_entries=entries, max_mb=max_mb)

    def clear_idle_layer_cache(self) -> None:
        self.cancel_idle_layer_cache(clear_memory=True)
        self.idle_layer_cache.clear_disk()
        self.statusBar().showMessage(tr("Cleared idle overlay layer cache."), 4000)

    def idle_layer_cache_enabled(self) -> bool:
        return bool(
            hasattr(self, "idle_layer_cache_check")
            and self.idle_layer_cache_check.isChecked()
            and hasattr(self, "overlay_cache_layers_check")
            and self.overlay_cache_layers_check.isChecked()
            and not self.camera_expanded_canvas_enabled()
            and self.session.width > 0
            and self.session.height > 0
        )

    def idle_layer_cache_key(self, vector_key: Any, frame_shape: tuple[int, ...], frame_id: int) -> tuple[Any, ...]:
        moved_static_trail = frame_id if vector_key and vector_key[0] == 'simple-static' and self.trail_camera_motion() else None
        return (
            "v38-explicit-alpha-trail-layer", vector_key, moved_static_trail,
            tuple(int(value) for value in frame_shape[:2]),
            int(getattr(self.canvas, "presentation_epoch", 0)),
            int(getattr(self, "_annotation_revision", 0)),
        )

    def cancel_idle_layer_cache(self, *, clear_memory: bool = False) -> None:
        self._idle_layer_generation = int(getattr(self, "_idle_layer_generation", 0)) + 1
        if hasattr(self, "_idle_layer_queue"):
            self._idle_layer_queue.clear()
        if hasattr(self, "idle_layer_timer"):
            self.idle_layer_timer.stop()
        future = getattr(self, "_idle_layer_future", None)
        if future is not None and (future.cancel() or future.done()):
            self._idle_layer_future = None
            self._idle_layer_future_context = None
        if clear_memory and hasattr(self, "idle_layer_cache"):
            self.idle_layer_cache.clear_memory()

    def schedule_idle_layer_cache(self, frame_id: int) -> None:
        # Continuous Trail is rasterized at the viewport's physical scale and
        # cached by the canvas. Source-frame alpha layers cannot serve that
        # renderer; prewarming them only competes for CPU and memory. Keep the
        # disk cache API for explicit legacy consumers, not automatic warming.
        self.cancel_idle_layer_cache(clear_memory=False)

    def process_idle_layer_cache(self) -> None:
        future = self._idle_layer_future
        if future is not None and future.done():
            context = getattr(self, "_idle_layer_future_context", None)
            self._idle_layer_future = None
            self._idle_layer_future_context = None
            try:
                result = future.result()
                current_context = (
                    int(self._idle_layer_generation),
                    int(getattr(self.canvas, "presentation_epoch", 0)),
                )
                if result is not None and context == current_context and not getattr(self, "_closing", False):
                    cache_key, layers = result
                    self.idle_layer_cache.put(cache_key, layers, persist=not self.playback_is_running())
            except Exception as exc:
                if context == (
                    int(self._idle_layer_generation),
                    int(getattr(self.canvas, "presentation_epoch", 0)),
                ) and not getattr(self, "_closing", False):
                    self.statusBar().showMessage(tr('Idle overlay cache skipped: {v0}', v0=(exc)), 4000)
        if self.playback_is_running() or not self.idle_layer_cache_enabled():
            self.idle_layer_timer.stop()
            return
        if (
            self._idle_layer_future is not None
            or self.tracking_controller.running
            or self.tracking_controller.rapid_manual
        ):
            return
        if not self._idle_layer_queue:
            self.idle_layer_timer.stop()
            return
        frame_id = int(self._idle_layer_queue.popleft())
        trails = self.build_vector_trails(frame_id)
        vector_key = self._vector_trails_frame_cache_key
        if not trails or vector_key is None:
            return
        shape = (int(self.session.height), int(self.session.width), 3)
        cache_key = self.idle_layer_cache_key(vector_key, shape, frame_id)
        if self.idle_layer_cache.get(cache_key, allow_disk=False) is not None:
            return
        use_gpu_raster = bool(self.preview_gpu_overlay_enabled() and self.gpu_trail_raster_check.isChecked())
        workers = max(1, int(self.overlay_preview_workers_spin.value()))
        context = (int(self._idle_layer_generation), int(getattr(self.canvas, "presentation_epoch", 0)))

        def load_or_rasterize():
            def current():
                return context == (
                    int(self._idle_layer_generation),
                    int(getattr(self.canvas, "presentation_epoch", 0)),
                ) and not getattr(self, "_closing", False)
            if not current():
                return None
            # LayerDiskCache.get(allow_disk=True) mutates its shared RAM LRU.
            # A worker must not repopulate it before the GUI generation gate.
            layers = rasterize_vector_trails_to_layers(
                shape, trails, workers=workers, use_gpu_raster=use_gpu_raster,
            )
            return (cache_key, layers) if current() else None

        self._idle_layer_future_context = context
        self._idle_layer_future = self._idle_layer_executor.submit(load_or_rasterize)

    def current_recovery_bout_id(self) -> str:
        metadata = getattr(self.session, "metadata", {}) or {}
        value = bout_identifier(metadata)
        if value:
            return value
        df = getattr(self.session, "working_df", pd.DataFrame())
        if not df.empty and "bout_id" in df.columns:
            values = df["bout_id"].dropna().astype(str).str.strip()
            values = values[values.ne("")]
            if not values.empty:
                return str(values.iloc[0])
        if getattr(self.session, "video_path", None):
            return Path(self.session.video_path).stem
        if getattr(self.session, "annotation_path", None):
            return Path(self.session.annotation_path).stem
        return "untitled"

    def recovery_payload(self, reason: str) -> dict[str, Any]:
        return {
            "format": 2,
            "bout_id": self.current_recovery_bout_id(),
            "created_at": time.time(),
            "reason": str(reason),
            "session": self.tracking_controller.recovery_session(deferred=True) if hasattr(self, "tracking_controller") else copy.deepcopy(self.session),
            "continuous_edit_state": copy.deepcopy({
                'enabled': bool(self.change_continuous_check.isChecked()),
                **{name: getattr(self, name) for name in _CONTINUOUS_RECOVERY_FIELDS},
            }),
            "current_frame": int(self.current_frame),
            "video_picture_identities": get_video_timeline(self.session.video_path).snapshot_identities()
                if get_video_timeline(self.session.video_path) is not None and not get_video_timeline(self.session.video_path).active else {},
            "manual_track_path": str(self.manual_track_path) if self.manual_track_path else "",
            "manual_metadata": copy.deepcopy(self.manual_metadata),
            "manual_alignment_controls": {
                "frame_offset": int(self.match_shift_spin.value()) if hasattr(self, "match_shift_spin") else 0,
                "x_offset": int(self.match_dx_spin.value()) if hasattr(self, "match_dx_spin") else 0,
                "y_offset": int(self.match_dy_spin.value()) if hasattr(self, "match_dy_spin") else 0,
            },
            "manual_bundle": copy.deepcopy(self.manual_bundle),
            "manual_points_by_frame": copy.deepcopy(self.manual_points_by_frame),
            "manual_match_df": self.manual_match_df.copy(deep=True),
            "manual_binding_model": self.manual_binding_model.to_state(),
            "manual_summary_df": self.manual_summary_df.copy(deep=True),
            "manual_match_preview_uids": set(self.manual_match_preview_uids),
            "manual_match_preview_active": bool(self.manual_match_preview_active),
            "manual_match_enabled": bool(self.manual_match_enabled),
            "annotation_revision": int(self._annotation_revision),
            "manual_match_source_revision": int(self._manual_match_source_revision),
            "manual_match_overrides": copy.deepcopy(self.manual_match_overrides),
            "consumed_source_preview_rows_by_frame": copy.deepcopy(
                self.consumed_source_preview_rows_by_frame
            ),
            # Undo snapshots are immutable after they are pushed.  Copy only
            # the containers here: recursively copying every historical
            # binding delta on the GUI thread causes recovery autosaves to
            # stall unrelated UI actions such as switching the History tab.
            "manual_undo_stack": list(self.manual_undo_stack),
            "manual_redo_stack": list(self.manual_redo_stack),
            "manual_history_entries": copy.deepcopy(self.manual_history_entries),
            "prior_history_entries": copy.deepcopy(self.prior_history_entries),
            "history_sequence": int(self._history_sequence),
            "camera_picture_refs": copy.deepcopy(getattr(self, '_camera_picture_refs', {})),
            "camera_timeline_base": copy.deepcopy(getattr(self, '_camera_timeline_base', {})),
            "camera_motion_keyframes": copy.deepcopy(self.camera_motion_keyframes),
            "camera_motion_by_frame": (
                {}
                if self.camera_motion_keyframes
                else copy.deepcopy(self.camera_motion_by_frame)
            ),
            "camera_motion_enabled": bool(
                self.camera_motion_enable_check.isChecked()
            ) if hasattr(self, "camera_motion_enable_check") else False,
            "camera_undo_stack": copy.deepcopy(self.camera_undo_stack),
            "camera_redo_stack": copy.deepcopy(self.camera_redo_stack),
            "camera_anchor_count": int(self.camera_anchor_count),
            "camera_anchor_names": list(self.camera_anchor_labels()),
            "camera_motion_model": self.camera_motion_model_name(),
            "camera_geometry_version": self.camera_geometry_version(),
            "camera_review_settings": copy.deepcopy(getattr(self, '_camera_review_settings', None)),
            "camera_geometry_reference_frame": self.camera_geometry_reference_frame(),
            "active_camera_anchor_index": int(self.active_camera_anchor_index),
            "selected_camera_anchor_index": self.selected_camera_anchor_index,
            "id_color_overrides": copy.deepcopy(self.id_color_overrides),
            "manual_id_color_overrides": copy.deepcopy(self.manual_id_color_overrides),
            "persistent_trail_ids": set(self.persistent_trail_ids),
            "active_manual_track_name": self.active_manual_track_name,
            "active_manual_frame": self.active_manual_frame,
            "selected_manual_keys": set(self.selected_manual_keys),
            "selected_manual_whole_track_names": set(self.selected_manual_whole_track_names),
            "selected_track_ids": set(self.selected_track_ids),
            "selected_uids": set(self.selected_uids),
            "active_track_id": self.active_track_id,
            "active_uid": self.active_uid,
            "selected_binding_segment_keys": set(getattr(self, "_selected_binding_segment_keys", set())),
        }

    def schedule_recovery_snapshot(self, reason: str = "idle") -> None:
        if not self._recovery_enabled or self._recovery_restoring or not hasattr(self, "recovery_store"):
            return
        self._recovery_generation += 1
        self._recovery_last_reason = str(reason)
        if str(reason) == "manual":
            self.flush_recovery_snapshot("manual")
            return
        if hasattr(self, "recovery_debounce_timer"):
            self.recovery_debounce_timer.start()

    def flush_recovery_snapshot(self, reason: str = "periodic") -> None:
        if not self._recovery_enabled or self._recovery_restoring or not hasattr(self, "recovery_store"):
            return
        # Capturing recovery copies live history and tables. Keep it out of
        # an edit, document load, or database save on the same large dataset.
        if self.annotation_commit_busy() or self.annotation_save_thread is not None or self._loading_depth:
            return
        generation = int(self._recovery_generation)
        if generation <= int(self._recovery_scheduled_generation):
            return
        if self.inference_process is not None and self.inference_process.state() != QProcess.ProcessState.NotRunning:
            return
        try:
            payload_reason = self._recovery_last_reason or str(reason)
            self.recovery_store.schedule_save(self.recovery_payload(payload_reason))
            self._recovery_scheduled_generation = generation
            self._recovery_snapshot_pending = True
        except Exception as exc:
            self.statusBar().showMessage(tr('Recovery snapshot skipped: {v0}', v0=(exc)), 5000)

    @staticmethod
    def recovery_snapshot_label(path: Path) -> str:
        target = Path(path)
        bout_id = ""
        reason = ""
        created_at = target.stat().st_mtime if target.exists() else time.time()
        if target.name.endswith(".manifest.json"):
            try:
                manifest = json.loads(target.read_text(encoding="utf-8"))
                bout_id = str(manifest.get("bout_id", "")).strip()
                reason = str(manifest.get("reason", "")).strip()
                created_at = float(manifest.get("created_at", created_at))
            except Exception:
                pass
        if not bout_id:
            bout_id = target.stem.replace("annotation_reviewer_", "").replace("_autosave", "")
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(created_at))
        version = "previous" if ".previous.manifest.json" in target.name else "latest"
        details = [bout_id or "untitled", timestamp, version]
        if reason:
            details.append(reason)
        return " — ".join(details)

    def offer_crash_recovery(self) -> None:
        if not self._recovery_enabled or not self._recovery_unclean_session:
            return
        snapshots = self.recovery_store.list_restore_snapshots()
        if not snapshots:
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Recover previous session"))
        dialog.setModal(True)
        dialog.resize(760, 180)
        layout = QVBoxLayout(dialog)
        message = QLabel(
            tr("A previous Annotation Reviewer session did not close normally. "
            "Choose a recovery snapshot to restore.")
        )
        message.setWordWrap(True)
        layout.addWidget(message)
        snapshot_combo = QComboBox(dialog)
        layout.addWidget(snapshot_combo)
        path_label = QLabel(dialog)
        path_label.setWordWrap(True)
        path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(path_label)

        button_row = QHBoxLayout()
        yes_button = QPushButton(tr("Yes"), dialog)
        delete_button = QPushButton(tr("Delete"), dialog)
        no_button = QPushButton(tr("No"), dialog)
        button_row.addStretch(1)
        button_row.addWidget(yes_button)
        button_row.addWidget(delete_button)
        button_row.addWidget(no_button)
        layout.addLayout(button_row)

        def selected_path() -> Path | None:
            data = snapshot_combo.currentData()
            return Path(str(data)) if data else None

        def update_path_label() -> None:
            path = selected_path()
            path_label.setText(tr(str(path) if path is not None else "No recovery snapshots remain."))

        def repopulate(preferred: Path | None = None) -> None:
            current = preferred or selected_path()
            available = self.recovery_store.list_restore_snapshots()
            snapshot_combo.blockSignals(True)
            snapshot_combo.clear()
            selected_index = 0
            for index, path in enumerate(available):
                snapshot_combo.addItem(self.recovery_snapshot_label(path), str(path))
                if current is not None and path == current:
                    selected_index = index
            if snapshot_combo.count():
                snapshot_combo.setCurrentIndex(min(selected_index, snapshot_combo.count() - 1))
            snapshot_combo.blockSignals(False)
            has_items = snapshot_combo.count() > 0
            yes_button.setEnabled(has_items)
            delete_button.setEnabled(has_items)
            update_path_label()

        def delete_selected() -> None:
            path = selected_path()
            if path is None:
                return
            try:
                self.recovery_store.delete_snapshot(path)
            except Exception as exc:
                QMessageBox.warning(dialog, tr("Delete recovery snapshot failed"), tr(str(exc)))
                return
            repopulate()

        snapshot_combo.currentIndexChanged.connect(update_path_label)
        delete_button.clicked.connect(delete_selected)
        yes_button.clicked.connect(dialog.accept)
        no_button.clicked.connect(dialog.reject)
        repopulate(snapshots[0])

        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        path = selected_path()
        if path is None:
            return
        try:
            payload = self.recovery_store.load(path)
        except Exception as exc:
            QMessageBox.warning(self, tr("Recovery snapshot unavailable"), tr(str(exc)))
            return
        if payload is not None:
            self.restore_recovery_payload(payload, discard_source=path)

    def restore_recovery_payload(
        self,
        payload: dict[str, Any],
        *,
        discard_source: Path | None = None,
    ) -> None:
        restored_session = payload.get("session")
        if not isinstance(restored_session, V5AnnotationSession):
            QMessageBox.warning(self, tr("Recovery failed"), tr("The snapshot does not contain a valid annotation session."))
            return
        self.begin_loading("Restoring recovery snapshot...",prominent=True)
        self._recovery_restoring = True
        restored_ok = False
        try:
            self.reset_loaded_bout_state(refresh_ui=False)
            video_path = restored_session.video_path
            if video_path is not None and Path(video_path).exists():
                self.load_video(Path(video_path), refresh=False, auto_open_csv=False)
            self.session = restored_session
            self.session.invalidate_incremental_save()
            if not hasattr(self.session, "_saved_project_state"):
                self.session._recovered_without_saved_state = True
            continuous = payload.get('continuous_edit_state')
            if isinstance(continuous, dict):
                continuous = copy.deepcopy(continuous)
                for name in _CONTINUOUS_RECOVERY_FIELDS:
                    if name in continuous:
                        setattr(self, name, continuous[name])
                if 'enabled' in continuous:
                    self.set_widget_value_quietly(self.change_continuous_check, bool(continuous['enabled']))
                    self.change_next_frame_check.setEnabled(bool(continuous['enabled']))
            book = get_video_timeline(self.session.video_path)
            identities = payload.get('video_picture_identities')
            if book is not None and (identities or session_has_picture_refs(self.session)):
                if identities:
                    with book.lock:
                        book.identities.update({int(f): dict(ref) for f, ref in identities.items()})
                        book.active = False
                self.video_pts_future = book.future
                self.video_pts_future_generation = self.video_pts_generation
                self.video_pts_poll_timer.start()
            if not hasattr(self.session, "base_scale_calibration"):
                self.session.base_scale_calibration = normalize_calibration(
                    getattr(self.session, "base_scale_px_per_cm", math.nan)
                )
            if not hasattr(self.session, 'scale_calibration'):
                self.session.scale_calibration = normalize_calibration(
                    getattr(self.session, "scale_px_per_cm", math.nan)
                )
            self.scale_edit_active = False
            self.scale_edit_baseline = None
            self.scale_pending_bars = []
            self.scale_selected_point = None
            self.scale_text_user_dirty = False
            self.close_scale_segment_editor()
            self.current_frame = max(1, min(int(payload.get("current_frame", 1)), int(self.session.max_frame)))
            manual_path = str(payload.get("manual_track_path", "")).strip()
            self.manual_track_path = Path(manual_path) if manual_path else None
            self.manual_metadata = copy.deepcopy(payload.get("manual_metadata", {}))
            self.manual_bundle = copy.deepcopy(payload.get("manual_bundle"))
            self.manual_points_by_frame = copy.deepcopy(payload.get("manual_points_by_frame", {}))
            self.manual_match_df = payload.get("manual_match_df", pd.DataFrame()).copy(deep=True)
            self.manual_binding_model = ManualBindingModel.from_state(
                payload.get("manual_binding_model")
            )
            if not self.manual_binding_model.candidates.empty:
                self.manual_match_df = self.manual_binding_model.candidates.copy()
            self.manual_summary_df = payload.get("manual_summary_df", pd.DataFrame()).copy(deep=True)
            self.manual_match_preview_uids = set(payload.get("manual_match_preview_uids", set()))
            self.manual_match_preview_active = bool(payload.get("manual_match_preview_active", False))
            self.manual_match_enabled = bool(
                payload.get(
                    "manual_match_enabled",
                    not self.manual_match_df.empty,
                )
            )
            self._annotation_revision = int(payload.get("annotation_revision", 0))
            self._manual_match_source_revision = int(payload.get("manual_match_source_revision", -1))
            self.manual_match_overrides = copy.deepcopy(payload.get("manual_match_overrides", {}))
            self.consumed_source_preview_rows_by_frame = copy.deepcopy(
                payload.get("consumed_source_preview_rows_by_frame", {})
            )
            self.manual_undo_stack = copy.deepcopy(payload.get("manual_undo_stack", []))
            self.manual_redo_stack = copy.deepcopy(payload.get("manual_redo_stack", []))
            self.manual_history_entries = copy.deepcopy(payload.get("manual_history_entries", []))
            self.prior_history_entries = copy.deepcopy(
                payload.get("prior_history_entries", [])
            )
            self._history_sequence = int(payload.get("history_sequence", 0))
            self._camera_picture_refs = copy.deepcopy(payload.get('camera_picture_refs', {}))
            self._camera_timeline_base = copy.deepcopy(payload.get('camera_timeline_base', {}))
            self.camera_motion_keyframes = copy.deepcopy(payload.get("camera_motion_keyframes", {}))
            self.camera_motion_by_frame = copy.deepcopy(payload.get("camera_motion_by_frame", {}))
            self.invalidate_camera_motion_interpolator(invalidate_canvas=True)
            if hasattr(self, "camera_motion_enable_check"):
                self.set_widget_value_quietly(
                    self.camera_motion_enable_check,
                    bool(payload.get("camera_motion_enabled", False)),
                )
                self._camera_enable_committed_state = bool(
                    self.camera_motion_enable_check.isChecked()
                )
            self.camera_undo_stack = copy.deepcopy(payload.get("camera_undo_stack", []))
            self.camera_redo_stack = copy.deepcopy(payload.get("camera_redo_stack", []))
            self.camera_anchor_count = max(1, min(8, int(payload.get("camera_anchor_count", 1))))
            self.camera_anchor_names = list(payload.get("camera_anchor_names", []))
            self.camera_motion_model = payload.get("camera_motion_model", "auto")
            self._camera_geometry_version = payload.get('camera_geometry_version', INTEGER_CAMERA)
            self._camera_review_settings = copy.deepcopy(payload.get('camera_review_settings'))
            self._camera_geometry_reference_frame = payload.get('camera_geometry_reference_frame')
            self.active_camera_anchor_index = max(0, min(self.camera_anchor_count - 1, int(payload.get("active_camera_anchor_index", 0))))
            self.selected_camera_anchor_index = payload.get("selected_camera_anchor_index")
            self.id_color_overrides = copy.deepcopy(payload.get("id_color_overrides", {}))
            self.manual_id_color_overrides = copy.deepcopy(payload.get("manual_id_color_overrides", {}))
            self.restore_project_display_styles(keep_recovered_colors=True)
            self.persistent_trail_ids = set(payload.get("persistent_trail_ids", set()))
            self.active_manual_track_name = payload.get("active_manual_track_name")
            self.active_manual_frame = payload.get("active_manual_frame")
            self.selected_manual_keys = set(payload.get("selected_manual_keys", set()))
            self.selected_manual_whole_track_names = set(payload.get("selected_manual_whole_track_names", set()))
            self.selected_track_ids = set(payload.get("selected_track_ids", set()))
            self.selected_uids = set(payload.get("selected_uids", set()))
            self.active_track_id = payload.get("active_track_id")
            self.active_uid = payload.get("active_uid")
            self._selected_binding_segment_keys = set(payload.get("selected_binding_segment_keys", set()))
            self.session.rebuild_indexes()
            self.manual_binding_model.reconcile_working_state(
                self.session.working_df
            )
            self.manual_match_df = self.manual_binding_model.candidates.copy()
            self.rebuild_manual_match_preview_index()
            self.sync_manual_match_button_state()
            self.set_manual_metadata_controls(self.manual_metadata)
            alignment_controls = payload.get("manual_alignment_controls")
            if isinstance(alignment_controls, dict) and hasattr(self, "match_shift_spin"):
                restored_alignment = ManualAlignment(
                    frame_shift=int(safe_int(alignment_controls.get("frame_offset"), 0) or 0),
                    dx_px=float(safe_int(alignment_controls.get("x_offset"), 0) or 0),
                    dy_px=float(safe_int(alignment_controls.get("y_offset"), 0) or 0),
                    corrected_median_px=(
                        self.manual_bundle.alignment.corrected_median_px
                        if self.manual_bundle is not None
                        else math.nan
                    ),
                    matched_points=(
                        self.manual_bundle.alignment.matched_points
                        if self.manual_bundle is not None
                        else 0
                    ),
                )
                self.set_manual_alignment_controls(restored_alignment)
                self.store_manual_alignment_metadata(restored_alignment)
            self.sync_camera_motion_controls()
            self.update_camera_motion_table()
            self.update_info_events_table()
            self.update_manual_match_summary()
            self.update_manual_tables()
            self.update_marker_table()
            self.refresh_bounds()
            self.show_frame(self.current_frame, update_panels=True)
            self.update_history_table()
            self.update_file_panel()
            self.update_window_title()
            recovery_message = "Recovered the previous unclean session. Save the CSV to persist it."
            self.statusBar().showMessage(tr(recovery_message), 12000)
            restored_ok = True
        except Exception as exc:
            QMessageBox.critical(self, tr("Recovery failed"), tr(str(exc)))
        finally:
            self._recovery_restoring = False
            self.end_loading()
            if restored_ok and discard_source is not None:
                self.recovery_store.discard_selected_session(discard_source)
