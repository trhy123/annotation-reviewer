from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
from matching.manual_binding_model import ManualBindingModel
from matching.manual_binding_model import PERSISTED_MANUAL_IGNORE_COLUMN
from matching.manual_binding_model import PERSISTED_MANUAL_ONLY_COLUMN
from matching.manual_binding_model import decode_ignored_frame_ranges
from matching.manual_binding_model import encode_ignored_frame_ranges
from core.reviewer_core import EditCommand
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import dataframe_uid_delta
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
import math
import numpy as np
import pandas as pd
from matching.action_models import BindingActionItemResult, BindingActionResult, BindingFramePlan


class OperationsBindingMixin:
    def match_binding_request(self) -> tuple[int | None, str | None, list[int]]:
        override = getattr(self, "_binding_action_requests_override", None)
        if override:
            request = dict(override[0])
            return (
                safe_int(request.get("auto_track_id"), None),
                str(request.get("manual_track_name", "")).strip() or None,
                sorted(
                    {
                        int(value)
                        for value in request.get("frames", ())
                        if safe_int(value, None) is not None
                    }
                ),
            )
        requests = self.binding_action_requests_from_fields()
        if len(requests) != 1:
            return None, self.current_manual_binding_track_name() or None, []
        request = requests[0]
        return (
            safe_int(request.get("auto_track_id"), None),
            str(request.get("manual_track_name", "")).strip() or None,
            sorted(
                {
                    int(value)
                    for value in request.get("frames", ())
                    if safe_int(value, None) is not None
                }
            ),
        )

    def update_match_binding_action_state(self, *_args) -> None:
        if not hasattr(self, "bind_frame_btn"):
            return
        # Binding actions require the current Match snapshot. Allowing them
        # before Match can apply persisted/stale Candidate geometry from a
        # different alignment.
        requests = self.pending_binding_action_requests()
        states = [
            self.manual_binding_model.view_snapshot.state(
                str(request.get("manual_track_name", "")),
                int(frame),
            )
            for request in requests
            for frame in request.get("frames", ())
        ]
        states = [state for state in states if state is not None]
        if not states:
            _auto_id, track_name, frames = self.match_binding_request()
            states = [
                self.manual_binding_model.view_snapshot.state(
                    str(track_name),
                    int(frame),
                )
                for frame in frames
                if track_name
            ]
            states = [state for state in states if state is not None]
        self.ignore_manual_btn.setText(
            tr("Restore"
            if states and all(state.ignored for state in states)
            else "Ignore")
        )
        match_ready = bool(
            self.manual_bundle is not None
            and self.manual_match_enabled
            and self.manual_match_preview_active
        )
        for widget in (
            self.bind_frame_btn,
            self.reject_manual_btn,
            self.unbind_manual_btn,
            self.ignore_manual_btn,
        ):
            widget.setEnabled(match_ready)

    def toggle_manual_ignore_state(self) -> None:
        requests = self.pending_binding_action_requests()
        states = [
            self.manual_binding_model.view_snapshot.state(
                str(request.get("manual_track_name", "")),
                int(frame),
            )
            for request in requests
            for frame in request.get("frames", ())
        ]
        states = [state for state in states if state is not None]
        action = "restore" if states and all(state.ignored for state in states) else "ignore"
        self.update_manual_binding_state(action)

    def confirm_manual_binding_action(
        self,
        *,
        action_label: str,
        track_name: str,
        auto_id: int | None,
        keys: list[tuple[str, int]],
    ) -> bool:
        frames = sorted({int(frame) for _name, frame in keys})
        if not frames:
            return False
        frame_ranges = contiguous_ranges(frames)
        auto_frames = set(self.session.track_frames(int(auto_id), kept_only=False)) if auto_id is not None else set()
        full_auto = bool(auto_frames) and set(frames).issuperset(auto_frames)
        auto_text = display_track_id(auto_id) if auto_id is not None else "-"
        message = (
            f"Manual track: {track_name}\n"
            f"Auto ID: {auto_text}\n"
            f"Frames: {ranges_to_text(frame_ranges)} ({len(frames)} frame(s))\n"
            f"Includes full auto ID range: {'yes' if full_auto else 'no'}\n\n"
            f"Confirm {action_label}?"
        )
        return QMessageBox.question(self, tr("Confirm manual binding"), tr(message)) == QMessageBox.StandardButton.Yes

    @staticmethod
    def binding_delta_from_frames(
        before: pd.DataFrame,
        after: pd.DataFrame,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        return dataframe_uid_delta(before, after)

    @staticmethod
    def binding_delta_history_summary(
        before: pd.DataFrame,
        remove_uids: list[str],
        add_rows: list[dict[str, Any]],
    ) -> str:
        removed = pd.DataFrame()
        if remove_uids and "_review_uid" in before.columns:
            removed = before.loc[
                before["_review_uid"].astype(str).isin(
                    {str(value) for value in remove_uids}
                )
            ]
        added = pd.DataFrame(add_rows)
        frames: set[int] = set()
        track_ids: set[int] = set()
        for rows in (removed, added):
            if rows.empty:
                continue
            if "frame" in rows.columns:
                frames.update(
                    int(value)
                    for value in pd.to_numeric(
                        rows["frame"], errors="coerce"
                    ).dropna().round().astype(int).tolist()
                )
            if "track_id" in rows.columns:
                track_ids.update(
                    int(value)
                    for value in pd.to_numeric(
                        rows["track_id"], errors="coerce"
                    ).dropna().round().astype(int).tolist()
                )
        parts = [
            f"binding_delta: removed={len(remove_uids)}, added={len(add_rows)}"
        ]
        if track_ids:
            parts.append(
                "IDs=" + ", ".join(
                    display_track_id(value) for value in sorted(track_ids)
                )
            )
        if frames:
            parts.append(
                "frames=" + ranges_to_text(contiguous_ranges(sorted(frames)))
            )
        return "; ".join(parts)

    @staticmethod
    def binding_batch_history_fields(
        requests: list[dict[str, Any]],
    ) -> tuple[str, str]:
        """Format batch IDs and ranges in the same request order."""
        id_parts: list[str] = []
        frame_parts: list[str] = []
        manual_names: list[str] = []
        for request in requests:
            name = str(request.get("manual_track_name", "")).strip()
            if name and name not in manual_names:
                manual_names.append(name)
            auto_id = safe_int(request.get("auto_track_id"), None)
            id_parts.append(
                display_track_id(auto_id)
                if auto_id is not None
                else "manual-only"
            )
            frames = sorted(
                {
                    int(value)
                    for value in request.get("frames", ())
                    if safe_int(value, None) is not None
                }
            )
            frame_parts.append(
                ranges_to_text(contiguous_ranges(frames)) if frames else "-"
            )
        ids = f"{len(id_parts)} IDs: " + ", ".join(id_parts)
        if manual_names:
            ids += "; Manual: " + ", ".join(manual_names)
        return ids, "; ".join(frame_parts)

    def commit_binding_dataframe(
        self,
        before: pd.DataFrame,
        after: pd.DataFrame,
        *,
        note: str,
    ) -> bool:
        remove_uids, add_rows = self.binding_delta_from_frames(before, after)
        if not remove_uids and not add_rows:
            return False
        if not hasattr(self, "_pending_binding_delta_details"):
            self._pending_binding_delta_details = []
        self._pending_binding_delta_details.append(
            self.binding_delta_history_summary(
                before,
                remove_uids,
                add_rows,
            )
        )
        self.session.add_command(
            EditCommand(
                "binding_delta",
                {
                    "remove_uids": remove_uids,
                    "add_rows": add_rows,
                },
                note=note,
            )
        )
        self._annotation_revision += 1
        self._manual_match_source_revision = int(self._annotation_revision)
        if bool(getattr(self, "_binding_ui_refresh_deferred", False)):
            self._binding_ui_refresh_pending = True
            self._binding_ui_refresh_annotations_changed = True
            return True
        self.refresh_manual_binding_views(
            "manual-binding",
            annotations_changed=True,
        )
        return True

    def refresh_manual_binding_views(
        self,
        recovery_reason: str,
        *,
        annotations_changed: bool = False,
        force_reconcile: bool = False,
        schedule_recovery: bool = True,
    ) -> None:
        """Refresh binding-dependent views once after one or more model changes."""
        snapshot = self.manual_binding_model.view_snapshot
        if (
            force_reconcile
            or int(snapshot.candidate_revision)
            != int(self.manual_binding_model.candidate_revision)
            or int(snapshot.binding_revision)
            != int(self.manual_binding_model.binding_revision)
        ):
            self.manual_binding_model.reconcile_working_state(
                self.session.working_df
            )
        self.manual_match_df = self.manual_binding_model.candidates.copy(deep=False)
        self._binding_segments_cache.clear()
        if self.manual_match_preview_active:
            self.rebuild_manual_match_preview_index(active=True)
            self.rebuild_consumed_source_preview_index()
        self.invalidate_binding_overlay_caches(refresh=False)
        if annotations_changed:
            self.refresh_bounds()
            self.update_frame_table()
        self.update_manual_match_summary()
        # Binding actions do not change the manual source tracks. Rebuilding
        # their all-track summary on every Bind/Unbind is quadratic on long
        # bouts and needlessly stalls the UI. Refresh only Binding consumers.
        self.update_manual_frame_table()
        # A Binding action can change the per-frame segmentation without
        # changing the active track or frame.  Bypass the display signature
        # here so a stale compacted/manual-only row cannot survive the model
        # commit until the user switches tracks.
        self.update_slider_marks()
        self.update_selected_info()
        self.refresh_display()
        # refresh_display()/sidebar updates can touch the table through their
        # normal signature-gated path.  Make the authoritative rebuild the
        # final operation so a rollback or failed batch cannot leave a
        # compacted manual-only view visible until the track is switched.
        self._manual_binding_table_signature = None
        self.update_manual_binding_table(force_rebuild=True)
        if schedule_recovery:
            self.schedule_recovery_snapshot(str(recovery_reason))
        self.refresh_manual_binding_audit_dialog()
        self._binding_ui_refresh_pending = False
        self._binding_ui_refresh_annotations_changed = False

    def refresh_manual_binding_table_now(self) -> None:
        """Manually reconcile and redraw Binding consumers without rematching."""
        if self.manual_bundle is None:
            return
        active_name = str(self.active_manual_track_name or "").strip()
        selected_segment_keys = set(
            getattr(self, "_selected_binding_segment_keys", set())
        )
        self.begin_loading("Refreshing Binding table...")
        QApplication.processEvents()
        self._binding_refresh_generation += 1
        refresh_generation = int(self._binding_refresh_generation)
        previous_table_guard = bool(self._table_updating)
        previous_selection_guard = bool(self._binding_table_selection_active)
        self._table_updating = True
        self._binding_table_selection_active = True
        self._binding_selection_change_scheduled = False
        self._binding_context_generation += 1
        try:
            # Invalidate any local Match worker started from the pre-refresh
            # candidate snapshot.  Its eventual result must not overwrite the
            # reconciled table after this explicit refresh.
            self._manual_local_match_generation += 1
            self._manual_local_match_pending_names.clear()
            self._manual_local_match_pending_frames.clear()
            self.manual_binding_model.reconcile_working_state(
                self.session.working_df
            )
            self.manual_match_df = self.manual_binding_model.candidates.copy(
                deep=False
            )
            self._binding_segments_cache.clear()
            self._manual_binding_table_signature = None
            self._manual_binding_rows = []
            self._manual_binding_row_by_frame = {}
            if self.manual_match_preview_active:
                self.rebuild_manual_match_preview_index(active=True)
                self.rebuild_consumed_source_preview_index()
            self.invalidate_binding_overlay_caches(refresh=False)
            self.update_manual_match_summary()
            self.update_manual_frame_table()
            # The upper Manual-ID table is not a Binding consumer. Rebuilding
            # it here emitted a delayed row-selection signal which restored a
            # stale table immediately after the explicit refresh.
            self.active_manual_track_name = active_name
            self._selected_binding_segment_keys = selected_segment_keys
            if active_name:
                self.sync_finalize_track_combo(active_name)
            self.update_slider_marks()
            self.refresh_display()
            self._manual_binding_table_signature = None
            self.update_manual_binding_table(force_rebuild=True)
            self.refresh_manual_binding_audit_dialog()
            self.statusBar().showMessage(tr("Binding table refreshed."), 3000)
        finally:
            self._binding_table_selection_active = previous_selection_guard
            self._table_updating = previous_table_guard
            self.end_loading()
        QTimer.singleShot(
            0,
            lambda generation=refresh_generation, name=active_name, keys=selected_segment_keys: self.finish_manual_binding_table_refresh(
                generation,
                name,
                keys,
            ),
        )

    def finish_manual_binding_table_refresh(
        self,
        generation: int,
        active_name: str,
        selected_segment_keys: set[Any],
    ) -> None:
        """Rebuild once more after stale Qt selection events have drained."""
        if int(generation) != int(self._binding_refresh_generation):
            return
        previous_table_guard = bool(self._table_updating)
        previous_selection_guard = bool(self._binding_table_selection_active)
        self._table_updating = True
        self._binding_table_selection_active = True
        try:
            self.active_manual_track_name = str(active_name or "")
            self._selected_binding_segment_keys = set(selected_segment_keys)
            self._binding_segments_cache.clear()
            self._manual_binding_table_signature = None
            self.update_manual_binding_table(force_rebuild=True)
            self.manual_binding_table.viewport().update()
            self.manual_binding_table.repaint()
            self.update_slider_marks()
            self.refresh_manual_binding_audit_dialog()
            self.refresh_display()
        finally:
            self._binding_table_selection_active = previous_selection_guard
            self._table_updating = previous_table_guard

    def read_persisted_manual_ignored_frames(self) -> dict[str, set[int]]:
        df = self.session.working_df
        if df.empty or PERSISTED_MANUAL_IGNORE_COLUMN not in df.columns:
            return {}
        for value in df[PERSISTED_MANUAL_IGNORE_COLUMN].tolist():
            decoded = decode_ignored_frame_ranges(value)
            if decoded:
                return decoded
        return {}

    def read_persisted_manual_only_frames(self) -> dict[str, set[int]]:
        df = self.session.working_df
        if df.empty or PERSISTED_MANUAL_ONLY_COLUMN not in df.columns:
            return {}
        for value in df[PERSISTED_MANUAL_ONLY_COLUMN].tolist():
            decoded = decode_ignored_frame_ranges(value)
            if decoded:
                return decoded
        return {}

    def sync_persisted_manual_binding_state(self, *, frame: pd.DataFrame | None = None, persist_ranges: bool = True) -> None:
        """Project stable binding state onto the rows being saved or edited."""
        live = frame is None
        df = self.session.working_df if live else frame
        if live:
            self.session.invalidate_incremental_save()
        if df.empty:
            return
        persisted_ranges = (
            (
                PERSISTED_MANUAL_IGNORE_COLUMN,
                self.manual_binding_model.ignored_frames,
            ),
            (
                PERSISTED_MANUAL_ONLY_COLUMN,
                self.manual_binding_model.manual_only_frames,
            ),
        )
        for column, values in persisted_ranges if persist_ranges else ():
            if column not in df.columns:
                df[column] = pd.Series("", index=df.index, dtype=object)
            else:
                df[column] = df[column].astype(object)
                df.loc[:, column] = ""
            payload = encode_ignored_frame_ranges(values)
            if payload:
                df.at[df.index[0], column] = payload
        self._persisted_manual_ignored_frames = {
            name: set(frames)
            for name, frames in self.manual_binding_model.ignored_frames.items()
        }
        self._persisted_manual_only_frames = {
            name: set(frames)
            for name, frames in self.manual_binding_model.manual_only_frames.items()
        }
        if "_bind_derived" not in df.columns:
            if live:
                self.session.working_df = df
            return
        derived = df["_bind_derived"].fillna(False).astype(bool)
        if not bool(derived.any()):
            if live:
                self.session.working_df = df
            return
        defaults: dict[str, Any] = {
            "manual_binding_state": "",
            "manual_binding_finalized": 0,
            "manual_binding_manual_only": 0,
            "manual_binding_position_source": "",
            "manual_binding_source_track_id": np.nan,
            "manual_track_name": "",
            "manual_match_status": "",
        }
        for column, default in defaults.items():
            if column not in df.columns:
                df[column] = default
            elif not isinstance(default, str) and isinstance(df[column].dtype, pd.StringDtype):
                # Legacy blanks can be inferred as a string column in the save snapshot.
                df[column] = df[column].astype(object)

        internal_names = df["_bind_manual_track"].fillna("").astype(str)
        has_internal_name = derived & internal_names.str.strip().ne("")
        df.loc[derived, "manual_binding_state"] = "final"
        df.loc[derived, "manual_match_status"] = "matched_final"
        df.loc[has_internal_name, "manual_track_name"] = internal_names.loc[
            has_internal_name
        ]
        if "_bind_manual_only" in df.columns:
            df.loc[derived, "manual_binding_manual_only"] = (
                df.loc[derived, "_bind_manual_only"].fillna(False).astype(bool).astype(int)
            )
        if "_bind_source_track_id" in df.columns:
            df.loc[derived, "manual_binding_source_track_id"] = pd.to_numeric(
                df.loc[derived, "_bind_source_track_id"],
                errors="coerce",
            )

        transaction_sources = {
            transaction_id: str(transaction.position_source or "detected")
            for transaction_id, transaction in self.manual_binding_model.transactions.items()
        }
        if "_bind_transaction_id" in df.columns and transaction_sources:
            transaction_ids = df["_bind_transaction_id"].fillna("").astype(str)
            mapped_sources = transaction_ids.map(transaction_sources)
            has_mapped_source = derived & mapped_sources.notna()
            if bool(has_mapped_source.any()):
                df.loc[
                    has_mapped_source,
                    "manual_binding_position_source",
                ] = mapped_sources.loc[has_mapped_source].astype(str)
        blank_source = (
            derived
            & df["manual_binding_position_source"]
            .fillna("")
            .astype(str)
            .str.strip()
            .eq("")
        )
        manual_only = (
            pd.to_numeric(df["manual_binding_manual_only"], errors="coerce")
            .fillna(0)
            .astype(bool)
        )
        # Manual-only Final rows have no automatic source. Keeping this blank
        # prevents a reopened CSV from showing the Final ID as a matched ID.
        df.loc[derived & manual_only, "manual_binding_source_track_id"] = np.nan
        df.loc[blank_source & manual_only, "manual_binding_position_source"] = "manual"
        df.loc[blank_source & ~manual_only, "manual_binding_position_source"] = "detected"

        known_names = {
            str(name)
            for name in (
                set(self.manual_binding_model.final_id_by_manual)
                | {
                    transaction.manual_track_name
                    for transaction in self.manual_binding_model.transactions.values()
                }
                | set(self.manual_binding_model.finalized_tracks)
            )
            if str(name).strip()
        }
        if known_names:
            public_names = df["manual_track_name"].fillna("").astype(str)
            known_mask = derived & public_names.isin(known_names)
            finalized = public_names.isin(self.manual_binding_model.finalized_tracks)
            df.loc[known_mask, "manual_binding_finalized"] = (
                finalized.loc[known_mask].astype(int)
            )
        if live:
            self.session.working_df = df

    def retain_manual_selection_after_binding_action(
        self,
        track_name: str,
        frames: Iterable[int],
        *,
        remove_auto_ids: Iterable[int] = (),
    ) -> None:
        """Keep the manual rows selected without retaining obsolete auto candidates."""
        removed = {int(value) for value in remove_auto_ids}
        self.selected_track_ids.difference_update(removed)
        self._match_linked_auto_ids.difference_update(removed)
        self._match_linked_manual_names.clear()
        if self.active_track_id in removed:
            self.active_track_id = None
            self.active_uid = None
        self.selected_uids = self.selected_uids_for_frame(self.current_frame)
        rows = self.manual_track_rows(str(track_name))
        frame_set = {int(value) for value in frames}
        if not rows.empty and frame_set:
            aligned = pd.to_numeric(
                rows.get("manual_frame_aligned"), errors="coerce"
            ).round().astype("Int64")
            rows = rows.loc[aligned.isin(sorted(frame_set))]
        keys = {
            self.manual_point_key(row)
            for _, row in rows.iterrows()
        }
        if keys:
            self.selected_manual_keys = keys
            self.selected_manual_whole_track_names = set()
        self.active_manual_track_name = str(track_name)
        self.active_manual_frame = self.nearest_frame_value(
            frame_set,
            self.current_frame,
        )
        self.selection_indicator_prefer_manual = True

    def bind_selected_manual_to_active_auto(self) -> None:
        self._pending_binding_delta_details = []
        requests = self.pending_binding_action_requests()
        if requests:
            batch_mode = True
            if not self.confirm_binding_action_batch(
                "binding",
                requests,
            ):
                return
            self.begin_loading("Binding manual ranges...")
            QApplication.processEvents()
            selection_state = self.capture_edit_selection_state()
            batch_before = self.session.working_df.copy(deep=True)
            batch_model_before = self.manual_binding_model.to_state()
            batch_undo_size = len(self.manual_undo_stack)
            batch_succeeded: list[dict[str, Any]] = []
            batch_skipped: list[dict[str, Any]] = []
            batch_failed: list[tuple[dict[str, Any], str]] = []
            try:
                requests, planning_failures = self.prepare_binding_action_requests(
                    requests,
                    "bind",
                    batch_before,
                )
                batch_failed.extend(
                    (dict(item.request), str(item.reason))
                    for item in planning_failures
                )
                self._binding_batch_confirmed = batch_mode
                self._binding_ui_refresh_deferred = batch_mode
                self._binding_ui_refresh_pending = False
                if batch_mode:
                    self.push_manual_undo(
                        include_session_replay_state=True,
                        binding_only=True,
                    )
                    self._binding_batch_working_df = batch_before
                    self._binding_batch_has_result = False
                    self._binding_batch_notes = []
                    self._binding_batch_manual_rows_cache = {}
                    self._binding_batch_manual_points_cache = {}
                    self._binding_batch_manual_classes_cache = {}
                    self._binding_batch_auto_classes_cache = {}
                for request in requests:
                    revision_before = int(self.manual_binding_model.binding_revision)
                    request_model_before = self.manual_binding_model.to_state()
                    request_working_before = (
                        self._binding_batch_working_df.copy(deep=True)
                        if batch_mode
                        else pd.DataFrame()
                    )
                    try:
                        self._binding_action_requests_override = [dict(request)]
                        self._bind_selected_manual_to_active_auto_single()
                    except Exception as exc:
                        self.manual_binding_model = ManualBindingModel.from_state(
                            request_model_before
                        )
                        if batch_mode:
                            self._binding_batch_working_df = request_working_before
                        batch_failed.append((dict(request), str(exc)))
                        continue
                    if int(self.manual_binding_model.binding_revision) > revision_before:
                        batch_succeeded.append(dict(request))
                    else:
                        batch_skipped.append(dict(request))
                if batch_mode:
                    if not batch_succeeded:
                        self.manual_binding_model = ManualBindingModel.from_state(
                            batch_model_before
                        )
                        while len(self.manual_undo_stack) > batch_undo_size:
                            self.manual_undo_stack.pop()
                        self._binding_batch_working_df = batch_before
                    else:
                        batch_after = getattr(
                            self,
                            "_binding_batch_working_df",
                            batch_before,
                        )
                        self.manual_binding_model.build_view_snapshot(
                            batch_after,
                            scope_keys={
                                (
                                    str(request.get(
                                        "manual_track_name",
                                        "",
                                    )).strip(),
                                    int(frame),
                                )
                                for request in batch_succeeded
                                for frame in request.get("execution_frames", ())
                                if str(
                                    request.get("manual_track_name", "")
                                ).strip()
                                and safe_int(frame, None) is not None
                            },
                            copy_working=False,
                        )
                        self.commit_binding_dataframe(
                            batch_before,
                            batch_after,
                            note=(
                                f"Bind {len(batch_succeeded)} reviewed range(s): "
                                + "; ".join(
                                    getattr(self, "_binding_batch_notes", [])[:8]
                                )
                            ),
                        )
                        history_ids, history_frames = (
                            self.binding_batch_history_fields(batch_succeeded)
                        )
                        self.add_history_event(
                            "manual_bind",
                            f"Confirmed {len(batch_succeeded)} reviewed binding range(s).",
                            ids=history_ids,
                            frames=history_frames,
                        )
            except Exception as exc:
                if batch_mode:
                    self.manual_binding_model = ManualBindingModel.from_state(
                        batch_model_before
                    )
                    while len(self.manual_undo_stack) > batch_undo_size:
                        self.manual_undo_stack.pop()
                QMessageBox.critical(self, tr("Bind failed"), tr(str(exc)))
            finally:
                deferred = bool(getattr(self, "_binding_ui_refresh_deferred", False))
                self._binding_ui_refresh_deferred = False
                self._binding_batch_confirmed = False
                self._binding_action_requests_override = None
                self._binding_batch_working_df = None
                self._binding_batch_has_result = False
                self._binding_batch_notes = []
                self._binding_batch_manual_rows_cache = {}
                self._binding_batch_manual_points_cache = {}
                self._binding_batch_manual_classes_cache = {}
                self._binding_batch_auto_classes_cache = {}
                if deferred:
                    consumed_auto_ids = {
                        int(auto_id)
                        for request in batch_succeeded
                        for auto_id in [safe_int(request.get("auto_track_id"), None)]
                        if auto_id is not None
                    }
                    selection_state["track_ids"] = set(
                        selection_state.get("track_ids", set())
                    ) - consumed_auto_ids
                    if (
                        safe_int(selection_state.get("active_track_id"), None)
                        in consumed_auto_ids
                    ):
                        selection_state["active_track_id"] = None
                    self.restore_edit_selection_state(selection_state)
                    self.refresh_manual_binding_views(
                        "manual-binding-batch",
                        annotations_changed=bool(
                            getattr(
                                self,
                                "_binding_ui_refresh_annotations_changed",
                                False,
                            )
                        ),
                    )
                self.end_loading()
                result = BindingActionResult("bind")
                result.items.extend(
                    BindingActionItemResult(
                        request=item,
                        status="succeeded",
                        succeeded_frames=tuple(item.get("execution_frames", ())),
                        skipped_frames=tuple(sorted(item.get("policy_skips", {}))),
                        reason=(
                            "; ".join(sorted(set(item.get("policy_skips", {}).values())))
                            if item.get("policy_skips")
                            else ""
                        ),
                    )
                    for item in batch_succeeded
                )
                result.items.extend(
                    BindingActionItemResult(item, "skipped", "No state change")
                    for item in batch_skipped
                )
                result.items.extend(
                    BindingActionItemResult(item, "failed", reason)
                    for item, reason in batch_failed
                )
                self.show_binding_action_result(result)
                self._pending_binding_delta_details = []
            return
        self._bind_selected_manual_to_active_auto_single()
        self._pending_binding_delta_details = []

    def _bind_selected_manual_to_active_auto_single(self) -> None:
        if self.manual_bundle is None:
            return
        if self.manual_match_df.empty:
            QMessageBox.information(self, tr("Run match first"), tr("Preview match first, then bind one manual track to one automatic ID."))
            return
        override = getattr(self, "_binding_action_requests_override", None)
        request = dict(override[0]) if override else None
        involved_text = self.match_bind_ids_edit.text().strip() if hasattr(self, "match_bind_ids_edit") else ""
        if request is not None:
            requested_auto_id = safe_int(request.get("auto_track_id"), None)
            involved_auto = (
                [int(requested_auto_id)]
                if requested_auto_id is not None
                else []
            )
        else:
            involved_auto = sorted(
                self.parse_id_text(involved_text)
            )
        if len(involved_auto) > 1:
            QMessageBox.information(
                self,
                tr("Specify binding IDs"),
                (
                    tr("Involved ID may contain at most one automatic ID. "
                    "The manual track is selected by the Manual track list. "
                    "Leave the automatic ID out to use the "
                    "computed candidate or create Manual-only Final rows.")
                ),
            )
            return
        auto_id = int(involved_auto[0]) if involved_auto else None
        track_name = (
            str(request.get("manual_track_name", "")).strip()
            if request is not None
            else self.current_manual_binding_track_name()
        )
        if not track_name:
            QMessageBox.information(self, tr("No manual track"), tr("Select one manual track first."))
            return
        rows_cache = getattr(self, "_binding_batch_manual_rows_cache", {})
        classes_cache = getattr(
            self,
            "_binding_batch_manual_classes_cache",
            {},
        )
        auto_classes_cache = getattr(
            self,
            "_binding_batch_auto_classes_cache",
            {},
        )
        manual_rows = rows_cache.get(track_name)
        if manual_rows is None:
            manual_rows = self.manual_track_rows(track_name)
            if isinstance(rows_cache, dict):
                rows_cache[track_name] = manual_rows
        manual_classes = classes_cache.get(track_name)
        if manual_classes is None:
            manual_classes = {
                str(value).strip().lower()
                for value in manual_rows.get(
                    "class",
                    pd.Series(dtype=str),
                ).dropna().tolist()
                if str(value).strip()
            }
            if isinstance(classes_cache, dict):
                classes_cache[track_name] = manual_classes
        auto_classes = auto_classes_cache.get(auto_id)
        if auto_classes is None:
            auto_mask = (
                pd.to_numeric(
                    self.session.working_df.get("track_id"),
                    errors="coerce",
                ).eq(int(auto_id))
                if auto_id is not None
                else pd.Series(False, index=self.session.working_df.index)
            )
            auto_classes = {
                str(value).strip().lower()
                for value in self.session.working_df.loc[
                    auto_mask,
                    "class",
                ].dropna().tolist()
                if str(value).strip()
            }
            if isinstance(auto_classes_cache, dict):
                auto_classes_cache[auto_id] = auto_classes
        if auto_id is not None and manual_classes and auto_classes and manual_classes.isdisjoint(auto_classes):
            QMessageBox.warning(
                self,
                tr("Class mismatch"),
                tr('Cannot bind manual {v0} track {v1} to automatic {v2} ID {v3}.', v0=(', '.join(sorted(manual_classes))), v1=(track_name), v2=(', '.join(sorted(auto_classes))), v3=(display_track_id(auto_id))),
            )
            return
        keys = (
            [
                (track_name, int(frame))
                for frame in request.get(
                    "execution_frames",
                    request.get("frames", ()),
                )
                if safe_int(frame, None) is not None
            ]
            if request is not None
            else self.manual_binding_keys_from_range(track_name)
        )
        batch_working_df = getattr(self, "_binding_batch_working_df", None)
        authoritative_work = (
            batch_working_df
            if isinstance(batch_working_df, pd.DataFrame)
            else self.session.working_df
        )
        # Confirmed frames are immutable for the ordinary Bind command.  Use
        # actual Final rows rather than the retained view snapshot: during a
        # batch the snapshot is deliberately rebuilt only once at the end.
        requested_key_frames = {int(frame) for _name, frame in keys}
        confirmed_frames = self.manual_binding_model.confirmed_frames(
            authoritative_work,
            track_name,
            requested_key_frames,
        )
        rebind_frames = {
            int(frame)
            for frame in (
                request.get("rebind_frames", ()) if request is not None else ()
            )
            if safe_int(frame, None) is not None
        }
        keys = [
            (name, frame)
            for name, frame in keys
            if int(frame) not in confirmed_frames
            or int(frame) in rebind_frames
        ]
        if not keys:
            self.statusBar().showMessage(
                tr("Bind skipped: all requested frames are already Confirmed."),
                4000,
            )
            return
        if (
            not bool(getattr(self, "_binding_batch_confirmed", False))
            and not self.confirm_manual_binding_action(
                action_label="binding",
                track_name=track_name,
                auto_id=auto_id,
                keys=keys,
            )
        ):
            return
        started_loading = int(getattr(self, "_loading_depth", 0)) == 0
        if started_loading:
            self.begin_loading("Binding manual range...")
            QApplication.processEvents()
        frames = sorted({int(frame) for _name, frame in keys})
        replace_existing = bool(
            request is not None and request.get("replace_existing", False)
        )
        batch_active = isinstance(batch_working_df, pd.DataFrame)
        if not batch_active:
            self.push_manual_undo(
                include_session_replay_state=True,
                binding_only=True,
            )
            before_model = self.manual_undo_stack[-1][
                "manual_binding_model"
            ]
        else:
            before_model = self.manual_binding_model.to_state()
        try:
            before = (
                batch_working_df
                if batch_active
                else self.session.working_df.copy(deep=True)
            )
            points_cache = getattr(
                self,
                "_binding_batch_manual_points_cache",
                {},
            )
            planned_manual_points = (
                request.get("manual_points")
                if request is not None
                else None
            )
            manual_points = (
                {
                    int(frame): dict(point)
                    for frame, point in planned_manual_points.items()
                }
                if isinstance(planned_manual_points, dict)
                else points_cache.get(track_name)
            )
            if manual_points is None:
                manual_points = {}
                if not manual_rows.empty:
                    for _, point in manual_rows.iterrows():
                        point_frame = safe_int(
                            point.get("manual_frame_aligned"),
                            None,
                        )
                        if point_frame is None:
                            continue
                        manual_points[int(point_frame)] = {
                            "x": safe_float(point.get("x"), math.nan),
                            "y": safe_float(point.get("y"), math.nan),
                            "class": str(point.get("class", "") or ""),
                        }
                if isinstance(points_cache, dict):
                    points_cache[track_name] = manual_points
            manual_class = (
                next(iter(sorted(manual_classes))) if manual_classes else None
            )
            result = self.manual_binding_model.bind(
                before,
                track_name,
                frames,
                position_source=str(self.match_position_source_combo.currentData() or "detected"),
                transition_frames=int(self.match_transition_frames_spin.value()),
                source_track_id=auto_id,
                manual_points=manual_points,
                manual_class=manual_class,
                replace_existing=replace_existing,
                candidate_hints=(
                    dict(request.get("candidate_hints", {}))
                    if request is not None
                    else None
                ),
                atomic_candidate_frames=(
                    tuple(request.get("atomic_candidate_frames", ()))
                    if request is not None
                    else None
                ),
                force_manual_only_frames=(
                    tuple(request.get("force_manual_only_frames", ()))
                    if request is not None
                    else None
                ),
                copy_working=not (
                    batch_active
                    and bool(
                        getattr(self, "_binding_batch_has_result", False)
                    )
                ),
                rebuild_snapshot=not batch_active,
            )
            unexpected_skips = sorted(
                set(result.skipped_frames).intersection(frames)
            )
            if unexpected_skips:
                raise ValueError(
                    "Binding plan could not be applied atomically at frames "
                    + ranges_to_text(contiguous_ranges(unexpected_skips))
                )
            frame_text = ranges_to_text(result.transaction.frame_ranges)
            if batch_active:
                self._binding_batch_working_df = result.working_df
                self._binding_batch_has_result = True
                self._binding_batch_notes.append(
                    f"{track_name} -> {display_track_id(result.transaction.final_track_id)} "
                    f"over {frame_text}"
                )
            else:
                self.commit_binding_dataframe(
                    before,
                    result.working_df,
                    note=f"Bind {track_name} to Final ID {display_track_id(result.transaction.final_track_id)} over {frame_text}",
                )
            if not bool(getattr(self, "_binding_ui_refresh_deferred", False)):
                self.selected_track_ids = {int(result.transaction.final_track_id)}
                self.active_track_id = int(result.transaction.final_track_id)
                self.selected_manual_keys = set()
                self.selected_manual_whole_track_names = set()
                self.active_manual_track_name = track_name
                self.active_manual_frame = self.nearest_frame_value(
                    result.transaction.frames,
                    self.current_frame,
                )
                self.selected_uids = self.selected_uids_for_frame(self.current_frame)
                self.set_selection_id_edit_text(force=True)
                self.update_selected_info()
                self.refresh_display()
            if not batch_active:
                self.add_history_event(
                    "manual_bind",
                    (
                        f"Confirmed {track_name} as Final ID {display_track_id(result.transaction.final_track_id)} "
                        f"over {frame_text}; consumed={result.consumed_count}, "
                        f"manual-only={result.manual_only_count}"
                    ),
                    ids=", ".join(
                        value
                        for value in (
                            track_name,
                            display_track_id(auto_id) if auto_id is not None else "",
                            display_track_id(result.transaction.final_track_id),
                        )
                        if value
                    ),
                    frames=frame_text,
                )
        except Exception as exc:
            self.manual_binding_model = ManualBindingModel.from_state(before_model)
            if not batch_active and self.manual_undo_stack:
                self.manual_undo_stack.pop()
            if batch_active:
                raise
            QMessageBox.critical(self, tr("Bind failed"), tr(str(exc)))
        finally:
            if started_loading:
                self.end_loading()

    def _apply_prepared_binding_state_request(
        self,
        action: str,
        request: dict[str, Any],
        working_df: pd.DataFrame,
    ) -> tuple[pd.DataFrame, tuple[int, ...], tuple[int, ...]]:
        """Apply one frozen request without rebuilding any UI-facing snapshot."""
        track_name = str(request.get("manual_track_name", "")).strip()
        frames = tuple(
            sorted(
                {
                    int(value)
                    for value in request.get(
                        "execution_frames",
                        request.get("frames", ()),
                    )
                    if safe_int(value, None) is not None
                }
            )
        )
        if not track_name or not frames:
            return working_df, (), tuple(
                sorted(int(value) for value in request.get("policy_skips", {}))
            )

        plans = {
            int(plan.frame): plan
            for plan in request.get("frame_plan", ())
            if isinstance(plan, BindingFramePlan)
        }
        auto_id = safe_int(request.get("auto_track_id"), None)
        confirmed = self.manual_binding_model.confirmed_frames(
            working_df,
            track_name,
            frames,
        )
        candidate_frames = {
            int(frame)
            for frame in frames
            if int(frame) not in confirmed
            and (
                (
                    plans.get(int(frame)) is not None
                    and plans[int(frame)].candidate_auto_id is not None
                )
                or self._binding_candidate_hint_is_usable(
                    dict(request.get("candidate_hints", {})).get(int(frame))
                )
            )
        }
        frame_modes = {
            int(frame): str(mode or "").strip().lower()
            for frame, mode in dict(request.get("frame_modes", {})).items()
            if safe_int(frame, None) is not None
        }
        manual_points = {
            int(frame): dict(point)
            for frame, point in dict(request.get("manual_points", {})).items()
            if safe_int(frame, None) is not None and isinstance(point, dict)
        }
        # Unbind has an intentional second meaning for an unreviewed
        # Manual-only row: confirm that row as a Manual-only Final result.
        # Limit this to frames for which the frozen execution plan supplied
        # real/interpolated manual geometry; true GAP rows remain skipped.
        confirm_manual_only_frames = {
            int(frame)
            for frame in frames
            if int(frame) not in confirmed
            and frame_modes.get(int(frame)) == "manual_only"
            and int(frame) in manual_points
        }
        if action == "reject":
            applicable_frames = set(confirmed) | candidate_frames
        elif action == "unbind":
            applicable_frames = (
                set(confirmed)
                | candidate_frames
                | confirm_manual_only_frames
            )
        elif action == "ignore":
            applicable_frames = {
                int(frame)
                for frame in frames
                if not bool(
                    plans.get(int(frame)) is not None
                    and plans[int(frame)].ignored
                )
            }
        elif action == "restore":
            applicable_frames = {
                int(frame)
                for frame in frames
                if bool(
                    plans.get(int(frame)) is not None
                    and plans[int(frame)].ignored
                )
            }
        else:
            applicable_frames = set(frames)
        inapplicable_frames = set(frames) - applicable_frames
        confirmed = set(confirmed).intersection(applicable_frames)
        candidate_frames = sorted(candidate_frames.intersection(applicable_frames))
        confirm_manual_only_frames = set(
            confirm_manual_only_frames
        ).intersection(applicable_frames)
        result_working = working_df
        revision_before = (
            int(self.manual_binding_model.binding_revision),
            int(self.manual_binding_model.candidate_revision),
        )

        if action == "reject":
            if confirmed:
                result_working = self.manual_binding_model.unbind(
                    result_working,
                    track_name,
                    confirmed,
                    rebuild_snapshot=False,
                    restore_candidate=False,
                    copy_working=False,
                ).working_df
            if candidate_frames:
                self.manual_binding_model.reject(
                    track_name,
                    candidate_frames,
                    auto_track_id=auto_id,
                )
        elif action == "unbind":
            if confirmed:
                result_working = self.manual_binding_model.unbind(
                    result_working,
                    track_name,
                    confirmed,
                    rebuild_snapshot=False,
                    restore_candidate=True,
                    copy_working=False,
                ).working_df
            if candidate_frames:
                # Clear the automatic Candidate first, then create one
                # continuous Manual-only result wherever the frozen plan has
                # real or interpolated manual geometry.  True GAP frames with
                # no reliable geometry remain blank.
                result_working = self.manual_binding_model.unbind(
                    result_working,
                    track_name,
                    candidate_frames,
                    rebuild_snapshot=False,
                    restore_candidate=False,
                    copy_working=False,
                ).working_df
                blank_frames = set(candidate_frames) - set(manual_points)
                if blank_frames:
                    manual_only = self.manual_binding_model.manual_only_frames.get(
                        track_name
                    )
                    if manual_only is not None:
                        manual_only.difference_update(blank_frames)
                        if not manual_only:
                            self.manual_binding_model.manual_only_frames.pop(
                                track_name, None
                            )
            manual_confirmation_frames = sorted(
                (set(candidate_frames) & set(manual_points))
                | confirm_manual_only_frames
            )
            if manual_confirmation_frames:
                selected_manual_points = {
                    int(frame): dict(manual_points[int(frame)])
                    for frame in manual_confirmation_frames
                }
                manual_classes = {
                    str(point.get("class", "")).strip().lower()
                    for point in selected_manual_points.values()
                    if str(point.get("class", "")).strip()
                }
                manual_result = self.manual_binding_model.bind(
                    result_working,
                    track_name,
                    manual_confirmation_frames,
                    position_source="manual",
                    transition_frames=int(
                        self.match_transition_frames_spin.value()
                    ),
                    source_track_id=None,
                    manual_points=selected_manual_points,
                    manual_class=(
                        next(iter(sorted(manual_classes)))
                        if manual_classes
                        else None
                    ),
                    replace_existing=False,
                    candidate_hints=None,
                    force_manual_only_frames=manual_confirmation_frames,
                    copy_working=False,
                    rebuild_snapshot=False,
                )
                result_working = manual_result.working_df
        elif action == "ignore":
            if applicable_frames:
                self.manual_binding_model.ignore(track_name, applicable_frames)
        elif action == "restore":
            if applicable_frames:
                self.manual_binding_model.restore_ignored(
                    track_name, applicable_frames
                )
        else:
            raise ValueError(f"Unsupported binding action: {action}")

        revision_after = (
            int(self.manual_binding_model.binding_revision),
            int(self.manual_binding_model.candidate_revision),
        )
        changed = revision_after != revision_before
        succeeded = tuple(sorted(applicable_frames)) if changed else ()
        skipped = tuple(
            sorted(
                set(int(value) for value in request.get("policy_skips", {}))
                | inapplicable_frames
                | (set(applicable_frames) if not changed else set())
            )
        )
        return result_working, tuple(succeeded), skipped

    def update_manual_binding_state(self, action: str) -> None:
        self._pending_binding_delta_details = []
        requests = self.pending_binding_action_requests()
        if requests:
            action_label = {
                "reject": "rejection",
                "unbind": "unbinding",
                "ignore": "ignoring",
                "restore": "restoring",
            }.get(action, action)
            if not self.confirm_binding_action_batch(
                action_label,
                requests,
            ):
                return
            self.begin_loading(f"Applying {action_label}...")
            QApplication.processEvents()
            selection_state = self.capture_edit_selection_state()
            batch_succeeded: list[dict[str, Any]] = []
            action_result = BindingActionResult(action)
            batch_before = self.session.working_df.copy(deep=True)
            batch_working = batch_before.copy(deep=True)
            batch_model_before = self.manual_binding_model.to_state()
            batch_undo_size = len(self.manual_undo_stack)
            try:
                requests, planning_failures = self.prepare_binding_action_requests(
                    requests,
                    action,
                    batch_before,
                )
                action_result.items.extend(planning_failures)
                self._binding_batch_confirmed = True
                self._binding_ui_refresh_deferred = True
                self._binding_history_deferred = True
                self._binding_ui_refresh_pending = False
                self.push_manual_undo(
                    include_session_replay_state=True,
                    binding_only=True,
                )
                for request in requests:
                    request_model_before = self.manual_binding_model.to_state()
                    request_working_before = batch_working.copy(deep=True)
                    try:
                        batch_working, succeeded_frames, skipped_frames = (
                            self._apply_prepared_binding_state_request(
                                action,
                                request,
                                batch_working,
                            )
                        )
                    except Exception as exc:
                        self.manual_binding_model = ManualBindingModel.from_state(
                            request_model_before
                        )
                        batch_working = request_working_before
                        action_result.items.append(
                            BindingActionItemResult(
                                dict(request),
                                "failed",
                                str(exc),
                            )
                        )
                        continue
                    status = "succeeded" if succeeded_frames else "skipped"
                    reason = "" if succeeded_frames else "No applicable state change"
                    policy_reasons = sorted(
                        set(str(value) for value in request.get("policy_skips", {}).values())
                    )
                    if policy_reasons:
                        reason = "; ".join(policy_reasons)
                    action_result.items.append(
                        BindingActionItemResult(
                            dict(request),
                            status,
                            reason,
                            tuple(succeeded_frames),
                            tuple(skipped_frames),
                        )
                    )
                    if succeeded_frames:
                        batch_succeeded.append(dict(request))
                if not batch_succeeded:
                    self.manual_binding_model = ManualBindingModel.from_state(
                        batch_model_before
                    )
                    while len(self.manual_undo_stack) > batch_undo_size:
                        self.manual_undo_stack.pop()
                else:
                    scope_keys = {
                        (
                            str(request.get("manual_track_name", "")).strip(),
                            int(frame),
                        )
                        for request in batch_succeeded
                        for frame in request.get(
                            "execution_frames",
                            request.get("frames", ()),
                        )
                        if str(request.get("manual_track_name", "")).strip()
                        and safe_int(frame, None) is not None
                    }
                    self.manual_binding_model.build_view_snapshot(
                        batch_working,
                        scope_keys=scope_keys,
                        copy_working=False,
                    )
                    self.manual_match_df = self.manual_binding_model.candidates.copy(
                        deep=False
                    )
                    self.commit_binding_dataframe(
                        batch_before,
                        batch_working,
                        note=(
                            f"Apply {action_label} to "
                            f"{len(batch_succeeded)} reviewed range(s)"
                        ),
                    )
                    event_op = {
                        "reject": "manual_reject",
                        "unbind": "manual_unbind",
                        "ignore": "manual_ignore",
                        "restore": "manual_restore",
                    }[action]
                    history_ids, history_frames = (
                        self.binding_batch_history_fields(batch_succeeded)
                    )
                    self.add_history_event(
                        event_op,
                        f"Applied {action_label} to {len(batch_succeeded)} reviewed range(s).",
                        ids=history_ids,
                        frames=history_frames,
                    )
                    self.session.dirty = True
                    self.update_window_title()
                    self.update_file_panel()
            except Exception as exc:
                self.manual_binding_model = ManualBindingModel.from_state(
                    batch_model_before
                )
                batch_succeeded.clear()
                while len(self.manual_undo_stack) > batch_undo_size:
                    self.manual_undo_stack.pop()
                action_result.items.append(
                    BindingActionItemResult({}, "failed", str(exc))
                )
            finally:
                self._binding_ui_refresh_deferred = False
                self._binding_history_deferred = False
                self._binding_batch_confirmed = False
                self._binding_action_requests_override = None
                if batch_succeeded:
                    removed_auto_ids = {
                        int(auto_id)
                        for request in batch_succeeded
                        for auto_id in [safe_int(request.get("auto_track_id"), None)]
                        if auto_id is not None
                    }
                    selection_state["track_ids"] = set(
                        selection_state.get("track_ids", set())
                    ) - removed_auto_ids
                    if safe_int(selection_state.get("active_track_id"), None) in removed_auto_ids:
                        selection_state["active_track_id"] = None
                    self.restore_edit_selection_state(selection_state)
                    self.refresh_manual_binding_views(
                        f"manual-{action}-batch",
                        annotations_changed=bool(
                            getattr(
                                self,
                                "_binding_ui_refresh_annotations_changed",
                                False,
                            )
                        ),
                    )
                else:
                    # Every failed/skipped request has restored the model, but
                    # the table, audit and preview indexes may still describe
                    # an intermediate request.  Reconcile and republish one
                    # authoritative snapshot even when no DataFrame change was
                    # committed.
                    self.restore_edit_selection_state(selection_state)
                    self.refresh_manual_binding_views(
                        f"manual-{action}-rollback",
                        force_reconcile=True,
                        schedule_recovery=False,
                    )
                self.end_loading()
                self.show_binding_action_result(action_result)
                self._pending_binding_delta_details = []
            return
        self._update_manual_binding_state_single(action)
        self._pending_binding_delta_details = []

    def _update_manual_binding_state_single(self, action: str) -> None:
        if action not in {"reject", "unbind", "ignore", "restore"}:
            raise ValueError(f"Unsupported binding action: {action}")
        if self.manual_match_df.empty:
            QMessageBox.information(self, tr("Run match first"), tr("Preview match first, then edit binding overrides."))
            return
        override = getattr(self, "_binding_action_requests_override", None)
        request = dict(override[0]) if override else None
        involved_text = self.match_bind_ids_edit.text().strip() if hasattr(self, "match_bind_ids_edit") else ""
        track_name = (
            str(request.get("manual_track_name", "")).strip()
            if request is not None
            else self.current_manual_binding_track_name()
        )
        if not track_name:
            QMessageBox.information(self, tr("No manual track"), tr("Select one manual track first."))
            return
        keys = (
            [
                (track_name, int(frame))
                for frame in request.get("frames", ())
                if safe_int(frame, None) is not None
            ]
            if request is not None
            else self.manual_binding_keys_from_range(track_name)
        )
        if not keys:
            if request is not None:
                return
            QMessageBox.information(self, tr("No manual point"), tr("Select one row in Manual traj first."))
            return
        label = {
            "reject": "rejecting",
            "unbind": "unbinding",
            "ignore": "ignoring",
            "restore": "restoring",
        }[action]
        selected_auto_id = (
            safe_int(request.get("auto_track_id"), None)
            if request is not None
            else self.current_auto_binding_track_id()
        )
        if (
            not bool(getattr(self, "_binding_batch_confirmed", False))
            and not self.confirm_manual_binding_action(
                action_label=label,
                track_name=track_name,
                auto_id=selected_auto_id,
                keys=keys,
            )
        ):
            return
        started_loading = int(getattr(self, "_loading_depth", 0)) == 0
        if started_loading:
            self.begin_loading(f"Applying {label}...")
            QApplication.processEvents()
        history_deferred = bool(getattr(self, "_binding_history_deferred", False))
        if not history_deferred:
            self.push_manual_undo(
                include_session_replay_state=True,
                binding_only=True,
            )
            before_model = self.manual_undo_stack[-1][
                "manual_binding_model"
            ]
        else:
            before_model = self.manual_binding_model.to_state()
        related_auto_ids = {
            int(value)
            for value in pd.to_numeric(
                self.manual_match_df.loc[
                    self.manual_match_df["manual_track_name"].astype(str).eq(track_name)
                    & pd.to_numeric(self.manual_match_df["manual_frame_aligned"], errors="coerce").round().astype("Int64").isin([frame for _name, frame in keys]),
                    "detection_track_id",
                ],
                errors="coerce",
            ).dropna().round().astype(int).tolist()
        }
        frames = sorted({int(frame) for _name, frame in keys})
        frame_text = ranges_to_text(contiguous_ranges(frames))
        try:
            if action == "reject":
                before = self.session.working_df.copy(deep=True)
                confirmed_frames = self.manual_binding_model.confirmed_frames(
                    before,
                    track_name,
                    frames,
                )
                candidate_frames = sorted(set(frames) - confirmed_frames)
                result_working = before
                if confirmed_frames:
                    # Rejecting a Confirmed result removes the Final rows and
                    # deliberately leaves the range unreviewed Manual-only.
                    result_working = self.manual_binding_model.unbind(
                        result_working,
                        track_name,
                        confirmed_frames,
                        rebuild_snapshot=False,
                        restore_candidate=False,
                        copy_working=False,
                    ).working_df
                if candidate_frames:
                    self.manual_binding_model.reject(
                        track_name,
                        candidate_frames,
                        auto_track_id=selected_auto_id,
                    )
                self.manual_binding_model.build_view_snapshot(
                    result_working,
                    scope_keys={
                        (track_name, int(frame)) for frame in frames
                    },
                    copy_working=False,
                )
                self.manual_match_df = self.manual_binding_model.candidates.copy()
                committed = False
                if confirmed_frames:
                    committed = self.commit_binding_dataframe(
                        before,
                        result_working,
                        note=(
                            f"Reject Confirmed binding for {track_name} "
                            f"over {ranges_to_text(contiguous_ranges(confirmed_frames))}"
                        ),
                    )
                self.retain_manual_selection_after_binding_action(
                    track_name,
                    frames,
                    remove_auto_ids=related_auto_ids,
                )
                if bool(getattr(self, "_binding_ui_refresh_deferred", False)):
                    self._binding_ui_refresh_pending = True
                elif not committed:
                    self.refresh_manual_binding_views("manual-reject")
            elif action == "unbind":
                before = self.session.working_df.copy(deep=True)
                requested = set(frames)
                requested_ranges = contiguous_ranges(requested)

                def transaction_overlaps_requested(transaction) -> bool:
                    return any(
                        int(transaction_start) <= int(requested_end)
                        and int(requested_start) <= int(transaction_end)
                        for transaction_start, transaction_end in transaction.frame_ranges
                        for requested_start, requested_end in requested_ranges
                    )

                edited_transactions = [
                    transaction
                    for transaction in self.manual_binding_model.transactions.values()
                    if transaction.effective
                    and transaction.manual_track_name == track_name
                    and transaction_overlaps_requested(transaction)
                    and transaction.modified
                ]
                if edited_transactions:
                    confirm = QMessageBox.question(
                        self,
                        tr("Unbind edited Final rows?"),
                        (
                            tr('{v0} affected binding transaction(s) contain Final rows changed after binding.\nUnbinding restores the consumed source rows and removes those later Final-row edits in the selected range. Continue?', v0=(len(edited_transactions)))
                        ),
                    )
                    if confirm != QMessageBox.StandardButton.Yes:
                        if not history_deferred and self.manual_undo_stack:
                            self.manual_undo_stack.pop()
                        return
                confirmed_frames = self.manual_binding_model.confirmed_frames(
                    before,
                    track_name,
                    frames,
                )
                candidate_frames = sorted(requested - confirmed_frames)
                result_working = before
                if confirmed_frames:
                    # Cancelling a Confirmed detected result restores its
                    # source Candidate. Confirmed Manual-only rows return to
                    # unreviewed Manual-only because no source exists.
                    result_working = self.manual_binding_model.unbind(
                        result_working,
                        track_name,
                        confirmed_frames,
                        rebuild_snapshot=False,
                        restore_candidate=True,
                        copy_working=False,
                    ).working_df

                # Existing Candidate semantics are retained: Unbind dismisses
                # the automatic candidate and immediately confirms a
                # Manual-only Final result for the unconfirmed frames.
                manual_rows = self.manual_track_rows(track_name)
                manual_points: dict[int, dict[str, Any]] = {}
                manual_classes: set[str] = set()
                if not manual_rows.empty:
                    for _, point in manual_rows.iterrows():
                        point_frame = safe_int(
                            point.get("manual_frame_aligned"), None
                        )
                        if point_frame is None:
                            continue
                        point_class = str(point.get("class", "") or "").strip()
                        if point_class:
                            manual_classes.add(point_class.lower())
                        manual_points[int(point_frame)] = {
                            "x": safe_float(point.get("x"), math.nan),
                            "y": safe_float(point.get("y"), math.nan),
                            "class": point_class,
                        }
                if candidate_frames:
                    result_working = self.manual_binding_model.unbind(
                        result_working,
                        track_name,
                        candidate_frames,
                        rebuild_snapshot=False,
                        restore_candidate=False,
                        copy_working=False,
                    ).working_df
                    try:
                        manual_result = self.manual_binding_model.bind(
                            result_working,
                            track_name,
                            candidate_frames,
                            position_source="manual",
                            transition_frames=int(
                                self.match_transition_frames_spin.value()
                            ),
                            source_track_id=None,
                            manual_points=manual_points,
                            manual_class=(
                                next(iter(sorted(manual_classes)))
                                if manual_classes
                                else None
                            ),
                            replace_existing=False,
                            candidate_hints=None,
                            copy_working=False,
                            rebuild_snapshot=False,
                        )
                        result_working = manual_result.working_df
                    except ValueError as exc:
                        if "No bindable candidate or manual point" not in str(exc):
                            raise
                self.manual_binding_model.build_view_snapshot(
                    result_working,
                    scope_keys={
                        (track_name, int(frame)) for frame in frames
                    },
                    copy_working=False,
                )
                self.manual_match_df = self.manual_binding_model.candidates.copy()
                committed = self.commit_binding_dataframe(
                    before,
                    result_working,
                    note=f"Unbind {track_name} over {frame_text}",
                )
                self.retain_manual_selection_after_binding_action(
                    track_name,
                    frames,
                    remove_auto_ids=related_auto_ids,
                )
                if not bool(getattr(self, "_binding_ui_refresh_deferred", False)):
                    if not committed:
                        self.refresh_manual_binding_views("manual-unbind")
                    self.update_selected_info()
                    self.set_selection_id_edit_text(force=True)
                    self.refresh_display()
            elif action == "ignore":
                self.manual_binding_model.ignore(track_name, frames)
                self.manual_match_df = self.manual_binding_model.candidates.copy()
                self.retain_manual_selection_after_binding_action(
                    track_name,
                    frames,
                    remove_auto_ids=related_auto_ids,
                )
                if bool(getattr(self, "_binding_ui_refresh_deferred", False)):
                    self._binding_ui_refresh_pending = True
                else:
                    self.refresh_manual_binding_views("manual-ignore")
            else:
                self.manual_binding_model.restore_ignored(track_name, frames)
                self.manual_match_df = self.manual_binding_model.candidates.copy()
                self.retain_manual_selection_after_binding_action(
                    track_name,
                    frames,
                    remove_auto_ids=related_auto_ids,
                )
                if bool(getattr(self, "_binding_ui_refresh_deferred", False)):
                    self._binding_ui_refresh_pending = True
                else:
                    self.refresh_manual_binding_views("manual-restore")
            involved_ids = [track_name] + [display_track_id(value) for value in sorted(related_auto_ids)]
            if not history_deferred:
                self.add_history_event(
                    {
                        "reject": "manual_reject",
                        "unbind": "manual_unbind",
                        "ignore": "manual_ignore",
                        "restore": "manual_restore",
                    }[action],
                    f"{label.title()} {track_name} over {frame_text}",
                    ids=", ".join(involved_ids),
                    frames=frame_text,
                )
            self.session.dirty = True
            self.update_window_title()
            self.update_file_panel()
            if not bool(getattr(self, "_binding_ui_refresh_deferred", False)):
                self.schedule_recovery_snapshot(f"manual-{action}")
        except Exception as exc:
            self.manual_binding_model = ManualBindingModel.from_state(before_model)
            if not history_deferred and self.manual_undo_stack:
                self.manual_undo_stack.pop()
            if bool(getattr(self, "_binding_batch_confirmed", False)):
                raise
            QMessageBox.critical(self, tr("Binding update failed"), tr(str(exc)))
        finally:
            if started_loading:
                self.end_loading()
