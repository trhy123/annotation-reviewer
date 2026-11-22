from __future__ import annotations
from app.i18n import tr
from ui.help_text import help_message, set_help
from PySide6.QtCore import QItemSelectionModel
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from core.type_catalog import review_value
from PySide6.QtWidgets import QLineEdit, QComboBox, QFormLayout
from ui.widgets import QCheckBox
from ui.widgets import QDialog
from ui.widgets import QDialogButtonBox
from ui.widgets import QLabel
from ui.widgets import QMessageBox
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QVBoxLayout
from matching.manual_track_matching import ManualAlignment
from pathlib import Path
from core.reviewer_core import EditCommand
from core.reviewer_core import bout_id_matches_filename
from core.reviewer_core import bout_identifier
from core.reviewer_core import display_track_id
from core.reviewer_core import infer_bout_id_from_csv
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int, normalize_frame_ranges
from core.scale_calibration import calibration_display_text
from core.scale_calibration import calibration_mean_scale
from core.scale_calibration import calibration_to_json_value
from core.scale_calibration import calibration_type
from core.scale_calibration import compact_json as compact_scale_json
from core.scale_calibration import normalize_calibration
from typing import Any
from typing import Iterable
import json
import math
import pandas as pd
from app.config import boutlist_field_text, boutlist_text_value, boutlist_values_equal
from app.constants import INFO_EVENTS_COLUMN, OBSOLETE_REVIEWER_METADATA_COLUMN, REVIEWER_METADATA_COLUMN, REVIEWER_METADATA_KEYS, SCALE_CALIBRATION_COLUMN


class OperationsMetadataMixin:
    def sync_points_to_boutlist(self) -> None:
        path = self.configured_boutlist_path()
        if path is None:
            QMessageBox.information(self, tr("Boutlist unavailable"), tr("Set an existing default boutlist in Display > Boutlist fields first."))
            return
        if self.scale_edit_active:
            QMessageBox.information(self, tr("Scale edit pending"), tr("Apply or cancel the current Scale calibration changes before syncing to the boutlist."))
            return
        fields = self.current_point_boutlist_fields()
        self.prompt_update_boutlist_fields(
            fields,
            reason="Sync Points information from the Points panel.",
            notify_no_changes=True,
            include_empty=True,
        )

    def sync_points_from_boutlist(self) -> None:
        path = getattr(self, "selected_boutlist_path", None) or self.configured_boutlist_path()
        if path is None:
            QMessageBox.information(self, tr("Boutlist unavailable"), tr("Set an existing default boutlist in Display > Boutlist fields first."))
            return
        try:
            table = self.read_mapped_boutlist(path)
        except Exception as exc:
            QMessageBox.critical(self, tr("Boutlist read failed"), tr(str(exc)))
            return
        row_idx = self.locate_or_choose_current_boutlist_row(table)
        if row_idx is None:
            QMessageBox.information(self, tr("Bout not found"), tr("The current video/CSV could not be located in the configured boutlist."))
            return

        row = table.loc[row_idx]

        def int_field(name: str) -> int | None:
            return safe_int(row.get(name), None)

        def float_field(name: str) -> float | None:
            value = safe_float(row.get(name), math.nan)
            return float(value) if math.isfinite(value) else None

        def bool_field(name: str) -> bool:
            value = row.get(name)
            if isinstance(value, str):
                text = value.strip().lower()
                if text in {"true", "yes", "on"}:
                    return True
                if text in {"false", "no", "off"}:
                    return False
            return bool(safe_int(value, 0) or 0)

        def scale_calibration_field() -> Any:
            text = str(row.get(SCALE_CALIBRATION_COLUMN, "") or "").strip()
            if text and text.lower() not in {"nan", "none", "null"}:
                try:
                    return json.loads(text)
                except Exception:
                    numeric = safe_float(text, math.nan)
                    if math.isfinite(numeric) and numeric > 0:
                        return float(numeric)
            return float_field("scale_px_per_cm")

        incoming = {
            "analysis_start_frame": int_field("analysis_start_frame"),
            "analysis_end_frame": int_field("analysis_end_frame"),
            "capture_frame": int_field("capture_frame"),
            "nest_x_px": int_field("nest_x_px"),
            "nest_y_px": int_field("nest_y_px"),
            "hive_reference_frame": int_field("hive_reference_frame"),
            "scale_px_per_cm": float_field("scale_px_per_cm"),
            "scale_calibration": scale_calibration_field(),
            "victim_id_at_capture": int_field("victim_id_at_capture"),
            "captor_id_at_capture": int_field("captor_id_at_capture"),
            "review_notes": (
                None
                if str(row.get("review_notes", "")).strip().lower() in {"", "nan", "none"}
                else str(row.get("review_notes", "")).strip()
            ),
            "camera_motion": int(bool_field("camera_motion")),
        }
        current = self.current_point_boutlist_fields()
        incoming = {key: value for key, value in incoming.items() if key in row.index}
        scale_values = self.incoming_boutlist_scale(getattr(self.session, 'scale_calibration', None), incoming)
        incoming.pop('scale_calibration', None)
        incoming.pop('scale_px_per_cm', None)
        incoming.update(scale_values)
        changes = {key: value for key, value in incoming.items()
                   if not boutlist_values_equal(key, current.get(key), value)}
        lines = [
            f"{key}: {boutlist_text_value(current.get(key)) or '-'} -> {boutlist_text_value(value) or '-'}"
            for key, value in changes.items()
        ]
        if not lines:
            self.statusBar().showMessage(tr("Points information already matches the boutlist."), 4000)
            return
        answer = QMessageBox.question(
            self,
            tr("Update from boutlist?"),
            tr("Overwrite the current Points values with these boutlist values?\n\n") + tr("\n".join(lines)),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not self.prepare_for_annotation_edit():
            return

        try:
            self.begin_processing()
            if {'analysis_start_frame', 'analysis_end_frame'} & changes.keys():
                self.session.add_command(
                    EditCommand(
                        "set_window",
                        {
                            "start_frame": incoming.get("analysis_start_frame", current.get("analysis_start_frame")),
                            "end_frame": incoming.get("analysis_end_frame", current.get("analysis_end_frame")),
                        },
                        note="Sync Points from boutlist",
                    )
                )
            if 'capture_frame' in changes:
                previous_capture_frame=self.session.working_capture_frame
                self.session.add_command(EditCommand("set_capture", {"capture_frame": incoming["capture_frame"]}, note="Sync Points from boutlist"))
                self.preserve_manual_capture_alignment(previous_capture_frame)
            if {'nest_x_px', 'nest_y_px', 'hive_reference_frame'} & changes.keys():
                self.session.add_command(
                    EditCommand(
                        "set_hive",
                        {"x": incoming.get("nest_x_px", current.get("nest_x_px")),
                         "y": incoming.get("nest_y_px", current.get("nest_y_px")),
                         "frame": incoming.get("hive_reference_frame", current.get("hive_reference_frame"))},
                        note="Sync Points from boutlist",
                    )
                )
            incoming_calibration = normalize_calibration(
                incoming.get("scale_calibration"),
                incoming.get("scale_px_per_cm"),
            )
            incoming_scale = calibration_mean_scale(incoming_calibration, incoming.get("scale_px_per_cm"))
            if 'scale_calibration' in changes and math.isfinite(incoming_scale) and incoming_scale > 0:
                self.session.add_command(
                    EditCommand(
                        "set_scale_calibration",
                        {
                            "scale_calibration": calibration_to_json_value(incoming_calibration, incoming_scale),
                            "scale_px_per_cm": float(incoming_scale),
                            "scale_type": calibration_type(incoming_calibration),
                            "display": calibration_display_text(incoming_calibration),
                        },
                        note="Sync Points from boutlist",
                    )
                )
            info_values = {
                key: value
                for key, value in changes.items()
                if key in ("victim_id_at_capture", "captor_id_at_capture", "review_notes")
            }
            if info_values:
                self.session.add_command(
                    EditCommand(
                        "set_info_points",
                        {"values": info_values},
                        note="Sync Points from boutlist",
                    )
                )
            if 'camera_motion' in changes:
                self.apply_loaded_camera_enable_state(
                    bool(incoming["camera_motion"]),
                    record_change=True,
                    reason="Camera compensation enabled state synced from boutlist",
                )
            self.after_model_changed("Synced Points information from boutlist")
            self.update_point_buttons()
        except Exception as exc:
            QMessageBox.critical(self, tr("Boutlist sync failed"), tr(str(exc)))
        finally:
            self.end_processing()

    def boutlist_fields_for_command(self, command: EditCommand) -> dict[str, Any]:
        if command.op == "set_window":
            return {target: command.params[source] for source, target in
                    (("start_frame", "analysis_start_frame"), ("end_frame", "analysis_end_frame"))
                    if source in command.params}
        if command.op == "set_capture":
            fields={"capture_frame": command.params.get("capture_frame")}
            if hasattr(self,"match_trk_capture_spin") and self.match_trk_capture_spin.text().strip():
                fields["trk_capture_frame"]=float(self.match_trk_capture_spin.value())
            return fields
        if command.op == "set_hive":
            return {
                "nest_x_px": command.params.get("x"),
                "nest_y_px": command.params.get("y"),
                "hive_reference_frame": (command.params.get("frame", 1)
                    if all(math.isfinite(safe_float(command.params.get(key), math.nan)) for key in ('x','y')) else None),
            }
        if command.op == "set_scale":
            return {"scale_px_per_cm": command.params.get("scale_px_per_cm")}
        if command.op == "set_scale_calibration":
            return {
                "scale_px_per_cm": command.params.get("scale_px_per_cm"),
                "scale_calibration": command.params.get("scale_calibration"),
            }
        if command.op == "set_info_points":
            return {**dict(command.params.get("values", {}) or {}), 'info_points': self.compact_session_metadata()}
        if command.op == "set_info_events":
            return {'info_events': command.params.get('events', [])}
        return {}

    def prompt_update_boutlist_for_manual_metadata(self) -> None:
        if not hasattr(self, "match_capture_spin"):
            return
        self.prompt_update_boutlist_fields(
            self.current_manual_boutlist_fields(),
            reason="Manual-track timing/alignment parameters changed.",
        )

    def current_manual_boutlist_fields(self) -> dict[str, Any]:
        if not hasattr(self, "match_capture_spin"):
            return {}
        return {
            "capture_frame": int(self.match_capture_spin.value()),
            "trk_capture_frame": float(self.match_trk_capture_spin.value()) if self.match_trk_capture_spin.text().strip() else None,
            "trk_align_first_frame": int(self.match_trk_first_spin.value()),
            "trk_align_last_frame": int(self.match_trk_last_spin.value()),
            "trk_reverse": int(self.match_trk_reverse_check.isChecked()),
            "trk_fps": float(self.match_trk_fps_spin.value()),
            "frame_offset": int(self.match_shift_spin.value()),
            "x_offset": int(self.match_dx_spin.value()),
            "y_offset": int(self.match_dy_spin.value()),
        }

    def sync_manual_metadata_to_boutlist(self) -> None:
        if self.manual_bundle is None and self.manual_track_path is None:
            QMessageBox.information(self, tr("No manual track"), tr("Load a manual track file first."))
            return
        self.manual_metadata = self.manual_metadata_from_controls({**dict(self.session.metadata), **dict(self.manual_metadata)})
        self.prompt_update_boutlist_fields(
            self.current_manual_boutlist_fields(),
            reason="Manual-track timing/alignment parameters changed.",
            notify_no_changes=True,
        )

    def sync_manual_metadata_from_boutlist(self) -> None:
        path = getattr(self, "selected_boutlist_path", None) or self.configured_boutlist_path()
        if path is None:
            QMessageBox.information(
                self,
                tr("Boutlist unavailable"),
                tr("Set an existing default boutlist in Display > Boutlist fields first."),
            )
            return
        try:
            table = self.read_mapped_boutlist(path)
        except Exception as exc:
            QMessageBox.critical(self, tr("Boutlist read failed"), tr(str(exc)))
            return
        row_idx = self.locate_or_choose_current_boutlist_row(table)
        if row_idx is None:
            QMessageBox.information(
                self,
                tr("Bout not found"),
                tr("The current video/CSV could not be located in the configured boutlist."),
            )
            return
        row = table.loc[row_idx]
        incoming = {
            "capture_frame": safe_int(row.get("capture_frame"), 0) or 0,
            "trk_capture_frame": safe_float(row.get("trk_capture_frame"), None),
            "trk_align_first_frame": safe_int(row.get("trk_align_first_frame"), 0) or 0,
            "trk_align_last_frame": safe_int(row.get("trk_align_last_frame"), 0) or 0,
            "trk_reverse": int(self.metadata_bool(row.get("trk_reverse", 0))),
            "trk_fps": safe_float(row.get("trk_fps"), 0.0),
            "frame_offset": safe_int(row.get("frame_offset"), 0) or 0,
            "x_offset": safe_int(row.get("x_offset"), 0) or 0,
            "y_offset": safe_int(row.get("y_offset"), 0) or 0,
        }
        if not math.isfinite(float(incoming["trk_fps"])):
            incoming["trk_fps"] = 0.0
        current = self.current_manual_boutlist_fields()
        incoming = {key: value for key, value in incoming.items() if key in row.index}
        lines = [
            f"{key}: {boutlist_text_value(current.get(key)) or '-'} -> "
            f"{boutlist_text_value(value) or '-'}"
            for key, value in incoming.items()
            if not boutlist_values_equal(key, current.get(key), value)
        ]
        if not lines:
            self.statusBar().showMessage(
                tr("Manual-track alignment already matches the boutlist."),
                4000,
            )
            return
        answer = QMessageBox.question(
            self,
            tr("Update from boutlist?"),
            tr("Overwrite the current Alignment values with these boutlist "
            "values?\n\n") + tr("\n".join(lines)),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        incoming = {**current, **incoming}
        self.set_manual_metadata_controls(incoming)
        self.set_manual_alignment_controls(
            ManualAlignment(
                frame_shift=int(incoming["frame_offset"]),
                dx_px=float(incoming["x_offset"]),
                dy_px=float(incoming["y_offset"]),
            )
        )
        self.manual_metadata = self.manual_metadata_from_controls(
            {
                **dict(self.session.metadata),
                **dict(self.manual_metadata),
                **incoming,
            }
        )
        if self.manual_bundle is not None:
            self.preview_manual_alignment_from_controls()
        else:
            self.statusBar().showMessage(
                tr("Loaded manual-track Alignment values from boutlist."),
                5000,
            )

    def normalized_csv_keys(self, path: Path, df: pd.DataFrame | None = None) -> set[str]:
        stem = path.stem
        keys = {path.name.lower(), stem.lower()}
        for suffix in ["_detections_manual_merged", "_manual_merged", "_detections"]:
            if stem.lower().endswith(suffix):
                keys.add(stem[: -len(suffix)].lower())
        keys.add(infer_bout_id_from_csv(path, df).lower())
        keys.add(stem.split("__", 1)[0].lower())
        if df is not None and "bout_id" in df.columns:
            vals = df["bout_id"].dropna().astype(str).str.strip()
            keys.update(v.lower() for v in vals.tolist() if v)
        return keys

    def find_bout_metadata_for_csv(self, csv_path: Path, boutlist_path: Path, *, session=None) -> dict[str, Any]:
        table = self.read_mapped_boutlist(boutlist_path)
        if table.empty:
            return {}
        session = self.session if session is None else session
        df = session.base_df if not session.base_df.empty else None
        keys = self.normalized_csv_keys(csv_path, df)
        scored: list[tuple[int, dict[str, Any]]] = []
        for _, row in table.iterrows():
            score = 0
            det = str(row.get("detection_file", "")).strip()
            bout_id = bout_identifier(row)
            if det:
                det_path = Path(det)
                det_keys = self.normalized_csv_keys(det_path)
                if csv_path.name.lower() in det_keys or det_path.name.lower() == csv_path.name.lower():
                    score = max(score, 100)
                if keys & det_keys:
                    score = max(score, 80)
                if csv_path.stem.lower().startswith(det_path.stem.lower()) or det_path.stem.lower().startswith(csv_path.stem.lower()):
                    score = max(score, 60)
            if bout_id and (bout_id.lower() in keys or bout_id_matches_filename(bout_id, infer_bout_id_from_csv(csv_path, df))):
                score = max(score, 90)
            if score:
                metadata = {str(k): v for k, v in row.to_dict().items()}
                metadata["bout_id"] = bout_id
                scored.append((score, metadata))
        if not scored:
            return {}
        highest = max(score for score, _ in scored)
        matches = [metadata for score, metadata in scored if score == highest]
        return matches[0] if len(matches) == 1 else {}

    def infer_unique_metadata_from_loaded_csv(self, *, session=None) -> dict[str, Any]:
        session = self.session if session is None else session
        df = session.working_df
        stored = self.essential_metadata_from_mapping(getattr(session, 'annotation_metadata', {}))
        if df is None or df.empty:
            return stored
        compact: dict[str, Any] = {}
        if REVIEWER_METADATA_COLUMN in df.columns:
            for raw_value in df[REVIEWER_METADATA_COLUMN].dropna().tolist():
                text = str(raw_value).strip()
                if not text:
                    continue
                try:
                    payload = json.loads(text)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if not isinstance(payload, dict):
                    continue
                for key in REVIEWER_METADATA_KEYS:
                    value = payload.get(key)
                    if value is None or str(value).strip() == "":
                        continue
                    if key in {
                        "analysis_start_frame", "analysis_end_frame", "capture_frame",
                        "hive_x_px", "hive_y_px", "hive_reference_frame",
                        "victim_id_at_capture", "captor_id_at_capture",
                    }:
                        parsed = safe_int(value, None)
                    elif key in {"review_notes", "bout_id", "trial_id"}:
                        parsed = str(value)
                    else:
                        number = safe_float(value, math.nan)
                        parsed = float(number) if math.isfinite(number) else None
                    if parsed is not None:
                        compact[key] = parsed
                if "hive_x_px" in compact:
                    compact["nest_x_px"] = compact.pop("hive_x_px")
                if "hive_y_px" in compact:
                    compact["nest_y_px"] = compact.pop("hive_y_px")
                break
        if INFO_EVENTS_COLUMN in df.columns:
            for raw_value in df[INFO_EVENTS_COLUMN].dropna().tolist():
                text = str(raw_value).strip()
                if not text:
                    continue
                try:
                    events = json.loads(text)
                except (TypeError, ValueError, json.JSONDecodeError):
                    continue
                if isinstance(events, list):
                    compact["info_events"] = events
                    break
        if SCALE_CALIBRATION_COLUMN in df.columns:
            for raw_value in df[SCALE_CALIBRATION_COLUMN].dropna().tolist():
                text = str(raw_value).strip()
                if not text:
                    continue
                try:
                    compact["scale_calibration"] = json.loads(text)
                except (TypeError, ValueError, json.JSONDecodeError):
                    numeric = safe_float(text, math.nan)
                    if math.isfinite(numeric) and numeric > 0:
                        compact["scale_calibration"] = float(numeric)
                if "scale_calibration" in compact:
                    break
        if 'camera_anchor_keyframes' in df.columns:
            for text in df['camera_anchor_keyframes'].dropna():
                try:
                    payload = json.loads(str(text))
                except ValueError:
                    continue
                if isinstance(payload, dict):
                    compact['camera_anchor_keyframes'] = payload
                    break
        if compact:
            return {**stored, **compact}
        candidates = {
            "analysis_start_frame": ["analysis_start_frame", "start_frame"],
            "analysis_end_frame": ["analysis_end_frame", "end_frame"],
            "capture_frame": ["capture_frame"],
            "nest_x_px": ["nest_x_px", "hive_x_px", "hive_x"],
            "nest_y_px": ["nest_y_px", "hive_y_px", "hive_y"],
            "hive_reference_frame": ["hive_reference_frame"],
            "scale_px_per_cm": ["scale_px_per_cm"],
        }
        out: dict[str, Any] = {}
        for key, columns in candidates.items():
            for col in columns:
                if col not in df.columns:
                    continue
                values = df[col].dropna()
                values = values[values.astype(str).str.strip().ne("")]
                if values.empty:
                    continue
                numeric = pd.to_numeric(values, errors="coerce").dropna()
                if numeric.empty:
                    continue
                unique = sorted({float(v) for v in numeric.tolist() if math.isfinite(float(v))})
                if len(unique) == 1:
                    value = unique[0]
                    out[key] = int(round(value)) if math.isclose(value, round(value), abs_tol=1e-9) else float(value)
                    break
        return {**stored, **out}

    @staticmethod
    def essential_metadata_from_mapping(metadata: dict[str, Any] | None) -> dict[str, Any]:
        from core.boutlist_fields import JSON_FIELDS
        source = dict(metadata or {})
        for key in JSON_FIELDS:
            if isinstance(source.get(key), str):
                try:
                    source[key] = json.loads(source[key])
                except ValueError:
                    source.pop(key, None)
        points = source.get('info_points')
        if isinstance(points, dict):
            for key, value in points.items():
                if source.get(key) in (None, ''):
                    source[key] = value
        return {
            key: value
            for key, value in {
                "analysis_start_frame": source.get("analysis_start_frame"),
                "analysis_end_frame": source.get("analysis_end_frame"),
                "capture_frame": source.get("capture_frame"),
                "nest_x_px": source.get("nest_x_px", source.get("hive_x_px")),
                "nest_y_px": source.get("nest_y_px", source.get("hive_y_px")),
                "hive_reference_frame": source.get("hive_reference_frame"),
                "scale_px_per_cm": source.get("scale_px_per_cm"),
                "scale_calibration": source.get("scale_calibration"),
                "info_events": source.get("info_events"),
                "camera_anchor_keyframes": source.get("camera_anchor_keyframes"),
                "victim_id_at_capture": source.get("victim_id_at_capture"),
                "captor_id_at_capture": source.get("captor_id_at_capture"),
                "review_notes": source.get("review_notes"),
            }.items()
            if value is not None and str(value).strip() != ""
        }

    def verification_keys(self):
        from core.boutlist_fields import verification_field_names
        return verification_field_names(self.verification_types) | set(getattr(self.session, '_verification_fields', ()))

    def event_type_map(self):
        rows=getattr(self.session,'annotation_metadata',{}).get('event_types',[])
        saved={row['key']:row for row in rows if isinstance(row,dict) and 'key' in row}
        saved.update({row['key']:row for row in self.event_types})
        return saved

    def event_type_label(self,event):
        from core.type_catalog import event_label
        return event_label(event,{'event_types':self.event_type_map()})

    def compact_session_metadata(self) -> dict[str, Any]:
        values: dict[str, Any] = {
            "analysis_start_frame": self.session.working_analysis_start_frame,
            "analysis_end_frame": self.session.working_analysis_end_frame,
            "capture_frame": self.session.working_capture_frame,
            "hive_x_px": self.session.working_hive_x_px,
            "hive_y_px": self.session.working_hive_y_px,
            "scale_px_per_cm": self.session.scale_px_per_cm,
        }
        values.update(dict(getattr(self.session, "working_info_points", {}) or {}))
        payload: dict[str, Any] = {}
        for key, value in values.items():
            if value is None or key not in REVIEWER_METADATA_KEYS:
                continue
            if key in {
                "analysis_start_frame", "analysis_end_frame", "capture_frame",
                "hive_x_px", "hive_y_px", "hive_reference_frame",
                "victim_id_at_capture", "captor_id_at_capture",
            }:
                parsed = safe_int(value, None)
            elif key in {"review_notes", "bout_id", "trial_id"}:
                parsed = str(value).strip() or None
            else:
                number = safe_float(value, math.nan)
                parsed = float(number) if math.isfinite(number) else None
            if parsed is not None:
                payload[key] = parsed
        return payload

    def compact_scale_calibration(self) -> Any:
        """Return the authoritative compact Scale payload; scalar legacy scale remains in info_points."""
        return calibration_to_json_value(
            getattr(self.session, 'scale_calibration', None),
            getattr(self.session, "scale_px_per_cm", math.nan),
        )

    def compact_session_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for event in list(getattr(self.session, "working_info_events", []) or []):
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type", "")).strip()
            start = safe_int(event.get("start"), None)
            end = safe_int(event.get("end"), None)
            if not event_type or start is None or end is None:
                continue
            if start > end:
                start, end = end, start
            events.append({"type": event_type, "start": int(start), "end": int(end)})
        events.sort(
            key=lambda event: (
                int(event["start"]),
                int(event["end"]),
                str(event["type"]).casefold(),
            )
        )
        return events

    def active_info_event_labels(self, frame_id: int) -> list[str]:
        """Return stable, de-duplicated event labels active on one frame."""
        labels: list[str] = []
        seen: set[str] = set()
        frame_i = int(frame_id)
        for event in self.compact_session_events():
            if int(event["start"]) <= frame_i <= int(event["end"]):
                label = self.event_type_label(event)
                if label and label not in seen:
                    seen.add(label)
                    labels.append(label)
        return labels

    def refresh_active_info_event_hud(self) -> None:
        if not hasattr(self, "canvas"):
            return
        self.canvas.overlay_video_info["active_events"] = self.active_info_event_labels(
            int(self.current_frame)
        )
        self.canvas.update()

    def sync_compact_session_metadata_for_save(self) -> None:
        if self.session.working_df is None or self.session.working_df.empty:
            return
        self._track_table_refresh_key = None
        payload_text = json.dumps(
            self.compact_session_metadata(),
            ensure_ascii=True,
            separators=(",", ":"),
        )
        out = self.session.working_df
        if OBSOLETE_REVIEWER_METADATA_COLUMN in out.columns:
            out = out.drop(columns=[OBSOLETE_REVIEWER_METADATA_COLUMN])
            self.session.working_df = out
        if REVIEWER_METADATA_COLUMN not in out.columns:
            out[REVIEWER_METADATA_COLUMN] = pd.Series("", index=out.index, dtype=object)
        else:
            out[REVIEWER_METADATA_COLUMN] = out[REVIEWER_METADATA_COLUMN].astype(object)
            out.loc[:, REVIEWER_METADATA_COLUMN] = ""
        out.at[out.index[0], REVIEWER_METADATA_COLUMN] = payload_text
        events_text = json.dumps(
            self.compact_session_events(),
            ensure_ascii=True,
            separators=(",", ":"),
        )
        if INFO_EVENTS_COLUMN not in out.columns:
            out[INFO_EVENTS_COLUMN] = pd.Series("", index=out.index, dtype=object)
        else:
            out[INFO_EVENTS_COLUMN] = out[INFO_EVENTS_COLUMN].astype(object)
            out.loc[:, INFO_EVENTS_COLUMN] = ""
        out.at[out.index[0], INFO_EVENTS_COLUMN] = events_text
        scale_payload = self.compact_scale_calibration()
        scale_text = compact_scale_json(scale_payload) if scale_payload is not None else ""
        if SCALE_CALIBRATION_COLUMN not in out.columns:
            out[SCALE_CALIBRATION_COLUMN] = pd.Series("", index=out.index, dtype=object)
        else:
            out[SCALE_CALIBRATION_COLUMN] = out[SCALE_CALIBRATION_COLUMN].astype(object)
            out.loc[:, SCALE_CALIBRATION_COLUMN] = ""
        if scale_text:
            out.at[out.index[0], SCALE_CALIBRATION_COLUMN] = scale_text
        self.session.original_columns = [
            col for col in self.session.original_columns
            if str(col) not in {
                REVIEWER_METADATA_COLUMN,
                INFO_EVENTS_COLUMN,
                SCALE_CALIBRATION_COLUMN,
                OBSOLETE_REVIEWER_METADATA_COLUMN,
            }
        ]
        self.session.original_columns.append(REVIEWER_METADATA_COLUMN)
        self.session.original_columns.append(INFO_EVENTS_COLUMN)
        self.session.original_columns.append(SCALE_CALIBRATION_COLUMN)

    @staticmethod
    def incoming_boutlist_scale(current_calibration: Any, values: dict[str, Any]) -> dict[str, Any]:
        """A representative scalar cannot replace calibration evidence or a spatial model."""
        calibration = normalize_calibration(values.get('scale_calibration'))
        if calibration is None:
            calibration = normalize_calibration(values.get('scale_calibration'), values.get('scale_px_per_cm'))
        if isinstance(current_calibration, dict) and not isinstance(calibration, dict):
            return {}
        scale = calibration_mean_scale(calibration)
        if not math.isfinite(scale) or scale <= 0:
            return {}
        return {'scale_calibration': calibration_to_json_value(calibration), 'scale_px_per_cm': scale}

    def resolve_metadata_conflicts(self, csv_meta: dict[str, Any], override: dict[str, Any] | None) -> dict[str, Any]:
        resolved = dict(csv_meta)
        if not override:
            return resolved
        override_clean = {str(k): v for k, v in override.items() if v is not None}
        current_calibration = normalize_calibration(csv_meta.get('scale_calibration'), csv_meta.get('scale_px_per_cm'))
        scale_values = self.incoming_boutlist_scale(current_calibration, override_clean)
        for key in ('scale_calibration', 'scale_px_per_cm'):
            override_clean.pop(key, None)
        override_clean.update(scale_values)
        comparison = dict(csv_meta)
        if current_calibration is not None:
            comparison['scale_calibration'] = calibration_to_json_value(current_calibration)
        conflicts = []
        for key, value in list(override_clean.items()):
            if key == 'scale_px_per_cm' or key not in comparison:
                continue
            a = boutlist_field_text(key, comparison.get(key))
            b = boutlist_field_text(key, value)
            if boutlist_values_equal(key, comparison.get(key), value):
                # Keep the annotation's original precision when values agree.
                override_clean.pop(key, None)
                if key == 'scale_calibration':
                    override_clean.pop('scale_px_per_cm', None)
            elif a and b:
                conflicts.append((key, a, b))
        if conflicts:
            lines = "\n".join(f"{key}: Annotation={csv_value}, boutlist={bout_value}" for key, csv_value, bout_value in conflicts)
            answer = QMessageBox.question(
                self,
                tr("Metadata conflict"),
                tr('Annotation metadata and boutlist metadata differ.\n\n{v0}\n\nUse boutlist values? Choose No to keep annotation values.', v0=(lines)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.No:
                for key, _csv_value, _bout_value in conflicts:
                    override_clean.pop(key, None)
                    if key == 'scale_calibration':
                        override_clean.pop('scale_px_per_cm', None)
        resolved.update(override_clean)
        calibration = normalize_calibration(resolved.get('scale_calibration'), resolved.get('scale_px_per_cm'))
        if isinstance(calibration, dict):
            resolved['scale_px_per_cm'] = calibration_mean_scale(calibration)
        return resolved

    def refresh_hive_axis_preview(self) -> None:
        point = None
        if self.setting_hive:
            cursor = getattr(self, '_hive_preview_cursor', None)
            following = not getattr(self, '_hive_preview_fixed', False) and cursor is not None
            point = cursor if following else getattr(self, '_hive_point_draft', None)
            if point is not None and all(math.isfinite(safe_float(value, math.nan)) for value in point):
                if not following:
                    frame = getattr(self, '_hive_reference_frame_draft', self.current_frame)
                    point = self.camera_canvas_transform_point(
                        self.camera_reference_matrix(frame, expanded=False), *point)
                if point is not None:
                    point = self.canvas.source_to_display_float(*point)
            else:
                point = None
        self.canvas.set_axis_preview_point(point)

    def update_point_buttons(self) -> None:
        if not hasattr(self, "set_point_check"):
            return
        if not self.goto_point_check.isChecked() and not self.set_point_check.isChecked():
            self.goto_point_check.setChecked(True)
        if not self.set_point_check.isChecked():
            self.setting_hive = False
            self.setting_identity_point = None
            self.canvas.allow_outside_click = False
            for button in (self.hive_btn, self.captor_point_btn, self.victim_point_btn):
                button.setChecked(False)
        self.refresh_hive_axis_preview()
        if hasattr(self, "point_scale_edit"):
            self.point_scale_edit.setReadOnly(not self.scale_edit_active)
            if not self.scale_edit_active and not self.point_scale_edit.hasFocus():
                self.set_scale_field_text(self.current_committed_scale_calibration())
        if hasattr(self, "apply_point_scale_btn"):
            self.apply_point_scale_btn.blockSignals(True)
            self.apply_point_scale_btn.setChecked(bool(self.scale_edit_active))
            self.apply_point_scale_btn.setText(tr("Apply" if self.scale_edit_active else "Changes"))
            self.apply_point_scale_btn.blockSignals(False)
        if hasattr(self, "add_scale_bar_btn"):
            self.add_scale_bar_btn.setEnabled(bool(self.scale_edit_active))

        def frame_text(value: Any) -> str:
            frame = safe_int(value, None)
            return str(frame) if frame is not None and frame > 0 else "-"

        def hive_text() -> str:
            draft = getattr(self, '_hive_point_draft', None) if self.setting_hive else self.hive_point_in_reference()
            if draft is None:
                return '-, -'
            hx = safe_float(draft[0], math.nan)
            hy = safe_float(draft[1], math.nan)
            if not (math.isfinite(hx) and math.isfinite(hy)):
                return "-, -"
            return f"{int(round(hx))}, {int(round(hy))}"

        self.set_start_btn.setText(tr(frame_text(self.session.working_analysis_start_frame)))
        self.set_end_btn.setText(tr(frame_text(self.session.working_analysis_end_frame)))
        self.capture_btn.setText(tr(frame_text(self.session.working_capture_frame)))
        points = dict(getattr(self.session, "working_info_points", {}) or {})
        identity_key = getattr(self, 'setting_identity_point', None)
        if identity_key:
            points[identity_key] = getattr(self, '_identity_point_draft', None)
        self.captor_point_btn.setText(
            tr(display_track_id(points.get('captor_id_at_capture')) if safe_int(points.get('captor_id_at_capture'), None) is not None else '-')
        )
        self.victim_point_btn.setText(
            tr(display_track_id(points.get('victim_id_at_capture')) if safe_int(points.get('victim_id_at_capture'), None) is not None else '-')
        )
        if hasattr(self, "review_notes_edit") and not self.review_notes_edit.hasFocus():
            self.review_notes_edit.setText(str(points.get("review_notes", "") or ""))
        self.hive_btn.setText(tr(hive_text()))
        for name in self.point_value_labels:
            button = getattr(self, name)
            button.setToolTip(tr(button.text()))
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(button.text()) + 12)
        if hive_text() != '-, -':
            frame = (getattr(self, '_hive_reference_frame_draft', self.current_frame)
                     if self.setting_hive else self.session.working_info_points.get('hive_reference_frame', '?'))
            self.hive_btn.setToolTip(f"{hive_text()} (Frame={frame})")
        blocked = self.save_target_only_check.blockSignals(True)
        self.save_target_only_check.setChecked(bool(self.save_target_only))
        self.save_target_only_check.blockSignals(blocked)

    def commit_info_points(self, values: dict[str, Any], *, note: str) -> bool:
        current = dict(getattr(self.session, "working_info_points", {}) or {})
        changed = {
            str(key): value
            for key, value in dict(values).items()
            if current.get(str(key)) != value
        }
        if not changed or not self.prepare_for_annotation_edit():
            return False
        command = EditCommand("set_info_points", {"values": changed}, note=note)
        self.session.add_command(command)
        self.after_model_changed(note, command=command)
        self.prompt_update_boutlist_fields(self.boutlist_fields_for_command(command), reason=note, include_empty=True)
        return True

    def commit_review_notes(self) -> None:
        if hasattr(self, "review_notes_edit"):
            self.commit_info_points(
                {"review_notes": self.review_notes_edit.text().strip() or None},
                note="Update review notes",
            )

    def handle_identity_point(self, key: str) -> None:
        button = self.captor_point_btn if key == "captor_id_at_capture" else self.victim_point_btn
        other = self.victim_point_btn if button is self.captor_point_btn else self.captor_point_btn
        if self.set_point_check.isChecked():
            if getattr(self, 'setting_identity_point', None) == key:
                value = getattr(self, '_identity_point_draft', None)
                self.setting_identity_point = None
                self.commit_info_points({key: value}, note=f"{'Clear' if value is None else 'Set'} {key}")
                self.update_point_buttons()
                return
            if not button.isChecked():
                return
            other.blockSignals(True)
            other.setChecked(False)
            other.blockSignals(False)
            self.setting_hive = False
            self.hive_btn.setChecked(False)
            self.canvas.allow_outside_click = False
            self.setting_identity_point = key
            selected = set(int(value) for value in self.selected_track_ids)
            self._identity_point_draft = next(iter(selected)) if len(selected) == 1 else safe_int(
                self.session.working_info_points.get(key), None)
            self.update_point_buttons()
            self.statusBar().showMessage(help_message('points.identity_pick'), 5000)
            return
        button.blockSignals(True)
        button.setChecked(False)
        button.blockSignals(False)
        track_id = safe_int(getattr(self.session, "working_info_points", {}).get(key), None)
        if track_id is None:
            QMessageBox.information(self, tr("Point not set"), tr('{v0} is not set.', v0=(key)))
            return
        self.id_edit.setText(display_track_id(track_id))
        self.jump_select_id()

    def confirm_point_edit(self, command, clear_command) -> bool:
        box = QMessageBox(self)
        box.setWindowTitle(tr('Confirm edit'))
        box.setText(self.session.preview_command(command,translate=tr) + tr('\n\nApply this command?'))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        clear = box.addButton(tr('Clear'), QMessageBox.ButtonRole.DestructiveRole)
        set_help(clear, help_message('points.clear'))
        box.setDefaultButton(QMessageBox.StandardButton.Yes)
        box.exec()
        if box.clickedButton() is clear:
            command = clear_command
        elif box.clickedButton() is None or box.standardButton(box.clickedButton()) != QMessageBox.StandardButton.Yes:
            return False
        return self.confirm_and_apply(command, confirm=False)

    def normalized_info_events(self) -> list[dict[str, Any]]:
        return self.compact_session_events()

    def commit_info_events(self, events: list[dict[str, Any]], *, note: str) -> bool:
        normalized: list[dict[str, Any]] = []
        for event in events:
            event_type = str(event.get("type", "")).strip()
            start = safe_int(event.get("start"), None)
            end = safe_int(event.get("end"), None)
            if not event_type or start is None or end is None:
                continue
            start = max(1, min(int(start), int(self.session.max_frame)))
            end = max(1, min(int(end), int(self.session.max_frame)))
            if start > end:
                start, end = end, start
            normalized.append({"type": event_type, "start": start, "end": end})
        normalized.sort(
            key=lambda event: (
                int(event["start"]),
                int(event["end"]),
                str(event["type"]).casefold(),
            )
        )
        previous = self.normalized_info_events()
        if normalized == previous or not self.prepare_for_annotation_edit():
            return False
        from collections import Counter
        definitions = self.event_type_map()
        def changed(items, other):
            counts = Counter((event["type"],event["start"],event["end"]) for event in other)
            result = []
            for event in items:
                key = event["type"],event["start"],event["end"]
                if counts[key]:
                    counts[key] -= 1
                else:
                    definition = definitions.get(event["type"],{})
                    result.append({**event,"name":definition.get("name",event["type"])})
            return result
        changes = {"before":changed(previous,normalized),"after":changed(normalized,previous)}
        ranges = normalize_frame_ranges([(event["start"],event["end"])
            for items in changes.values() for event in items])
        command = EditCommand("set_info_events", {"events": normalized, "ranges":ranges,
            "_event_changes":changes}, note=note)
        self.session.add_command(command)
        self.after_lightweight_metadata_changed(note, command)
        return True

    def selected_info_event_columns(self) -> list[int]:
        if not hasattr(self, "info_events_table"):
            return []
        return sorted({index.column() for index in self.info_events_table.selectedIndexes()})

    def select_info_event_columns(self, columns: Iterable[int]) -> None:
        if not hasattr(self, "info_events_table"):
            return
        table = self.info_events_table
        wanted = sorted({int(column) for column in columns})
        table.clearSelection()
        current_item: QTableWidgetItem | None = None
        for column in wanted:
            if not (0 <= column < table.columnCount()):
                continue
            for row in range(table.rowCount()):
                item = table.item(row, column)
                if item is not None:
                    item.setSelected(True)
                    if current_item is None:
                        current_item = item
        if current_item is not None:
            table.setCurrentItem(current_item, QItemSelectionModel.SelectionFlag.NoUpdate)

    def update_info_events_table(self, *, preserve_columns: Iterable[int] | None = None) -> None:
        if not hasattr(self, "info_events_table"):
            return
        if preserve_columns is None:
            preserve_columns = self.selected_info_event_columns()
        events = self.normalized_info_events()
        table = self.info_events_table
        table.blockSignals(True)
        table.clearContents()
        table.setColumnCount(len(events))
        table.setHorizontalHeaderLabels([str(index + 1) for index in range(len(events))])
        for column, event in enumerate(events):
            event_type = str(event["type"])
            type_item = QTableWidgetItem(self.event_type_label(event) or event_type)
            type_item.setToolTip(self.event_type_map().get(event_type,{}).get('tip') or type_item.text())
            type_item.setData(
                Qt.ItemDataRole.ForegroundRole,
                QColor(self.event_type_map().get(event_type,{}).get('color','#A0A0A0')),
            )
            table.setItem(0, column, type_item)
            frame_text = str(event["start"]) if event["start"] == event["end"] else f"{event['start']}-{event['end']}"
            table.setItem(1, column, QTableWidgetItem(frame_text))
            table.setColumnWidth(column, table._shared_column_width)
        table.blockSignals(False)
        self.select_info_event_columns(preserve_columns)
        self.info_event_selection_changed()
        self._info_event_center_key = None
        self.update_info_event_focus(center=False)

    def update_info_event_focus(self, *, center: bool = True, force_center: bool = False) -> None:
        if not hasattr(self, "info_events_table"):
            return
        table = self.info_events_table
        events = self.normalized_info_events()
        active_columns = tuple(
            column
            for column, event in enumerate(events)
            if int(event["start"]) <= int(self.current_frame) <= int(event["end"])
        )
        if active_columns != self._info_event_bold_columns:
            active_set = set(active_columns)
            for column in range(table.columnCount()):
                active = column in active_set
                for row in range(table.rowCount()):
                    item = table.item(row, column)
                    if item is not None:
                        font = item.font()
                        font.setBold(active)
                        item.setFont(font)
            self._info_event_bold_columns = active_columns
        if not center or not events:
            return
        selected=self.selected_info_event_columns()
        focus_columns = selected or list(active_columns)
        if selected:
            focus_key=("selected",*selected)
        elif focus_columns:
            focus_key: tuple[Any, ...] = ("active", *focus_columns)
        else:
            previous_column = next(
                (
                    column
                    for column in range(len(events) - 1, -1, -1)
                    if int(events[column]["end"]) < int(self.current_frame)
                ),
                None,
            )
            following_column = next(
                (
                    column
                    for column, event in enumerate(events)
                    if int(event["start"]) > int(self.current_frame)
                ),
                None,
            )
            focus_columns = [
                column
                for column in (previous_column, following_column)
                if column is not None
            ]
            focus_key = (
                "between",
                -1 if previous_column is None else int(previous_column),
                -1 if following_column is None else int(following_column),
            )
        if not focus_columns or (not force_center and focus_key == self._info_event_center_key):
            return
        header = table.horizontalHeader()
        left = min(header.sectionPosition(column) for column in focus_columns)
        right = max(
            header.sectionPosition(column) + header.sectionSize(column)
            for column in focus_columns
        )
        scroll = table.horizontalScrollBar()
        target = int(round((float(left) + float(right)) / 2.0 - table.viewport().width() / 2.0))
        scroll.setValue(max(scroll.minimum(), min(scroll.maximum(), target)))
        self._info_event_center_key = focus_key

    def info_event_cell_clicked(self, _row: int, column: int) -> None:
        events = self.normalized_info_events()
        if not (0 <= int(column) < len(events)):
            return
        event = events[int(column)]
        combo_index = self.info_event_type_combo.findData(event["type"])
        if combo_index >= 0:
            self.info_event_type_combo.blockSignals(True)
            self.info_event_type_combo.setCurrentIndex(combo_index)
            self.info_event_type_combo.blockSignals(False)

    def info_event_cell_double_clicked(self, row: int, column: int) -> None:
        events=self.normalized_info_events()
        if 0 <= column < len(events):
            self.select_info_event_columns([column])
            event=events[column]
            target=max(int(event["start"]),min(int(self.current_frame),int(event["end"])))
            self.sync_video_to_frame(target,update_panels=True)

    def info_event_selection_changed(self) -> None:
        if not hasattr(self,"slider"):
            return
        events=self.normalized_info_events()
        self.slider.selected_event_ranges={
            (int(events[column]["start"]),int(events[column]["end"]),str(events[column]["type"]))
            for column in self.selected_info_event_columns() if column < len(events)}
        self.slider.update()
        if self.selected_info_event_columns():
            self.update_info_event_focus(center=True,force_center=True)
        else:
            self._info_event_center_key=None

    def info_event_item_changed(self, item: QTableWidgetItem) -> None:
        column = int(item.column())
        events = self.normalized_info_events()
        if not (0 <= column < len(events)):
            return
        if item.row() == 0:
            text = item.text().strip()
            event_type = next((row['key'] for row in self.event_types if row['enabled'] and text in (row['key'],row['name'])), '')
            if not event_type:
                self.update_info_events_table(preserve_columns=[column])
                return
            events[column]["type"] = event_type
        else:
            try:
                ranges = self.session.make_ranges(
                    item.text(),
                    current_frame=self.current_frame,
                    default_all=False,
                )
            except Exception:
                ranges = []
            if len(ranges) != 1:
                self.update_info_events_table(preserve_columns=[column])
                return
            events[column]["start"], events[column]["end"] = ranges[0]
        self.commit_info_events(events, note="Edit information event")

    def info_event_type_changed(self, _index: int) -> None:
        columns = self.selected_info_event_columns()
        if not columns:
            return
        events = self.normalized_info_events()
        event_type = str(self.info_event_type_combo.currentData() or "")
        for column in columns:
            if 0 <= column < len(events):
                events[column]["type"] = event_type
        self.commit_info_events(events, note="Change information event type")

    def set_selected_info_event_boundary(self, which: str) -> None:
        columns = self.selected_info_event_columns()
        events = self.normalized_info_events()
        selected_keys: list[tuple[str, int, int]] = []
        if not columns:
            event_type = str(self.info_event_type_combo.currentData() or '')
            if not event_type:
                return
            event = {"type": event_type, "start": int(self.current_frame), "end": int(self.current_frame)}
            events.append(event)
            selected_keys.append((event_type, int(self.current_frame), int(self.current_frame)))
        else:
            for column in columns:
                if 0 <= column < len(events):
                    events[column][which] = int(self.current_frame)
                    start = min(int(events[column]["start"]), int(events[column]["end"]))
                    end = max(int(events[column]["start"]), int(events[column]["end"]))
                    selected_keys.append((str(events[column]["type"]), start, end))
        if not self.commit_info_events(events, note=f"Set information event {which}"):
            return
        if which == "end":
            self.info_events_table.clearSelection()
            return
        normalized = self.normalized_info_events()
        remaining = list(selected_keys)
        selected_columns: list[int] = []
        for column, event in enumerate(normalized):
            key = (str(event["type"]), int(event["start"]), int(event["end"]))
            if key in remaining:
                selected_columns.append(column)
                remaining.remove(key)
        self.select_info_event_columns(selected_columns)
        self.update_info_event_focus(center=True, force_center=True)

    def delete_selected_info_events(self) -> None:
        columns = set(self.selected_info_event_columns())
        if columns:
            events = [event for index, event in enumerate(self.normalized_info_events()) if index not in columns]
            self.select_info_event_columns([])
            if not self.commit_info_events(events, note="Delete information event"):
                self.select_info_event_columns(columns)

    def show_review_verification_dialog(self, *, after_save: bool = False) -> bool:
        from datetime import date
        from html import escape

        if self.annotation_commit_busy() or (not after_save and self.csv_save_thread is not None):
            return False
        self._review_submission = None
        review_target = getattr(self.session, 'review_queue_target', None)
        if review_target is not None:
            path = review_target[1] or self.configured_boutlist_path()
            from ui.review_queue import validate_active_review
            try:
                review_source = validate_active_review(self)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, tr('Boutlist update failed'), tr(str(exc)))
                return False
        elif getattr(self, '_bout_is_open', True):
            path = getattr(self, 'selected_boutlist_path', None) or self.configured_boutlist_path()
        elif self.session.csv_path is not None or self.session.video_path is not None:
            # Close retains the previous row for the next Select bout session.
            self.selected_boutlist_path = None
            self.selected_boutlist_row_index = None
            self.selected_boutlist_row_snapshot = None
            path = self.configured_boutlist_path()
        else:
            path = None
        row_idx, snapshot = None, {}
        if path is not None and Path(path).is_file():
            path = Path(path).resolve()
            try:
                table = self.read_mapped_boutlist(path)
                if review_target is not None and review_target[1] is None:
                    # A standalone queue must not write to a row guessed by name.
                    from app.config import resolve_boutlist_path
                    matches = [int(index) for index, value in table.get('detection_file', {}).items()
                               if resolve_boutlist_path(value, path) == review_source]
                    if len(matches) == 1:
                        row_idx = matches[0]
                else:
                    row_idx = self.locate_or_choose_current_boutlist_row(table, allow_changed=True)
            except (OSError, ValueError) as exc:
                self.statusBar().showMessage(tr(str(exc)), 6000)
            if row_idx is not None:
                snapshot = table.loc[row_idx].to_dict()
                self.selected_boutlist_path = path
                self.selected_boutlist_row_index = row_idx
                self.selected_boutlist_row_snapshot = snapshot
                self._bout_is_open = True

        definitions = [row for row in self.verification_types if row['enabled']]
        writable = {
            row['key'] for row in definitions
            if row['sync'] and self._boutlist_field_mapping.get(row['key']) and row['key'] in snapshot
        }
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Verify review status"))
        layout = QVBoxLayout(dialog)
        layout.setSpacing(4)
        if definitions and not writable:
            if row_idx is not None:
                message = tr("Verification needs Sync and an existing Boutlist column.")
            elif review_target is not None:
                message = tr("Link a Boutlist or set one with a unique row for this annotation file to save verification.")
            else:
                message = tr("Open or select a Boutlist row to save verification.")
            note=QLabel(message)
            note.setWordWrap(True)
            layout.addWidget(note)
        target = snapshot or (review_target[0] if review_target is not None else {})
        phase = str(target.get('phase', ''))
        title = QLabel(f"{target.get('trial_id') or target.get('bout_id', '')}  {phase}".strip() or tr("Annotation file"))
        title.setWordWrap(True)
        layout.addWidget(title)
        if snapshot:
            layout.addWidget(QLabel(tr("Analysis frames") + f"  {snapshot.get('analysis_start_frame','?')} - {snapshot.get('analysis_end_frame','?')}"))
        form=QFormLayout()
        form.setVerticalSpacing(16)
        form.setHorizontalSpacing(12)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignTop)
        layout.addLayout(form)
        readers={}
        for row in definitions:
            key=row['key']
            kind=row.get('kind','checkbox')
            value=review_value(snapshot.get(key, ''),kind)
            if kind=='checkbox':
                widget=QCheckBox()
                widget.setChecked(value)
                readers[key]=widget.isChecked
            elif kind=='dropdown':
                widget=QComboBox()
                widget.addItem(row.get('empty_label') or tr('Not reviewed'),'')
                choices=[option.strip() for option in row['options'].split('|')]
                labels=row['option_labels'].split('|') if row.get('option_labels') else choices
                aliases={'True':'1','False':'0','1.0':'1','0.0':'0'}
                if value not in choices and aliases.get(value) in choices:
                    value=aliases[value]
                for option,label in zip(choices,labels):
                    widget.addItem(label,option)
                if value and widget.findData(value)<0:
                    widget.addItem(value,value)
                widget.setCurrentIndex(max(0,widget.findData(value)))
                readers[key]=widget.currentData
            else:
                widget=QLineEdit()
                if key=='review_date' and not value:
                    value=date.today().isoformat()
                if key=='reviewer' and not value:
                    value=str(self.settings.value('review/last_reviewer',''))
                widget.setText(value)
                readers[key]=widget.text
            widget.setObjectName('review_field_'+key)
            widget.setEnabled(key in writable)
            widget.setFixedWidth(160)
            widget.setToolTip(row.get('tip') or row['question'])
            label=QLabel('<p style="margin:0;line-height:100%">'+escape(row['question']).replace('\n','<br>')+'</p>')
            label.setTextFormat(Qt.TextFormat.RichText)
            label.setWordWrap(True)
            label.setMinimumWidth(320)
            label.setMaximumWidth(340)
            label.setToolTip(row.get('tip') or row['question'])
            label.setAccessibleName(row['question'])
            widget.setAccessibleName(row['question'])
            form.addRow(label,widget)
        buttons=QDialogButtonBox()
        confirm=buttons.addButton(tr('Confirm review'),QDialogButtonBox.ButtonRole.AcceptRole)
        confirm.clicked.connect(dialog.accept)
        skip=buttons.addButton(tr('Skip review'),QDialogButtonBox.ButtonRole.ActionRole)
        skip.clicked.connect(lambda:dialog.done(2))
        buttons.addButton(tr('Back'),QDialogButtonBox.ButtonRole.RejectRole).clicked.connect(dialog.reject)
        layout.addWidget(buttons)
        def validate_form():
            for row in definitions:
                if row['key'] in writable and row.get('kind')=='dropdown':
                    value=readers[row['key']]()
                    if value and value not in row['options'].split('|'):
                        QMessageBox.warning(dialog,tr('Review details'),tr('Choose a configured value or Not reviewed.'))
                        return
            if any(readers[k]() not in ('',None) for k in ('response_qc_pass','spatial_qc_pass') if k in writable):
                try:
                    if 'review_date' in writable:
                        value=str(readers['review_date']()).strip()
                        parsed=date.fromisoformat(value)
                        if parsed.isoformat()!=value:
                            raise ValueError()
                    if 'reviewer' in writable and not str(readers['reviewer']()).strip():
                        raise ValueError()
                except ValueError:
                    QMessageBox.warning(dialog,tr('Review details'),tr('Enter reviewer initials and a date in YYYY-MM-DD format.'))
                    return
            dialog.accept()
        confirm.clicked.disconnect(dialog.accept)
        confirm.clicked.connect(validate_form)
        confirm.setEnabled(bool(writable))
        default_button = confirm if writable else skip
        default_button.setDefault(True)
        default_button.setFocus(Qt.FocusReason.OtherFocusReason)
        dialog.resize(540,dialog.sizeHint().height())
        result=dialog.exec()
        if result==2:
            return True
        if result!=QDialog.DialogCode.Accepted:
            return False
        values = {key: read() for key, read in readers.items() if key in writable}
        if not values:
            return True
        if values.get('reviewer'):
            self.settings.setValue('review/last_reviewer', values['reviewer'])
        submission = (self.session, getattr(self.session, '_document_generation', 0), path, row_idx,
                      values, self._annotation_revision, {key: snapshot[key] for key in values})
        if after_save:
            self._review_submission = submission
            return True
        return self.prompt_update_boutlist_fields(values, reason="Confirmed verification",
                                                  include_empty=True, saved_review=submission)
