from __future__ import annotations
from PySide6.QtWidgets import QCheckBox, QDialog, QDialogButtonBox, QFormLayout, QLabel, QMessageBox
from ui.widgets import QComboBox
from ui.help_text import help_message, set_help
from core.reviewer_core import EditCommand
from core.reviewer_core import display_track_id
from core.reviewer_core import ranges_to_text
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from media.video_timeline import get_video_timeline
from media.video_timeline import stamp_manual_rows
from PySide6.QtCore import QSignalBlocker
from ui.browse_history import browse_selection
import math
import numpy as np
import pandas as pd


class OperationsInterpolateMixin:
    def clear_interpolation_fields(self) -> None:
        self.anchor_a = self.anchor_b = None
        for fields in self.anchor_field_edits.values():
            for edit in fields.values():
                with QSignalBlocker(edit):
                    edit.setText('')
        self.update_slider_marks()

    def clear_swap_fields(self) -> None:
        self.swap_a = self.swap_b = None
        for fields in self.swap_field_edits.values():
            for edit in fields.values():
                with QSignalBlocker(edit):
                    edit.setText('')
        self.update_slider_marks()

    @browse_selection
    def navigate_edit_endpoint(self, page: str, which: str) -> None:
        fields = self.anchor_field_edits[which] if page == 'interpolate' else self.swap_field_edits[which]
        try:
            frame = int(fields['frame'].text().strip())
        except ValueError:
            frame = None
        if frame is not None and not 1 <= frame <= self.session.total_frames:
            frame = None
        identities = [fields[key].text().strip() for key in (('id',) if page == 'interpolate' else ('a','b'))]
        available = self.all_track_ids()
        ids,names = [],set()
        for text in identities:
            try:
                tid = int(text)
            except ValueError:
                tid = None
            if tid in available and tid not in ids:
                ids.append(tid)
            elif page == 'interpolate' and text in self.manual_track_names():
                names.add(text)
        target = frame if frame is not None else self.current_frame
        if ids or names:
            self.release_binding_table_field_source()
            self.release_id_input_user_ownership()
            self.selected_track_ids = set(ids)
            self.active_track_id = ids[0] if ids else None
            self.selected_uids = self.selected_uids_for_frame(target)
            rows = self.session.frame_rows(target,drawable_only=False)
            if not rows.empty:
                rows = rows[rows['track_id'].eq(self.active_track_id)]
            self.active_uid = str(rows.iloc[0]['_review_uid']) if not rows.empty else None
            self.selected_manual_whole_track_names = names
            self.selected_manual_keys = self.manual_keys_for_names(names) if names else set()
            self.active_manual_track_name = next(iter(names),None)
            self.active_manual_frame = target if names else None
            self.selection_indicator_prefer_manual = bool(names and not ids)
            self.hive_selected = False
            self.hive_btn.setChecked(False)
            self.set_selection_id_edit_text(force=True)
            self.sync_range_after_id_selection()
            self.request_selection_indicator(target)
        if frame is not None:
            self.seek_frame(frame)
        elif ids or names:
            self.update_sidebars()
            self.refresh_display()

    def set_anchor(self, which: str) -> None:
        row = self.current_active_row()
        if row is None:
            from ui.preview_editing import editor
            if editor(self) is not None:
                self.statusBar().showMessage('Select a Raw or preview box at this endpoint first.',4000)
                return
            point = self.current_active_manual_point()
            if point is not None:
                self.set_anchor_from_manual_point(which, point)
                return
            fields = self.anchor_field_edits[which]
            old_frame = safe_int(fields['frame'].text(), None)
            fields['frame'].setText(str(int(self.current_frame)))
            ids = self.selected_track_ids or self.selected_or_field_ids()
            identity = display_track_id(next(iter(ids))) if len(ids) == 1 else ''
            if not identity and self.active_manual_track_name and self.selected_manual_keys:
                identity = str(self.active_manual_track_name)
            if identity:
                changed = fields['id'].text().strip() != identity
                fields['id'].setText(identity)
            else:
                changed = False
            if changed or old_frame != int(self.current_frame):
                for key in ('x', 'y', 'w', 'h'):
                    fields[key].clear()
            return
        self.set_anchor_from_row(which, row)

    def write_interpolation_anchor_fields(self, which: str, anchor: dict[str, Any] | None) -> None:
        fields = self.anchor_field_edits.get(which, {}) if hasattr(self, "anchor_field_edits") else {}
        if not fields:
            return
        anchor = dict(anchor or {})
        manual_name = str(anchor.get("manual_track_name", "")).strip()
        values = {
            "frame": safe_int(anchor.get("frame"), None),
            "id": manual_name or (display_track_id(anchor.get("track_id")) if safe_int(anchor.get("track_id"), None) is not None else ""),
            "x": safe_float(anchor.get("x"), math.nan),
            "y": safe_float(anchor.get("y"), math.nan),
            "w": safe_float(anchor.get("w"), math.nan),
            "h": safe_float(anchor.get("h"), math.nan),
        }
        for key, edit in fields.items():
            value = values.get(key)
            if key in {"x", "y", "w", "h"}:
                text = "" if not math.isfinite(safe_float(value, math.nan)) else str(int(round(float(value))))
            else:
                text = "" if value is None else str(value)
            edit.setText(text)

    def read_interpolation_anchor_fields(self, which: str) -> dict[str, Any] | None:
        fields = self.anchor_field_edits.get(which, {}) if hasattr(self, "anchor_field_edits") else {}
        if not fields:
            return None
        frame = safe_int(fields["frame"].text(), None)
        id_text = fields["id"].text().strip()
        if frame is None:
            QMessageBox.warning(
                self,
                "Invalid interpolation anchor",
                f"Anchor {which.upper()} needs a frame.",
            )
            return None
        track_id = safe_int(id_text, None)
        old = dict((self.anchor_a if which == "a" else self.anchor_b) or {})
        anchor = {
            "track_id": track_id,
            "frame": int(frame),
            "x": safe_float(fields["x"].text(), math.nan),
            "y": safe_float(fields["y"].text(), math.nan),
            "w": safe_float(fields["w"].text(), math.nan),
            "h": safe_float(fields["h"].text(), math.nan),
        }
        if track_id is None and id_text:
            anchor["manual_track_name"] = id_text
            anchor["point_order"] = old.get("point_order")
        if old.get('_preview_key'):
            anchor['_preview_key'] = old['_preview_key']
        return anchor

    def sync_interpolation_anchors_from_fields(self) -> bool:
        anchor_a = self.read_interpolation_anchor_fields("a")
        if anchor_a is None:
            return False
        anchor_b = self.read_interpolation_anchor_fields("b")
        if anchor_b is None:
            return False
        a_identity = (
            safe_int(anchor_a.get("track_id"), None),
            str(anchor_a.get("manual_track_name", "")).strip(),
        )
        b_identity = (
            safe_int(anchor_b.get("track_id"), None),
            str(anchor_b.get("manual_track_name", "")).strip(),
        )
        if a_identity == (None, "") and b_identity == (None, ""):
            QMessageBox.warning(
                self,
                "Invalid interpolation anchors",
                "At least one anchor needs an ID.",
            )
            return False
        if a_identity == (None, ""):
            anchor_a["track_id"] = b_identity[0]
            if b_identity[1]:
                anchor_a["manual_track_name"] = b_identity[1]
        if b_identity == (None, ""):
            anchor_b["track_id"] = a_identity[0]
            if a_identity[1]:
                anchor_b["manual_track_name"] = a_identity[1]
        self.anchor_a = anchor_a
        self.anchor_b = anchor_b
        return True

    def set_anchor_from_row(self, which: str, row: pd.Series) -> None:
        anchor = {
            "track_id": safe_int(row.get("track_id"), None),
            "frame": safe_int(row.get("frame"), self.current_frame),
            "x": safe_float(row.get("x"), math.nan),
            "y": safe_float(row.get("y"), math.nan),
            "w": safe_float(row.get("w"), math.nan),
            "h": safe_float(row.get("h"), math.nan),
        }
        if row.get('_preview_key'):
            anchor['_preview_key'] = row['_preview_key']
        if which == "a":
            self.anchor_a = anchor
        else:
            self.anchor_b = anchor
        self.write_interpolation_anchor_fields(which, anchor)

    def current_active_manual_point(self) -> dict[str, Any] | None:
        if not self.active_manual_track_name:
            return None
        frame = self.active_manual_frame if self.active_manual_frame is not None else self.current_frame
        keys = [
            key
            for key in self.selected_manual_keys
            if str(key[0]) == str(self.active_manual_track_name) and key[1] == frame
        ]
        if not keys:
            rows = self.manual_track_rows(self.active_manual_track_name)
            if rows.empty:
                return None
            rows = rows[pd.to_numeric(rows.get("manual_frame_aligned"), errors="coerce").round().astype("Int64").eq(int(frame)).fillna(False)]
            if rows.empty:
                return None
            key = self.manual_point_key(rows.iloc[0])
        else:
            key = sorted(keys, key=lambda item: -1 if item[2] is None else int(item[2]))[0]
        return self.manual_point_from_key(key)

    def set_anchor_from_manual_point(self, which: str, point: dict[str, Any]) -> None:
        anchor = {
            "track_id": None,
            "manual_track_name": str(point.get("name", "")).strip(),
            "frame": safe_int(point.get("frame"), self.current_frame),
            "point_order": safe_int(point.get("point_order"), None),
            "x": safe_float(point.get("x"), math.nan),
            "y": safe_float(point.get("y"), math.nan),
            "w": math.nan,
            "h": math.nan,
        }
        if which == "a":
            self.anchor_a = anchor
        else:
            self.anchor_b = anchor
        self.write_interpolation_anchor_fields(which, anchor)

    def nearest_track_row(self, track_id: int, frame_id: int, *, before: bool) -> pd.Series | None:
        rows = self.session.track_rows(track_id, kept_only=False)
        if rows.empty:
            return None
        frames = pd.to_numeric(rows.get("frame"), errors="coerce")
        candidates = rows[frames.le(int(frame_id))] if before else rows[frames.ge(int(frame_id))]
        if candidates.empty:
            return None
        candidates = candidates.copy()
        candidates["_dist"] = (pd.to_numeric(candidates.get("frame"), errors="coerce") - int(frame_id)).abs()
        return candidates.sort_values("_dist", kind="mergesort").iloc[0]

    def segment_anchor_rows(self, segment: dict[str, Any]) -> tuple[pd.Series | None, pd.Series | None]:
        if self.active_track_id is None:
            return None, None
        start = int(segment["start"])
        end = int(segment["end"])
        if segment.get("kind") == "data":
            return self.row_for_track_frame(self.active_track_id, start), self.row_for_track_frame(self.active_track_id, end)
        return (
            self.nearest_track_row(self.active_track_id, start - 1, before=True),
            self.nearest_track_row(self.active_track_id, end + 1, before=False),
        )

    def apply_segment_selection(self, segment: dict[str, Any]) -> None:
        self._range_guard = True
        self.all_frames_check.setChecked(False)
        self.range_edit.setText(f"{int(segment['start'])}-{int(segment['end'])}")
        self._range_guard = False
        a_row, b_row = self.segment_anchor_rows(segment)
        if a_row is not None:
            self.set_anchor_from_row("a", a_row)
        if b_row is not None:
            self.set_anchor_from_row("b", b_row)
        target = int(segment["start"])
        if segment.get("kind") == "data" and a_row is not None:
            target = safe_int(a_row.get("frame"), target) or target
            self.active_uid = str(a_row.get("_review_uid"))
        self.sync_video_to_frame(target, update_panels=True)

    def select_adjacent_segment(self, delta: int) -> None:
        if self.active_track_id is None and self.active_manual_track_name:
            self.select_adjacent_manual_segment(delta)
            return
        segments = self.active_track_segments()
        index = self.segment_index_for_segments(segments)
        if index is None or not segments:
            return
        target_index = max(0, min(len(segments) - 1, index + int(delta)))
        self.apply_segment_selection(segments[target_index])

    def current_swap_selection_rows(self) -> list[pd.Series]:
        from ui.preview_editing import editor
        preview = editor(self)
        if preview is not None:
            token = preview.token()
            ids = self.parse_id_text(self.id_edit.text())
            return [pd.Series(r) for r in preview.source.rows(self.current_frame)
                    if r['track_id'] in ids and (r['_preview_key'][1] if r['_preview_key'][0]=='post' else None) == token]
        rows = self.session.frame_rows(self.current_frame, drawable_only=True)
        if rows.empty:
            return []
        selected_tracks = self.parse_id_text(self.id_edit.text()) & self.all_track_ids()
        if not selected_tracks:
            selected_tracks = set(self.selected_track_ids)
        selected = rows[pd.to_numeric(rows.get("track_id"), errors="coerce").isin(selected_tracks)].copy()
        if selected.empty:
            return []
        selected = selected.drop_duplicates(subset=["track_id"], keep="last")
        return [row for _, row in selected.iterrows()]

    def set_swap_anchor(self, which: str) -> None:
        rows = self.current_swap_selection_rows()
        fields = self.swap_field_edits[which]
        anchor = {'frame': int(self.current_frame),
                  'id_a': safe_int(fields['a'].text(), None),
                  'id_b': safe_int(fields['b'].text(), None)}
        if rows and rows[0].get('_preview_key'):
            anchor['_preview_key'] = rows[0]['_preview_key']
        ids = list(dict.fromkeys(safe_int(row.get('track_id'), None) for row in rows))
        if not ids:
            ids = sorted(self.selected_track_ids or self.selected_or_field_ids())
        ids = [tid for tid in ids if tid is not None]
        if len(ids) == 2:
            anchor.update(id_a=ids[0], id_b=ids[1])
        elif len(ids) == 1 and ids[0] not in (anchor['id_a'], anchor['id_b']):
            anchor['id_a' if anchor['id_a'] is None else 'id_b'] = ids[0]
        if which == "begin":
            self.swap_a = anchor
        else:
            self.swap_b = anchor
        self.write_swap_anchor_fields(which, anchor)
        if (self.swap_a and self.swap_b and all(
                item.get(key) is not None for item in (self.swap_a, self.swap_b)
                for key in ('frame', 'id_a', 'id_b'))):
            start, end = sorted((int(self.swap_a['frame']), int(self.swap_b['frame'])))
            self._range_guard = True
            self.all_frames_check.setChecked(False)
            self.range_edit.setText(f'{start}-{end}')
            self._range_guard = False

    def command_delete_interpolation_interval(self) -> None:
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.native_command('command_delete_interpolation_interval')
        """Delete using the endpoint draft only, independently of common Edit scope."""
        anchors = [self.read_interpolation_anchor_fields(which) for which in ('a', 'b')]
        if any(anchor is None for anchor in anchors):
            return
        start, end = sorted(int(anchor['frame']) for anchor in anchors)
        if start < 1 or end > self.session.max_frame:
            QMessageBox.warning(self, 'Invalid endpoint frames', help_message('operations.interpolate.delete_frames'))
            return
        targets = list(dict.fromkeys(
            display_track_id(anchor['track_id']) if anchor.get('track_id') is not None
            else str(anchor.get('manual_track_name', '')).strip() for anchor in anchors))
        targets = [target for target in targets if target]
        dialog = QDialog(self)
        dialog.setWindowTitle('Delete interval')
        layout = QFormLayout(dialog)
        layout.addRow(QLabel(f'A–B: {start}–{end}'))
        target_edit = QComboBox()
        target_edit.setEditable(True)
        target_edit.addItems(targets)
        if len(targets) != 1:
            target_edit.setCurrentIndex(-1)
            target_edit.setEditText('')
        set_help(target_edit, help_message('operations.interpolate.delete_target'))
        layout.addRow('Target:', target_edit)
        include = QCheckBox('Include endpoints')
        set_help(include, help_message('operations.interpolate.delete_endpoints'))
        layout.addRow(include)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText('Delete')
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        target = target_edit.currentText().strip()
        first, last = (start, end) if include.isChecked() else (start+1, end-1)
        if last < first:
            self.statusBar().showMessage('No interior frames between A and B.', 5000)
            return
        tid = safe_int(target, None)
        ranges = [(first, last)]
        if tid is not None and tid in self.all_track_ids():
            self.confirm_and_apply(EditCommand('delete', {'track_id': tid, 'ranges': ranges},
                note=f'delete A–B interval {first}-{last}'), confirm=False)
        elif target and target in self.manual_track_name_set():
            if self.prepare_for_annotation_edit():
                self.apply_manual_delete(ranges, names={target})
        else:
            QMessageBox.warning(self, 'Missing target', help_message('operations.interpolate.delete_target'))

    def write_swap_anchor_fields(self, which: str, anchor: dict[str, Any] | None) -> None:
        fields = self.swap_field_edits.get(which, {}) if hasattr(self, "swap_field_edits") else {}
        if not fields:
            return
        anchor = dict(anchor or {})
        values = {
            "frame": safe_int(anchor.get("frame"), None),
            "a": display_track_id(anchor.get("id_a")) if safe_int(anchor.get("id_a"), None) is not None else "",
            "b": display_track_id(anchor.get("id_b")) if safe_int(anchor.get("id_b"), None) is not None else "",
        }
        for key, edit in fields.items():
            value = values.get(key)
            edit.setText("" if value is None else str(value))

    def read_swap_anchor_fields(self, which: str) -> dict[str, int] | None:
        fields = self.swap_field_edits.get(which, {}) if hasattr(self, "swap_field_edits") else {}
        frame = safe_int(fields.get("frame").text(), None) if fields else None
        id_a = safe_int(fields.get("a").text(), None) if fields else None
        id_b = safe_int(fields.get("b").text(), None) if fields else None
        if frame is None or id_a is None or id_b is None or id_a == id_b:
            QMessageBox.warning(self, "Invalid swap anchor", f"Swap {which.title()} needs one frame and two different numeric IDs.")
            return None
        return {"frame": int(frame), "id_a": int(id_a), "id_b": int(id_b)}

    def command_swap_rows(self) -> None:
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.native_command('command_swap_rows')
        swap_a = self.read_swap_anchor_fields("begin")
        if swap_a is None:
            return
        swap_b = self.read_swap_anchor_fields("end")
        if swap_b is None:
            return
        self.swap_a = swap_a
        self.swap_b = swap_b
        begin_ids = {safe_int(self.swap_a.get("id_a"), None), safe_int(self.swap_a.get("id_b"), None)}
        end_ids = {safe_int(self.swap_b.get("id_a"), None), safe_int(self.swap_b.get("id_b"), None)}
        if None in begin_ids or None in end_ids or len(begin_ids) != 2 or begin_ids != end_ids:
            QMessageBox.warning(self, "Swap IDs mismatch", "Swap Begin and Swap End must use the same two IDs.")
            return
        id_a = safe_int(self.swap_a.get("id_a"), None)
        id_b = safe_int(self.swap_a.get("id_b"), None)
        start = min(int(self.swap_a["frame"]), int(self.swap_b["frame"]))
        end = max(int(self.swap_a["frame"]), int(self.swap_b["frame"]))
        ranges = [(start, end)]
        self.confirm_and_apply(
            EditCommand(
                "swap_range",
                {"id_a": id_a, "id_b": id_b, "ranges": ranges},
                note=f"swap {id_a}<->{id_b} frames {start}-{end}",
            )
        )

    def interpolation_span_is_fully_annotated(self, track_id: int, start_frame: int, end_frame: int) -> bool:
        if end_frame <= start_frame + 1:
            return False
        frames = set(self.session.track_frames(track_id, kept_only=True))
        inner = range(int(start_frame) + 1, int(end_frame))
        return all(frame in frames for frame in inner)

    def command_interpolate_manual(self) -> None:
        if self.manual_bundle is None or not self.anchor_a or not self.anchor_b:
            return
        name_a = str(self.anchor_a.get("manual_track_name", "")).strip()
        name_b = str(self.anchor_b.get("manual_track_name", "")).strip()
        if not name_a or name_a != name_b:
            QMessageBox.warning(self, "Manual interpolation", "Manual interpolation needs two anchors from the same manual trajectory.")
            return
        f1 = safe_int(self.anchor_a.get("frame"), None)
        f2 = safe_int(self.anchor_b.get("frame"), None)
        if f1 is None or f2 is None or int(f1) == int(f2):
            QMessageBox.warning(self, "Manual interpolation", "Manual interpolation needs two different frames.")
            return
        ax = safe_float(self.anchor_a.get("x"), math.nan)
        ay = safe_float(self.anchor_a.get("y"), math.nan)
        bx = safe_float(self.anchor_b.get("x"), math.nan)
        by = safe_float(self.anchor_b.get("y"), math.nan)
        if not all(math.isfinite(v) for v in [ax, ay, bx, by]):
            QMessageBox.warning(self, "Manual interpolation", "Manual anchors need valid x/y coordinates.")
            return
        start, end = sorted([int(f1), int(f2)])
        answer = QMessageBox.question(
            self,
            "Confirm manual interpolation",
            f"Interpolate manual trajectory {name_a} from frame {start} to {end}?\n\n"
            "Existing points inside this span will be overwritten in memory; missing frames will be added.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not self.prepare_for_annotation_edit():
            return
        self.push_manual_undo()
        alignment = self.current_manual_alignment()
        changed = 0
        added = 0
        for idx, track in enumerate(self.manual_bundle.tracks):
            if track.empty or str(track.get("manual_track_name", pd.Series([""])).iloc[0]) != name_a:
                continue
            work = track.copy()
            aligned = self.manual_aligned_frames_for_track(work).round().astype("Int64")
            orders = pd.to_numeric(work.get("point_order", pd.Series(dtype=float)), errors="coerce")
            next_order = safe_int(orders.dropna().max(), 0) or 0
            cls = str(work.get("manual_detection_class", pd.Series(["bee"])).iloc[0] or "bee").strip().lower() or "bee"
            role = str(work.get("manual_track_role", pd.Series([f"{cls}_manual"])).iloc[0] or f"{cls}_manual")
            track_index = safe_int(work.get("manual_track_index", work.get("track_index", pd.Series([idx + 1]))).iloc[0], idx + 1) or (idx + 1)
            new_rows: list[dict[str, Any]] = []
            for frame in range(start, end + 1):
                t = 0.0 if end == start else (float(frame) - float(f1)) / (float(f2) - float(f1))
                x = float(ax) + (float(bx) - float(ax)) * t
                y = float(ay) + (float(by) - float(ay)) * t
                row_mask = aligned.eq(int(frame)).fillna(False)
                if row_mask.any():
                    target_index = work.index[row_mask][0]
                    work.at[target_index, "x_px"] = float(x) - float(alignment.dx_px)
                    work.at[target_index, "y_px"] = float(y) - float(alignment.dy_px)
                    if frame not in {int(f1), int(f2)}:
                        work.at[target_index, "manual_input_interpolated"] = 1
                    changed += 1
                else:
                    next_order += 1
                    new_rows.append(
                        {
                            "track_index": int(track_index),
                            "manual_track_index": int(track_index),
                            "manual_track_name": name_a,
                            "manual_track_role": role,
                            "manual_detection_class": cls,
                            "point_order": int(next_order),
                            "manual_frame_in_video": int(frame) - int(alignment.frame_shift),
                            "frame_reverse_abs": int(frame) - int(alignment.frame_shift),
                            "x_px": float(x) - float(alignment.dx_px),
                            "y_px": float(y) - float(alignment.dy_px),
                            "manual_input_interpolated": 1,
                        }
                    )
                    added += 1
            if new_rows:
                stamp_manual_rows(new_rows, get_video_timeline(self.session.video_path), alignment.frame_shift)
                work = pd.concat([work, pd.DataFrame(new_rows)], ignore_index=True)
            self.manual_bundle.tracks[idx] = work.sort_values(["manual_frame_in_video", "point_order"], na_position="last").reset_index(drop=True)
            break
        self.rebuild_manual_track_views(
            f"manual interpolate: {name_a} frames {start}-{end}, updated={changed}, added={added}",
            affected_manual_names={name_a},
            affected_frames=set(range(int(start), int(end) + 1)),
        )

    def interpolation_geometry_by_frame(
        self,
        track_id: int,
    ) -> dict[int, dict[str, float]]:
        rows = self.session.track_rows(track_id, kept_only=True)
        if rows.empty:
            return {}
        work = rows.copy()
        work["_interp_frame"] = pd.to_numeric(work.get("frame"), errors="coerce")
        for column in ("x", "y", "w", "h"):
            work[f"_interp_{column}"] = pd.to_numeric(
                work.get(column),
                errors="coerce",
            )
        work = work.dropna(
            subset=[
                "_interp_frame",
                "_interp_x",
                "_interp_y",
                "_interp_w",
                "_interp_h",
            ]
        )
        if work.empty:
            return {}
        work["_interp_frame"] = work["_interp_frame"].round().astype(int)
        work["_interp_detected"] = pd.to_numeric(
            work.get("detected", pd.Series(0, index=work.index)),
            errors="coerce",
        ).fillna(0)
        work["_interp_confidence"] = pd.to_numeric(
            work.get("confidence", pd.Series(np.nan, index=work.index)),
            errors="coerce",
        ).fillna(-math.inf)
        work = work.sort_values(
            ["_interp_frame", "_interp_detected", "_interp_confidence"],
            ascending=[True, False, False],
            kind="mergesort",
        ).drop_duplicates("_interp_frame", keep="first")
        return {
            int(row["_interp_frame"]): {
                column: float(row[f"_interp_{column}"])
                for column in ("x", "y", "w", "h")
            }
            for _, row in work.iterrows()
        }

    @staticmethod
    def interpolation_box_with_explicit_values(
        fallback: dict[str, float],
        explicit: dict[str, Any] | None,
    ) -> dict[str, float]:
        result = {
            column: float(fallback[column])
            for column in ("x", "y", "w", "h")
        }
        for column in ("x", "y", "w", "h"):
            value = safe_float((explicit or {}).get(column), math.nan)
            if math.isfinite(value):
                result[column] = float(value)
        return result

    def interpolation_box_for_requested_frame(
        self,
        geometry: dict[int, dict[str, float]],
        frame: int,
        explicit: dict[str, Any] | None,
    ) -> dict[str, float] | None:
        if not geometry:
            return None
        nearest_frame = min(
            geometry,
            key=lambda value: (abs(int(value) - int(frame)), int(value)),
        )
        return self.interpolation_box_with_explicit_values(
            geometry[int(nearest_frame)],
            explicit,
        )

    def command_interpolate(self) -> None:
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.native_command('command_interpolate')
        fields = self.anchor_field_edits
        identities = {safe_int(values['id'].text().strip(),values['id'].text().strip())
                      for values in fields.values() if values['id'].text().strip()}
        if len(identities) == 1 and any(safe_int(values['frame'].text(),None) is None for values in fields.values()):
            track_id = safe_int(next(iter(identities)),None)
            if track_id is not None:
                anchors,gaps = self.session.interpolation_gap_plan(track_id,self.session.min_frame,self.session.max_frame)
                if not gaps:
                    self.statusBar().showMessage(f'ID {display_track_id(track_id)} has no bounded gaps to interpolate.',5000)
                    return
                self.confirm_and_apply(EditCommand('interpolate',dict(track_id=track_id,anchors=anchors,
                    gap_ranges=gaps,override_existing=False),note=f'Fill all bounded gaps of ID {track_id}'))
                return
        if not self.sync_interpolation_anchors_from_fields():
            return
        if self.anchor_a.get("manual_track_name") or self.anchor_b.get("manual_track_name"):
            self.command_interpolate_manual()
            return
        a_tid = safe_int(self.anchor_a.get("track_id"), None)
        b_tid = safe_int(self.anchor_b.get("track_id"), None)
        if a_tid is None or b_tid is None:
            return
        target_id = a_tid
        if a_tid != b_tid:
            answer = QMessageBox.question(self, "Different IDs", f"Anchors use ID {a_tid} and {b_tid}. Merge {b_tid} into {a_tid} before interpolation?")
            if answer != QMessageBox.StandardButton.Yes:
                return
            merge_ranges = [(min(int(self.anchor_a["frame"]), int(self.anchor_b["frame"])), max(int(self.anchor_a["frame"]), int(self.anchor_b["frame"])))]
            if not self.confirm_and_apply(EditCommand("merge", {"target_id": a_tid, "source_id": b_tid, "ranges": merge_ranges}), confirm=False):
                return
        start_frame, end_frame = sorted((int(self.anchor_a["frame"]), int(self.anchor_b["frame"])))
        geometry = self.interpolation_geometry_by_frame(target_id)
        if not geometry:
            QMessageBox.warning(
                self,
                "Interpolation unavailable",
                f"ID {display_track_id(target_id)} has no usable x/y/w/h geometry.",
            )
            return
        explicit_by_frame = {
            int(self.anchor_a["frame"]): self.anchor_a,
            int(self.anchor_b["frame"]): self.anchor_b,
        }
        anchors, internal_gap_ranges = self.session.interpolation_gap_plan(
            target_id,
            start_frame,
            end_frame,
        )
        anchor_map = {
            int(anchor["frame"]): {
                "frame": int(anchor["frame"]),
                **{
                    column: float(anchor[column])
                    for column in ("x", "y", "w", "h")
                },
            }
            for anchor in anchors
        }
        for frame, anchor in list(anchor_map.items()):
            replacement = explicit_by_frame.get(int(frame))
            if replacement is None:
                continue
            anchor.update(
                self.interpolation_box_with_explicit_values(
                    anchor,
                    replacement,
                )
            )

        fill_ranges = list(internal_gap_ranges)
        first_existing = min(geometry)
        last_existing = max(geometry)
        if start_frame < first_existing:
            start_box = self.interpolation_box_with_explicit_values(
                geometry[first_existing],
                explicit_by_frame.get(start_frame),
            )
            anchor_map[start_frame] = {
                "frame": int(start_frame),
                **start_box,
            }
            anchor_map[first_existing] = {
                "frame": int(first_existing),
                **geometry[first_existing],
            }
            fill_ranges.append((int(start_frame), int(first_existing) - 1))
        if end_frame > last_existing:
            end_box = self.interpolation_box_with_explicit_values(
                geometry[last_existing],
                explicit_by_frame.get(end_frame),
            )
            anchor_map[last_existing] = {
                "frame": int(last_existing),
                **geometry[last_existing],
            }
            anchor_map[end_frame] = {
                "frame": int(end_frame),
                **end_box,
            }
            fill_ranges.append((int(last_existing) + 1, int(end_frame)))

        replace_selected_interval = False
        if not fill_ranges:
            answer = QMessageBox.question(
                self,
                "No bounded gaps",
                (
                    f"ID {display_track_id(target_id)} has no bounded frame gaps "
                    f"in {start_frame}-{end_frame}.\n\n"
                    "Replace the selected interval with one linear interpolation?"
                ),
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            start_box = self.interpolation_box_for_requested_frame(
                geometry,
                start_frame,
                explicit_by_frame.get(start_frame),
            )
            end_box = self.interpolation_box_for_requested_frame(
                geometry,
                end_frame,
                explicit_by_frame.get(end_frame),
            )
            if start_box is None or end_box is None:
                QMessageBox.warning(
                    self,
                    "Interpolation unavailable",
                    "The selected interval does not have enough geometry to interpolate.",
                )
                return
            anchor_map = {
                int(start_frame): {
                    "frame": int(start_frame),
                    **start_box,
                },
                int(end_frame): {
                    "frame": int(end_frame),
                    **end_box,
                },
            }
            fill_ranges = [(int(start_frame), int(end_frame))]
            replace_selected_interval = True

        ordered_anchors = [
            anchor_map[frame] for frame in sorted(anchor_map)
        ]
        if len(ordered_anchors) < 2:
            QMessageBox.warning(
                self,
                "Interpolation unavailable",
                "The requested fill ranges do not have two usable endpoints.",
            )
            return
        self.confirm_and_apply(
            EditCommand(
                "interpolate",
                {
                    "track_id": target_id,
                    "anchors": ordered_anchors,
                    "gap_ranges": fill_ranges,
                    "override_existing": replace_selected_interval,
                    "include_anchor_frames": True,
                },
                note=(
                    f"{'replace interval' if replace_selected_interval else 'fill gaps'} "
                    f"{ranges_to_text(fill_ranges)} selected by frames "
                    f"{start_frame}-{end_frame}"
                ),
            ),
            confirm=not replace_selected_interval,
        )
