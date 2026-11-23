from __future__ import annotations
from app.i18n import tr
from workers.annotation_edit import EditCancelled
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QHeaderView
from ui.widgets import QPushButton
from ui.widgets import QTableWidget
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from matching.manual_binding_model import ManualBindingModel
from dataclasses import replace
from pathlib import Path
from core.reviewer_core import EditCommand
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_int
from core.undo_archive import SESSION_FIELDS, STACKS
from core.boutlist_fields import is_verification_log_entry
from typing import Any
from media.video_timeline import get_video_timeline
import copy
import json
import pandas as pd
import re
import time
from ui.tables import TABLE_ROW_PAYLOAD_ROLE, PreserveForegroundDelegate, apply_table_item_alignment, schedule_configured_table_sort


class DataHistoryMixin:
    def _build_history_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 4, 4, 4)
        btn_row = QHBoxLayout()
        self.history_undo_btn = QPushButton(tr("Undo"))
        self.history_redo_btn = QPushButton(tr("Redo"))
        self.history_undo_btn.clicked.connect(self.undo)
        self.history_redo_btn.clicked.connect(self.redo)
        btn_row.addWidget(self.history_undo_btn)
        btn_row.addWidget(self.history_redo_btn)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)
        self.history_table = QTableWidget()
        self.history_table.setItemDelegate(PreserveForegroundDelegate(self.history_table))
        self.history_table.setColumnCount(6)
        self.history_table.setHorizontalHeaderLabels(["#", "Time", "Op", "IDs", "Frames", "Details"])
        self.history_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.history_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.history_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.history_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.history_table.horizontalHeader().setDefaultSectionSize(150)
        self.history_table.setWordWrap(True)
        self.history_table.setColumnWidth(0, 50)
        self.history_table.setColumnWidth(1, 150)
        self.history_table.setColumnWidth(2, 120)
        self.history_table.setColumnWidth(3, 120)
        self.history_table.setColumnWidth(4, 130)
        self.history_table.setColumnWidth(5, 560)
        self.history_table.cellClicked.connect(self.history_cell_clicked)
        self.history_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.history_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        layout.addWidget(self.history_table)
        return widget

    def command_history_ids(self, command: EditCommand) -> str:
        ids: list[int] = []
        for key in ["track_id", "target_id", "source_id", "new_id"]:
            value = safe_int(command.params.get(key), None)
            if value is not None:
                ids.append(int(value))
        for key in ["track_ids", "ids", "source_ids", "target_ids"]:
            values = command.params.get(key, []) or []
            if not isinstance(values, (list, tuple, set)):
                values = [values]
            for raw in values:
                value = safe_int(raw, None)
                if value is not None:
                    ids.append(int(value))
        for anchor in command.params.get("anchors", []) or []:
            value = safe_int(anchor.get("track_id") if isinstance(anchor, dict) else None, None)
            if value is not None:
                ids.append(int(value))
        for child in command.params.get("commands", []) or []:
            if not isinstance(child, dict):
                continue
            child_command = EditCommand(
                str(child.get("op", "")),
                dict(child.get("params", {}) or {}),
            )
            for text in self.command_history_ids(child_command).split(","):
                value = safe_int(text.strip(), None)
                if value is not None:
                    ids.append(int(value))
        unique = []
        for value in ids:
            if value not in unique:
                unique.append(value)
        return ", ".join(display_track_id(value) for value in unique)

    def command_history_frames(self, command: EditCommand) -> str:
        ranges = command.params.get("ranges")
        if ranges:
            try:
                text = ranges_to_text(ranges)
                return f"All frame ({text})" if command.params.get("_all_frames_scope") else text
            except Exception:
                return str(ranges)
        child_ranges: list[tuple[int, int]] = []
        for child in command.params.get("commands", []) or []:
            if not isinstance(child, dict):
                continue
            child_params = dict(child.get("params", {}) or {})
            for start, end in child_params.get("ranges", []) or []:
                a, b = sorted((int(start), int(end)))
                child_ranges.append((a, b))
        if child_ranges:
            merged: list[tuple[int, int]] = []
            for start, end in sorted(child_ranges):
                if merged and start <= merged[-1][1] + 1:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], end))
                else:
                    merged.append((start, end))
            text = ranges_to_text(merged)
            return f"All frame ({text})" if command.params.get("_all_frames_scope") else text
        frames: list[int] = []
        for key in ["frame", "capture_frame", "start_frame", "end_frame"]:
            value = safe_int(command.params.get(key), None)
            if value is not None:
                frames.append(int(value))
        for key in ["frames", "frame_ids"]:
            values = command.params.get(key, []) or []
            if not isinstance(values, (list, tuple, set)):
                values = [values]
            for raw in values:
                value = safe_int(raw, None)
                if value is not None:
                    frames.append(int(value))
        for anchor in command.params.get("anchors", []) or []:
            value = safe_int(anchor.get("frame") if isinstance(anchor, dict) else None, None)
            if value is not None:
                frames.append(int(value))
        if not frames:
            return ""
        frames = sorted(set(frames))
        return ranges_to_text(contiguous_ranges(frames))

    def add_history_event(self, op: str, details: str, ids: str = "", frames: str = "", *, kind: str | None = None) -> None:
        if not hasattr(self, "manual_history_entries"):
            self.manual_history_entries = []
        if str(op) in {
            "manual_bind",
            "manual_reject",
            "manual_unbind",
            "manual_ignore",
            "manual_restore",
        }:
            delta_details = list(
                getattr(self, "_pending_binding_delta_details", [])
            )
            if delta_details:
                details = f"{details} | " + " | ".join(delta_details)
            self._pending_binding_delta_details = []
        self._history_sequence = int(getattr(self, "_history_sequence", 0)) + 1
        self.manual_history_entries.append(
            {
                "seq": int(self._history_sequence),
                "time": time.strftime("%Y%m%d_%H%M%S"),
                "history_order": time.time_ns(),
                "op": str(op),
                "ids": str(ids or ""),
                "frames": str(frames or ""),
                "details": str(details),
                "kind": str(kind or ("camera" if str(op).lower().startswith("camera") else "manual")),
                "undone": False,
            }
        )
        if len(self.manual_history_entries) > 1000:
            self.manual_history_entries = self.manual_history_entries[-1000:]
        self._history_table_dirty = True
        if (
            hasattr(self, "tabs")
            and hasattr(self, "history_table")
            and self.tabs.currentWidget() is self.history_table.parentWidget()
        ):
            self.update_history_table()
        QTimer.singleShot(400, lambda: self.schedule_recovery_snapshot(f"history:{op}"))

    def mark_latest_history_state(self, kind: str, *, undone: bool) -> None:
        entries = getattr(self, "manual_history_entries", [])
        indices = range(len(entries) - 1, -1, -1) if undone else range(len(entries))
        for index in indices:
            entry = entries[index]
            if str(entry.get("kind", "manual")) != str(kind):
                continue
            if bool(entry.get("undone", False)) == bool(undone):
                continue
            entry["undone"] = bool(undone)
            break

    def clear_cross_file_undo_history(self) -> None:
        self.manual_undo_stack.clear()
        self.manual_redo_stack.clear()
        self.camera_undo_stack.clear()
        self.camera_redo_stack.clear()
        self.manual_history_entries.clear()
        self.prior_history_entries.clear()
        self._history_sequence = 0
        self.consumed_source_preview_rows_by_frame.clear()
        self._match_linked_auto_ids.clear()
        self._match_linked_manual_names.clear()
        self._annotation_revision += 1
        self._manual_match_source_revision = -1
        self.history_expanded_rows = set()
        if hasattr(self, "history_table"):
            self.update_history_table()

    def refresh_history_table(self) -> None:
        self.update_history_table()

    @staticmethod
    def edit_log_path_for_csv(annotation_path: Path) -> Path:
        return annotation_path.with_name(f"{annotation_path.stem}_edit_log.txt")

    def load_prior_history_from_log(self, annotation_path: Path, *, saved_entries=None) -> None:
        self.prior_history_entries = []
        from core.annotation_store import SQLITE_SUFFIXES, read_history
        if Path(annotation_path).suffix.lower() in SQLITE_SUFFIXES:
            entries = read_history(annotation_path) if saved_entries is None else saved_entries
            for entry in entries:
                entry = dict(entry)
                entry.update(readonly=True, source='prior', undone=bool(entry.get('undone', False)))
                self.prior_history_entries.append(entry)
            return
        log_path = self.edit_log_path_for_csv(annotation_path)
        if not log_path.is_file():
            return
        try:
            lines = log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line_number, line in enumerate(lines, 1):
            text = str(line).strip()
            if text.startswith("history_json="):
                try:
                    entry = json.loads(text.split("=", 1)[1])
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(entry, dict):
                    continue
                entry = dict(entry)
                entry["readonly"] = True
                entry["source"] = "prior"
                entry["undone"] = bool(entry.get("undone", False))
                self.prior_history_entries.append(entry)
                continue
            legacy = re.match(r"^\d+\.\s+(.*)$", text)
            if not legacy:
                continue
            details = legacy.group(1).strip()
            match = re.match(r"^(\d{8}_\d{6})\s+([^:]+):", details)
            self.prior_history_entries.append(
                {
                    "time": match.group(1) if match else "",
                    "op": match.group(2).strip() if match else "legacy",
                    "ids": "",
                    "frames": "",
                    "details": details,
                    "undone": False,
                    "readonly": True,
                    "source": "prior",
                    "seq": -int(line_number),
                }
            )

    @staticmethod
    def command_history_op_label(command: EditCommand) -> str:
        return "Scale calibration" if str(command.op) == "set_scale_calibration" else str(command.op)

    @staticmethod
    def command_history_details_text(command: EditCommand) -> str:
        if command.op == "set_info_events" and "_event_changes" in command.params:
            changes = command.params["_event_changes"]
            before,after = (", ".join(dict.fromkeys(event.get("name",event["type"])
                for event in changes[side])) for side in ("before","after"))
            if before and after and before != after:
                details = f"Event type: {before} → {after}"
            elif before and not after:
                details = f"Delete event: {before}"
            else:
                details = f"{'Update' if before else 'Set'} event: {after}"
            return f"{command.created_at} {details}"
        if str(command.op) == "set_scale_calibration":
            display = str(command.params.get("display", "") or "").strip()
            cal_type = str(command.params.get("scale_type", "") or "").strip()
            suffix = f" ({cal_type})" if cal_type else ""
            return f"{command.created_at} Scale calibration{suffix}: {display} px/cm".strip()
        if 'filter_query' in command.params or command.op in ('tracking_session', 'binding_delta'):
            return command.describe()
        # Human-readable history may outlive the reversible command. Keep
        # scalar settings and counts, without stringifying replay payloads.
        scalars = (str, int, float, bool, type(None))
        summary = {}
        for key, value in command.params.items():
            if key.startswith('_'):
                continue
            if isinstance(value, scalars):
                summary[key] = value
            elif key in ('box', 'values') and isinstance(value, dict):
                summary[key] = {name: field for name, field in value.items() if isinstance(field, scalars)}
            elif isinstance(value, (dict, list, tuple, set, pd.DataFrame, pd.Series)):
                summary[key] = f"{len(value)} item(s)"
        return replace(command, params=summary).describe()

    def history_entries_for_log(self) -> list[dict[str, Any]]:
        fields = ("time", "op", "ids", "frames", "details", "undone")
        entries = [{key: entry.get(key, "") for key in fields} for entry in self.prior_history_entries]
        commands = [(command, False) for command in self.session.commands]
        commands.extend((command, True) for command in reversed(self.session.redo_commands))
        for command, undone in commands:
            if command.params.get('_manual_history_owner'):
                continue
            if str(command.op) == "binding_delta":
                if not command.params.get("import_source_csv"):
                    continue
            entries.append(
                {
                    "time": str(command.created_at),
                    "op": self.command_history_op_label(command),
                    "ids": self.command_history_ids(command),
                    "frames": self.command_history_frames(command),
                    "details": self.command_history_details_text(command),
                    "undone": undone,
                }
            )
        for entry in self.manual_history_entries:
            entries.append({key: entry.get(key, "") for key in fields})
        verification = self.verification_keys()
        return [entry for entry in entries if not is_verification_log_entry(entry, verification)]

    def capture_saved_undo_state(self, *, copy_working=True):
        # The stack records and replay inputs are immutable after publication.
        stacks = {
            name: [
                {key: value for key, value in snapshot.items()
                 if key not in ('_manual_rows_cache', '_manual_rows_cache_key')}
                for snapshot, _entry in reversed(list(self.snapshot_history_steps(name)))
            ]
            for name in STACKS
        }
        if not (self.session.commands or self.session.redo_commands or any(stacks.values())):
            return None
        verification = self.verification_keys()
        return {
            **stacks,
            'base_df': self.session.base_df.copy(deep=False),
            'working_df': self.session.working_df.copy(deep=True) if copy_working else self.session.working_df,
            'session_fields': {name: copy.deepcopy(getattr(self.session, name)) for name in SESSION_FIELDS},
            'commands': list(self.session.commands),
            'redo_commands': list(self.session.redo_commands),
            'prior_count': sum(not is_verification_log_entry(entry, verification)
                               for entry in self.prior_history_entries),
            'history_sequence': self._history_sequence,
            'manual_history_entries': copy.deepcopy(self.manual_history_entries),
            'manual_state': (self.manual_state_snapshot(include_session_df=False)
                             if self.manual_bundle is not None or self.manual_undo_stack or self.manual_redo_stack else None),
            'camera_state': (self.camera_state_snapshot(include_session_df=False)
                             if self.camera_undo_stack or self.camera_redo_stack else None),
        }

    @staticmethod
    def restore_saved_undo_data(session, state, path: Path) -> None:
        from core.annotation_import import tag_loaded_sources

        session.base_df = state['base_df']
        session.working_df = state['working_df']
        session.commands = state['commands']
        session.redo_commands = state['redo_commands']
        for name, value in state['session_fields'].items():
            setattr(session, name, value)
        tag_loaded_sources(session, path)
        session.rebuild_indexes()
        session._source_provenance_needs_upgrade = False

    def restore_saved_undo_state(self, state, path: Path, *, points=None, data_prepared=False) -> None:
        if not data_prepared:
            self.restore_saved_undo_data(self.session, state, path)
        self.prior_history_entries = self.prior_history_entries[:state['prior_count']]
        self.manual_history_entries = state['manual_history_entries']
        self._history_sequence = state['history_sequence']
        for name in STACKS:
            setattr(self, name, state[name])
        if (manual := state['manual_state']) is not None:
            self.restore_manual_state(manual)
            if self.manual_bundle is not None:
                self.manual_track_path = self.manual_bundle.source_path
                if '_manual_bundle_metadata_key' not in manual:
                    self._manual_bundle_metadata_key = self.manual_metadata_key(self.manual_metadata)
        if (camera := state['camera_state']) is not None:
            self.restore_camera_state(camera, from_file=True)
        if points is not None:
            from app.config import boutlist_values_equal
            current = self.current_marker_boutlist_fields()
            changed = {key for key in points
                       if not boutlist_values_equal(key, current.get(key), points[key])}
            fields = (
                ('set_window', {'start_frame': 'analysis_start_frame', 'end_frame': 'analysis_end_frame'}),
                ('set_capture', {'capture_frame': 'capture_frame'}),
                ('set_hive', {'x': 'nest_x_px', 'y': 'nest_y_px', 'frame': 'hive_reference_frame'}),
                ('set_scale_calibration', {'scale_calibration': 'scale_calibration', 'scale_px_per_cm': 'scale_px_per_cm'}),
            )
            for op, names in fields:
                if changed.intersection(names.values()):
                    self.session.add_command(EditCommand(
                        op, {name: points.get(key, current.get(key)) for name, key in names.items()}, note='Opened bout metadata',
                    ))
            extras = {key: points[key] for key in ('victim_id_at_capture', 'captor_id_at_capture', 'review_notes', 'bout_id', 'trial_id')
                      if key in changed}
            if extras:
                self.session.add_command(EditCommand('set_info_points', {'values': extras}, note='Opened bout metadata'))
        self.session._restored_undo_history = True

    def snapshot_history_steps(self, name):
        stack = getattr(self, name)
        if not stack:
            return
        kind, direction, _ = name.split('_')
        entries = {entry['seq']: entry for entry in self.manual_history_entries
                   if entry.get('kind', 'manual') == kind}
        active = {seq for seq, entry in entries.items() if not entry.get('undone')}
        for snapshot in reversed(stack):
            restored = entries.keys() & snapshot.get('active_history_seqs', set())
            changed = restored - active if direction == 'redo' else active - restored
            if not changed:
                break
            # A single snapshot can represent several changes. Its last log row
            # is the visible entry for the entire step.
            yield snapshot, entries[max(changed)]
            active = restored

    def update_history_table(self) -> None:
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            entries = lab.source.edits.undo_stack
            self.history_table.setRowCount(len(entries))
            for i,(token,before,after,label) in enumerate(entries):
                ids = sorted({int(r['track_id']) for rows in after.values() for r in rows})
                values = [str(i+1),'',label,','.join(map(str,ids)),
                          ranges_to_text(contiguous_ranges(sorted(after))),
                          'Raw cache' if token is None else 'Postprocess result only']
                for j,value in enumerate(values):
                    self.history_table.setItem(i,j,QTableWidgetItem(value))
            self.history_undo_btn.setEnabled(bool(entries))
            self.history_redo_btn.setEnabled(bool(lab.source.edits.redo_stack))
            return
        if not hasattr(self, "history_table"):
            return
        rows: list[dict[str, Any]] = []
        for entry in getattr(self, "prior_history_entries", []):
            row = dict(entry)
            row["readonly"] = True
            row["source"] = "prior"
            row.setdefault("seq", 0)
            row.setdefault("undone", False)
            rows.append(row)
        for command in self.session.commands:
            # Binding deltas are the internal dataframe replay payload behind a
            # user-facing manual_bind/unbind/reject event.  Their descriptions
            # can contain thousands of serialized rows and must not become a
            # second visible/undoable-looking History entry.
            if str(command.op) == "binding_delta" or command.params.get('_manual_history_owner'):
                continue
            rows.append(
                {
                    "time": str(command.created_at),
                    "op": self.command_history_op_label(command),
                    "ids": self.command_history_ids(command),
                    "frames": self.command_history_frames(command),
                    "details": self.command_history_details_text(command),
                    "undone": False,
                    "source": "command",
                    "seq": 0,
                    "history_order": command.history_order,
                }
            )
        available = {entry['seq'] for name in STACKS for _snapshot, entry in self.snapshot_history_steps(name)}
        for entry in getattr(self, "manual_history_entries", []):
            rows.append(
                {
                    "time": str(entry.get("time", "")),
                    "op": str(entry.get("op", "")),
                    "ids": str(entry.get("ids", "")),
                    "frames": str(entry.get("frames", "")),
                    "details": str(entry.get("details", "")),
                    "undone": bool(entry.get("undone", False)),
                    "readonly": entry.get("seq", 0) not in available,
                    "source": "event",
                    "seq": safe_int(entry.get("seq"), 0) or 0,
                    "history_order": entry.get("history_order", 0),
                }
            )
        for command in reversed(self.session.redo_commands):
            if str(command.op) == "binding_delta" or command.params.get('_manual_history_owner'):
                continue
            rows.append(
                {
                    "time": str(command.created_at),
                    "op": self.command_history_op_label(command),
                    "ids": self.command_history_ids(command),
                    "frames": self.command_history_frames(command),
                    "details": self.command_history_details_text(command),
                    "undone": True,
                    "source": "command",
                    "seq": 0,
                    "history_order": command.history_order,
                }
            )
        consolidated: list[dict[str, Any]] = []
        command_groups: dict[tuple[str, str, str, bool], dict[str, Any]] = {}
        for entry in rows:
            if entry.get("source") != "command":
                entry["_action_count"] = 1
                consolidated.append(entry)
                continue
            key = (str(entry.get("time", "")), str(entry.get("op", "")), str(entry.get("frames", "")), bool(entry.get("undone", False)))
            group = command_groups.get(key)
            if group is None:
                group = dict(entry)
                group["_id_parts"] = [part.strip() for part in str(entry.get("ids", "")).split(",") if part.strip()]
                group["_details"] = [str(entry.get("details", ""))]
                group["_action_count"] = 1
                command_groups[key] = group
                consolidated.append(group)
            else:
                group["_id_parts"].extend(part.strip() for part in str(entry.get("ids", "")).split(",") if part.strip())
                group["_details"].append(str(entry.get("details", "")))
                group["_action_count"] = int(group.get("_action_count", 1)) + 1
        for entry in consolidated:
            if "_id_parts" in entry:
                entry["ids"] = ", ".join(dict.fromkeys(entry.pop("_id_parts")))
                details = list(dict.fromkeys(entry.pop("_details")))
                entry["details"] = " | ".join(details)
        rows = consolidated
        rows.sort(key=lambda item: (str(item.get("time", "")), int(item.get("history_order", 0)),
                                    int(item.get("seq", 0))), reverse=True)
        for default_rank, entry in enumerate(rows):
            entry["_default_rank"] = int(default_rank)
        self._history_rows = [dict(entry) for entry in rows]
        self.history_expanded_rows = {row for row in self.history_expanded_rows if row < len(rows)}
        previous_blocked = self.history_table.blockSignals(True)
        self.history_table.setUpdatesEnabled(False)
        try:
            self.history_table.clearContents()
            self.history_table.setRowCount(len(rows))
            for row, entry in enumerate(rows):
                values = [
                    str(len(rows) - row),
                    str(entry.get("time", "")),
                    str(entry.get("op", "")),
                    str(entry.get("ids", "")),
                    str(entry.get("frames", "")),
                    str(entry.get("details", "")),
                ]
                undone = bool(entry.get("undone", False))
                readonly = bool(entry.get("readonly", False))
                for col, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(tr(value))
                    item.setData(TABLE_ROW_PAYLOAD_ROLE, dict(entry))
                    apply_table_item_alignment(item, self.history_table.horizontalHeaderItem(col).text() if self.history_table.horizontalHeaderItem(col) else "")
                    if readonly:
                        item.setForeground(QColor(145, 145, 145))
                    if undone:
                        font = item.font()
                        font.setStrikeOut(True)
                        item.setFont(font)
                    self.history_table.setItem(row, col, item)
                if row in self.history_expanded_rows:
                    self.history_table.resizeRowToContents(row)
                    self.history_table.setRowHeight(row, max(96, min(420, self.history_table.rowHeight(row))))
                else:
                    self.history_table.setRowHeight(row, 24)
            self.history_table.resizeColumnToContents(0)
            self.history_table.setColumnWidth(5, max(560, self.history_table.columnWidth(5)))
        finally:
            self.history_table.setUpdatesEnabled(True)
            self.history_table.blockSignals(previous_blocked)
        self.history_table.viewport().update()
        schedule_configured_table_sort(self.history_table)
        restore_callback = getattr(self.history_table, "_review_restore_widths_callback", None)
        if callable(restore_callback):
            QTimer.singleShot(0, restore_callback)
        self._history_table_dirty = False
        self.history_undo_btn.setEnabled(bool(self.session.commands) or any(
            entry['seq'] in available and not entry.get('undone') for entry in self.manual_history_entries))
        self.history_redo_btn.setEnabled(bool(self.session.redo_commands) or any(
            entry['seq'] in available and entry.get('undone') for entry in self.manual_history_entries))

    def history_cell_clicked(self, row: int, column: int) -> None:
        if column != 5:
            return
        if row in self.history_expanded_rows:
            self.history_expanded_rows.remove(row)
            self.history_table.setRowHeight(row, 24)
        else:
            self.history_expanded_rows.add(row)
            self.history_table.resizeRowToContents(row)
            self.history_table.setRowHeight(row, max(96, min(420, self.history_table.rowHeight(row))))

    def manual_state_snapshot(
        self,
        *,
        include_session_replay_state: bool = False,
        binding_only: bool = False,
        include_session_df: bool = True,
    ) -> dict[str, Any]:
        snapshot = {
            "_snapshot_scope": "binding" if binding_only else "manual",
            "active_history_seqs": {
                int(entry.get("seq", 0)) for entry in self.manual_history_entries
                if str(entry.get("kind", "manual")) == "manual" and not bool(entry.get("undone", False))
            },
            "manual_binding_model": self.manual_binding_model.to_state(),
            "manual_match_preview_uids": set(self.manual_match_preview_uids),
            "manual_match_preview_active": bool(self.manual_match_preview_active),
            "manual_match_enabled": bool(self.manual_match_enabled),
            "annotation_revision": int(self._annotation_revision),
            "manual_match_source_revision": int(self._manual_match_source_revision),
            "session_dirty": bool(self.session.dirty),
            "active_manual_track_name": self.active_manual_track_name,
            "active_manual_frame": self.active_manual_frame,
            "selected_manual_keys": set(self.selected_manual_keys),
            "selected_manual_whole_track_names": set(self.selected_manual_whole_track_names),
            "selected_binding_segment_keys": set(getattr(self, "_selected_binding_segment_keys", set())),
            "match_controls": {
                "video_reference": self.match_video_reference_edit.reference if hasattr(self, "match_video_reference_edit") else None,
                "trk_capture": (float(self.match_trk_capture_spin.value()) if self.match_trk_capture_spin.text().strip() else None) if hasattr(self, "match_trk_capture_spin") else None,
                "trk_first": int(self.match_trk_first_spin.value()) if hasattr(self, "match_trk_first_spin") else None,
                "trk_last": int(self.match_trk_last_spin.value()) if hasattr(self, "match_trk_last_spin") else None,
                "trk_fps": float(self.match_trk_fps_spin.value()) if hasattr(self, "match_trk_fps_spin") else None,
                "trk_reverse": bool(self.match_trk_reverse_check.isChecked()) if hasattr(self, "match_trk_reverse_check") else False,
                "shift": int(self.match_shift_spin.value()) if hasattr(self, "match_shift_spin") else 0,
                "dx": int(self.match_dx_spin.value()) if hasattr(self, "match_dx_spin") else 0,
                "dy": int(self.match_dy_spin.value()) if hasattr(self, "match_dy_spin") else 0,
                "bind_range": self.match_bind_range_edit.text() if hasattr(self, "match_bind_range_edit") else "",
                "bind_ids": self.match_bind_ids_edit.text() if hasattr(self, "match_bind_ids_edit") else "",
            },
        }
        if include_session_df:
            snapshot["session_working_df"] = self.session.working_df.copy(deep=True)
        if not binding_only:
            snapshot.update({
                "manual_bundle": copy.deepcopy(self.manual_bundle),
                "_manual_bundle_metadata_key": self._manual_bundle_metadata_key,
                "manual_points_by_frame": copy.deepcopy(
                    self.manual_points_by_frame
                ),
                "manual_match_df": self.manual_match_df.copy(deep=True),
                "manual_summary_df": self.manual_summary_df.copy(deep=True),
                "manual_match_overrides": copy.deepcopy(
                    self.manual_match_overrides
                ),
                "consumed_source_preview_rows_by_frame": copy.deepcopy(
                    self.consumed_source_preview_rows_by_frame
                ),
            })
            if include_session_df:
                snapshot["_manual_rows_cache_key"] = self._manual_rows_cache_key
                snapshot["_manual_rows_cache"] = self._manual_rows_cache.copy(deep=True)
        if include_session_replay_state:
            snapshot.update({
                # base_df and EditCommand instances are immutable replay inputs.
                # Sharing their storage prevents every Binding undo snapshot from
                # recursively copying all preceding dataframe deltas.
                "session_base_df": self.session.base_df.copy(deep=False),
                "session_commands": list(self.session.commands),
                "session_redo_commands": list(self.session.redo_commands),
                "session_original_columns": list(self.session.original_columns),
                "session_analysis_state": {
                    "working_analysis_start_frame": self.session.working_analysis_start_frame,
                    "working_analysis_end_frame": self.session.working_analysis_end_frame,
                    "working_capture_frame": self.session.working_capture_frame,
                    "working_hive_x_px": self.session.working_hive_x_px,
                    "working_hive_y_px": self.session.working_hive_y_px,
                },
            })
        book = get_video_timeline(self.session.video_path)
        if book is not None and not book.active:
            snapshot['_picture_session_commands'] = copy.deepcopy(self.session.commands)
        return snapshot

    def restore_manual_state(self, snapshot: dict[str, Any]) -> None:
        if hasattr(self,'filter_controller'):
            self.filter_controller.invalidate()
        active_history_seqs = {int(value) for value in snapshot.get("active_history_seqs", set())}
        for entry in self.manual_history_entries:
            if str(entry.get("kind", "manual")) == "manual":
                entry["undone"] = int(entry.get("seq", 0)) not in active_history_seqs
        if "manual_bundle" in snapshot:
            self.manual_bundle = copy.deepcopy(snapshot.get("manual_bundle"))
            self._manual_bundle_metadata_key = snapshot.get('_manual_bundle_metadata_key')
        if "manual_points_by_frame" in snapshot:
            self.manual_points_by_frame = copy.deepcopy(
                snapshot.get("manual_points_by_frame", {})
            )
        if "manual_match_df" in snapshot:
            self.manual_match_df = snapshot.get(
                "manual_match_df", pd.DataFrame()
            ).copy(deep=True)
        self.manual_binding_model = ManualBindingModel.from_state(
            snapshot.get("manual_binding_model")
        )
        if not self.manual_binding_model.candidates.empty:
            self.manual_match_df = self.manual_binding_model.candidates.copy()
        if "manual_summary_df" in snapshot:
            self.manual_summary_df = snapshot.get(
                "manual_summary_df", pd.DataFrame()
            ).copy(deep=True)
        self.manual_match_preview_uids = set(snapshot.get("manual_match_preview_uids", set()))
        self.manual_match_preview_active = bool(snapshot.get("manual_match_preview_active", bool(self.manual_match_preview_uids)))
        self.manual_match_enabled = bool(
            snapshot.get(
                "manual_match_enabled",
                not self.manual_match_df.empty,
            )
        )
        self._annotation_revision = int(snapshot.get("annotation_revision", self._annotation_revision))
        self._manual_match_source_revision = int(snapshot.get("manual_match_source_revision", -1))
        if "manual_match_overrides" in snapshot:
            self.manual_match_overrides = copy.deepcopy(
                snapshot.get("manual_match_overrides", {})
            )
        if "consumed_source_preview_rows_by_frame" in snapshot:
            self.consumed_source_preview_rows_by_frame = copy.deepcopy(
                snapshot.get("consumed_source_preview_rows_by_frame", {})
            )
        if "session_base_df" in snapshot:
            self.session.base_df = snapshot["session_base_df"].copy(deep=False)
            self.session.commands = list(snapshot.get("session_commands", []))
            self.session.redo_commands = list(
                snapshot.get("session_redo_commands", [])
            )
            self.session.original_columns = list(snapshot.get("session_original_columns", self.session.original_columns))
            analysis_state = snapshot.get("session_analysis_state", {})
            for name in (
                "working_analysis_start_frame", "working_analysis_end_frame", "working_capture_frame",
                "working_hive_x_px", "working_hive_y_px",
            ):
                if name in analysis_state:
                    setattr(self.session, name, analysis_state[name])
        if "session_working_df" in snapshot:
            self.session.working_df = snapshot["session_working_df"].copy(deep=True)
            self.session.invalidate_incremental_save()
            self.session.dirty = (bool(snapshot.get("session_dirty", self.session.dirty))
                                  or getattr(self.session, "_restored_undo_history", False))
            self.session.rebuild_indexes()
        self.manual_binding_model.reconcile_working_state(
            self.session.working_df
        )
        self.manual_match_df = self.manual_binding_model.candidates.copy()
        self.rebuild_manual_match_preview_index()
        self.rebuild_consumed_source_preview_index()
        self.active_manual_track_name = snapshot.get("active_manual_track_name")
        self.active_manual_frame = snapshot.get("active_manual_frame")
        self.selected_manual_keys = set(snapshot.get("selected_manual_keys", set()))
        self.selected_manual_whole_track_names = set(snapshot.get("selected_manual_whole_track_names", set()))
        self._selected_binding_segment_keys = set(snapshot.get("selected_binding_segment_keys", set()))
        self._manual_rows_cache_key = snapshot.get("_manual_rows_cache_key")
        self._manual_rows_cache = snapshot.get("_manual_rows_cache", pd.DataFrame()).copy(deep=True)
        controls = snapshot.get("match_controls", {})
        if controls and hasattr(self, "match_shift_spin"):
            if controls.get('video_reference') is not None:
                self.match_video_reference_edit.set_reference(controls['video_reference'])
            for widget_name, key in [
                ("match_trk_capture_spin", "trk_capture"),
                ("match_trk_first_spin", "trk_first"),
                ("match_trk_last_spin", "trk_last"),
                ("match_shift_spin", "shift"),
                ("match_dx_spin", "dx"),
                ("match_dy_spin", "dy"),
            ]:
                widget = getattr(self, widget_name, None)
                if widget is not None and controls.get(key) is not None:
                    self.set_widget_value_quietly(widget, controls.get(key))
            if "trk_capture" in controls and controls["trk_capture"] is None:
                self.match_trk_capture_spin.clear()
            if hasattr(self, "match_trk_fps_spin") and controls.get("trk_fps") is not None:
                self.set_widget_value_quietly(self.match_trk_fps_spin, controls.get("trk_fps"))
            if hasattr(self, "match_trk_reverse_check"):
                self.set_widget_value_quietly(self.match_trk_reverse_check, bool(controls.get("trk_reverse", False)))
            if hasattr(self, "match_bind_range_edit"):
                self.set_widget_value_quietly(self.match_bind_range_edit, controls.get("bind_range", ""))
            if hasattr(self, "match_bind_ids_edit"):
                self.set_widget_value_quietly(self.match_bind_ids_edit, controls.get("bind_ids", ""))
        self.update_manual_match_summary()
        self.sync_manual_match_button_state()
        self.update_manual_tables()
        self.refresh_bounds()
        self.update_selected_info()
        self.update_slider_marks()
        self.refresh_display()

    def push_manual_undo(
        self,
        *,
        include_session_replay_state: bool = False,
        binding_only: bool = False,
    ) -> None:
        if self.manual_bundle is None:
            return
        self.manual_undo_stack.append(
            self.manual_state_snapshot(
                include_session_replay_state=include_session_replay_state,
                binding_only=binding_only,
            )
        )
        self.manual_redo_stack.clear()

    def camera_state_snapshot(
        self,
        *,
        include_session_df: bool = True,
    ) -> dict[str, Any]:
        snapshot = {
            "active_history_seqs": {
                int(entry.get("seq", 0)) for entry in self.manual_history_entries
                if str(entry.get("kind", "")) == "camera" and not bool(entry.get("undone", False))
            },
            "camera_picture_refs": copy.deepcopy(getattr(self, '_camera_picture_refs', {})),
            "camera_timeline_base": copy.deepcopy(getattr(self, '_camera_timeline_base', {})),
            "camera_motion_keyframes": copy.deepcopy(self.camera_motion_keyframes),
            "camera_motion_by_frame": (
                {}
                if self.camera_motion_keyframes
                else copy.deepcopy(self.camera_motion_by_frame)
            ),
            "camera_anchor_count": int(self.camera_anchor_count),
            "active_camera_anchor_index": int(self.active_camera_anchor_index),
            "selected_camera_anchor_index": self.selected_camera_anchor_index,
            "camera_controls": {
                "enabled": bool(self.camera_motion_enable_check.isChecked()) if hasattr(self, "camera_motion_enable_check") else False,
                "hud": bool(self.camera_motion_hud_check.isChecked()) if hasattr(self, "camera_motion_hud_check") else True,
                "marker": self.camera_motion_marker_check.checkState().value if hasattr(self, "camera_motion_marker_check") else 1,
                "anchor_count": self.camera_anchor_count_combo.currentText() if hasattr(self, "camera_anchor_count_combo") else str(self.camera_anchor_count),
                "active_anchor": self.camera_active_anchor_combo.currentText() if hasattr(self, "camera_active_anchor_combo") else "",
                "lock": bool(self.camera_anchor_lock_check.isChecked()) if hasattr(self, "camera_anchor_lock_check") else False,
                "threshold": int(self.camera_motion_threshold_spin.value()) if hasattr(self, "camera_motion_threshold_spin") else 1,
                "hud_scale": float(self.camera_motion_hud_scale_spin.value()) if hasattr(self, "camera_motion_hud_scale_spin") else 1.0,
            },
            "session_dirty": bool(self.session.dirty),
        }
        if include_session_df:
            snapshot["session_working_df"] = self.session.working_df.copy(deep=True)
            snapshot["session_dirty"] = bool(self.session.dirty)
        book = get_video_timeline(self.session.video_path)
        if book is not None and not book.active:
            snapshot['_picture_session_commands'] = copy.deepcopy(self.session.commands)
        return snapshot

    def restore_camera_state(self, snapshot: dict[str, Any], *, from_file: bool = False) -> None:
        active_history_seqs = {int(value) for value in snapshot.get("active_history_seqs", set())}
        for entry in self.manual_history_entries:
            if str(entry.get("kind", "")) == "camera":
                entry["undone"] = int(entry.get("seq", 0)) not in active_history_seqs
        if not from_file:
            self.session.invalidate_incremental_save()
        self._camera_picture_refs = copy.deepcopy(snapshot.get('camera_picture_refs', {}))
        self._camera_timeline_base = copy.deepcopy(snapshot.get('camera_timeline_base', {}))
        self.camera_motion_keyframes = copy.deepcopy(snapshot.get("camera_motion_keyframes", {}))
        self.camera_motion_by_frame = copy.deepcopy(snapshot.get("camera_motion_by_frame", {}))
        self.invalidate_camera_motion_interpolator(invalidate_canvas=True)
        self.camera_anchor_count = max(1, min(8, safe_int(snapshot.get("camera_anchor_count"), self.camera_anchor_count) or self.camera_anchor_count))
        self.active_camera_anchor_index = max(0, min(int(snapshot.get("active_camera_anchor_index", 0) or 0), int(self.camera_anchor_count) - 1))
        selected = snapshot.get("selected_camera_anchor_index")
        self.selected_camera_anchor_index = None if selected is None else max(0, min(int(selected), int(self.camera_anchor_count) - 1))
        if "session_working_df" in snapshot:
            self.session.working_df = snapshot["session_working_df"].copy(deep=True)
            self.session.invalidate_incremental_save()
            self.session.rebuild_indexes()
        if not from_file:
            self.session.dirty = (bool(snapshot.get("session_dirty", self.session.dirty))
                                  or getattr(self.session, "_restored_undo_history", False))
        self._camera_canvas_cache = None
        if hasattr(self, "camera_anchor_count_combo"):
            self.camera_anchor_count_combo.blockSignals(True)
            self.camera_anchor_count_combo.setCurrentText(str(int(self.camera_anchor_count)))
            self.camera_anchor_count_combo.blockSignals(False)
        controls = snapshot.get("camera_controls", {})
        if controls:
            if "marker" in controls:
                self.set_camera_marker_state(controls["marker"])
            for widget_name, key in [
                ("camera_motion_enable_check", "enabled"),
                ("camera_motion_hud_check", "hud"),
                ("camera_anchor_lock_check", "lock"),
                ("camera_motion_threshold_spin", "threshold"),
                ("camera_motion_hud_scale_spin", "hud_scale"),
            ]:
                widget = getattr(self, widget_name, None)
                if widget is not None and key in controls:
                    self.set_widget_value_quietly(widget, controls.get(key))
            if hasattr(self, "camera_anchor_count_combo") and controls.get("anchor_count") is not None:
                self.set_widget_value_quietly(self.camera_anchor_count_combo, controls.get("anchor_count"))
            if hasattr(self, "camera_active_anchor_combo") and controls.get("active_anchor") is not None:
                self.set_widget_value_quietly(self.camera_active_anchor_combo, controls.get("active_anchor"))
        self._camera_enable_committed_state = bool(
            self.camera_motion_enable_check.isChecked()
        )
        self.sync_camera_motion_controls()
        self.update_camera_motion_table()
        self.update_slider_marks()
        self.update_frame_table()
        self.update_selected_info()
        self.refresh_display()
        self.update_window_title()

    def push_camera_undo(self, *, include_session_df: bool = False) -> None:
        book = get_video_timeline(self.session.video_path)
        if book is not None and not book.active:
            if not hasattr(self, '_camera_timeline_base'):
                self._camera_timeline_base = copy.deepcopy(self.camera_motion_keyframes)
                self._camera_picture_refs = {}
            self._camera_timeline_last = copy.deepcopy(self.camera_motion_keyframes)
        self.camera_undo_stack.append(self.camera_state_snapshot(include_session_df=include_session_df))
        self.camera_redo_stack.clear()
        self.update_history_table()

    def history_selected_step_count(self, *, redo: bool) -> int:
        if not hasattr(self, "history_table"):
            return 1
        selected_rows = sorted(
            {index.row() for index in self.history_table.selectionModel().selectedRows()}
        )
        if not selected_rows:
            return 1
        # History is displayed newest first. Undo reaches the visually lowest
        # selected active row; redo reaches the visually highest selected
        # undone row. This makes an arbitrary multi-row selection inclusive.
        ordered_rows = reversed(selected_rows) if not redo else iter(selected_rows)
        payload = None
        for row in ordered_rows:
            item = self.history_table.item(int(row), 0)
            candidate = item.data(TABLE_ROW_PAYLOAD_ROLE) if item is not None else None
            if (
                isinstance(candidate, dict)
                and not bool(candidate.get("readonly", False))
                and bool(candidate.get("undone", False)) == bool(redo)
            ):
                payload = candidate
                break
        if not isinstance(payload, dict):
            return 1
        target_rank = safe_int(payload.get("_default_rank"), None)
        if target_rank is None:
            return 1
        rows = list(getattr(self, "_history_rows", []))
        if redo:
            selected = [
                entry
                for entry in rows
                if not bool(entry.get("readonly", False))
                and bool(entry.get("undone", False))
                and int(entry.get("_default_rank", -1)) >= int(target_rank)
            ]
        else:
            selected = [
                entry
                for entry in rows
                if not bool(entry.get("readonly", False))
                and not bool(entry.get("undone", False))
                and int(entry.get("_default_rank", 10**9)) <= int(target_rank)
            ]
        return max(
            1,
            sum(max(1, int(entry.get("_action_count", 1))) for entry in selected),
        )

    def _undo_once(self) -> bool:
        candidates: list[tuple[str, int, int, str]] = []
        if self.session.commands:
            command = self.session.commands[-1]
            candidates.append((command.created_at, command.history_order, 0, "session"))
        for kind in ('manual', 'camera'):
            step = next(self.snapshot_history_steps(f'{kind}_undo_stack'), None)
            if step is not None:
                entry = step[1]
                candidates.append((entry['time'], entry.get('history_order', 0), entry['seq'], kind))
        latest_kind = max(candidates, default=("", 0, 0, "session"))[3]
        if latest_kind == "manual" and self.manual_undo_stack:
            snapshot = self.manual_undo_stack.pop()
            self.manual_redo_stack.append(
                self.manual_state_snapshot(
                    include_session_replay_state="session_base_df" in snapshot,
                    binding_only=(
                        str(snapshot.get("_snapshot_scope", "manual"))
                        == "binding"
                    ),
                )
            )
            self.restore_manual_state(snapshot)
            self.statusBar().showMessage(tr("Undo: manual trajectory edit"))
            self.update_history_table()
            return True
        if latest_kind == "camera" and self.camera_undo_stack:
            snapshot = self.camera_undo_stack.pop()
            self.camera_redo_stack.append(
                self.camera_state_snapshot(
                    include_session_df="session_working_df" in snapshot
                )
            )
            self.restore_camera_state(snapshot)
            self.statusBar().showMessage(tr("Undo: camera motion edit"))
            self.update_history_table()
            return True
        previous_capture_frame=self.session.working_capture_frame
        command = self.session.undo()
        if command:
            self.after_model_changed(f"Undo: {command.describe()}", command=command, history_ops={command.op},
                                     previous_capture_frame=previous_capture_frame)
            return True
        return False

    def _redo_once(self) -> bool:
        candidates: list[tuple[str, int, int, str]] = []
        if self.session.redo_commands:
            command = self.session.redo_commands[-1]
            candidates.append((command.created_at, command.history_order, 0, "session"))
        for kind in ('manual', 'camera'):
            step = next(self.snapshot_history_steps(f'{kind}_redo_stack'), None)
            if step is not None:
                entry = step[1]
                candidates.append((entry['time'], entry.get('history_order', 0), entry['seq'], kind))
        next_kind = min(candidates, default=("", 0, 0, "session"))[3]
        if next_kind == "manual" and self.manual_redo_stack:
            snapshot = self.manual_redo_stack.pop()
            self.manual_undo_stack.append(
                self.manual_state_snapshot(
                    include_session_replay_state="session_base_df" in snapshot,
                    binding_only=(
                        str(snapshot.get("_snapshot_scope", "manual"))
                        == "binding"
                    ),
                )
            )
            self.restore_manual_state(snapshot)
            self.statusBar().showMessage(tr("Redo: manual trajectory edit"))
            self.update_history_table()
            return True
        if next_kind == "camera" and self.camera_redo_stack:
            snapshot = self.camera_redo_stack.pop()
            self.camera_undo_stack.append(
                self.camera_state_snapshot(
                    include_session_df="session_working_df" in snapshot
                )
            )
            self.restore_camera_state(snapshot)
            self.statusBar().showMessage(tr("Redo: camera motion edit"))
            self.update_history_table()
            return True
        previous_capture_frame=self.session.working_capture_frame
        command = self.session.redo()
        if command:
            self.after_model_changed(f"Redo: {command.describe()}", command=command, history_ops={command.op},
                                     previous_capture_frame=previous_capture_frame)
            return True
        return False

    def undo(self) -> None:
        self.move_edit_history(redo=False)

    def redo(self) -> None:
        self.move_edit_history(redo=True)

    def move_edit_history(self, *, redo: bool) -> None:
        if self.annotation_commit_busy() or not self.require_video_index():
            return
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
        if lab is not None and lab.active():
            from ui.preview_editing import PreviewEditing
            return PreviewEditing(lab).undo(redo=redo)
        if self.tracking_controller.undo_point(redo=redo):
            return
        if self.undo_continuous_step(redo=redo):
            return
        if not self.finish_tracking():
            return
        count = self.history_selected_step_count(redo=redo)
        self.begin_processing(tr("Redoing changes..." if redo else "Undoing changes..."))
        try:
            direction = 'redo' if redo else 'undo'
            if (count > 1 and self.manual_bundle is None
                    and not any(getattr(self, f'{kind}_{direction}_stack') for kind in ('manual', 'camera'))):
                previous_capture_frame=self.session.working_capture_frame
                moved = self.session.move_history(count, redo=redo)
                if moved:
                    message = tr('Redid {v0} changes.' if redo else 'Undid {v0} changes.', v0=len(moved))
                    self.after_model_changed(message, command=moved[-1], history_ops={c.op for c in moved},
                                             previous_capture_frame=previous_capture_frame)
            else:
                step = self._redo_once if redo else self._undo_once
                for _ in range(count):
                    if not step():
                        break
        except EditCancelled:
            self.handle_edit_cancelled()
        finally:
            self.end_processing()

    def show_history(self) -> None:
        self.update_history_table()
        if hasattr(self, "history_table"):
            self.tabs.setCurrentWidget(self.history_table.parentWidget())
