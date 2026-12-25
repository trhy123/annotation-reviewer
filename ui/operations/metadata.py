from __future__ import annotations
from app.i18n import tr
from ui.help_text import help_message, set_help
from PySide6.QtCore import QItemSelectionModel, QSignalBlocker
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from core.type_catalog import review_value
from PySide6.QtWidgets import QAbstractItemView, QLineEdit, QComboBox, QFormLayout, QHBoxLayout
from shiboken6 import isValid
from ui.tables import HorizontalScrollTable
from ui.widgets import QCheckBox
from ui.widgets import QDialog
from ui.widgets import QDialogButtonBox
from ui.widgets import QLabel
from ui.widgets import QMessageBox
from ui.widgets import QPushButton
from PySide6.QtWidgets import QTableWidgetItem
from PySide6.QtWidgets import QVBoxLayout
from matching.manual_track_matching import DEFAULT_VIDEO_REFERENCE, ManualAlignment, normalize_video_reference
from pathlib import Path
from core.reviewer_core import EditCommand
from core.reviewer_core import bout_id_matches_filename
from core.reviewer_core import bout_identifier
from core.reviewer_core import display_track_id
from core.reviewer_core import infer_bout_id_from_annotation
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int, normalize_frame_ranges
from core.scale_calibration import calibration_display_text
from core.scale_calibration import calibration_mean_scale
from core.scale_calibration import calibration_to_json_value
from core.scale_calibration import calibration_type
from core.scale_calibration import compact_json as compact_scale_json
from core.scale_calibration import declared_uniform_scale, normalize_calibration
from typing import Any
from typing import Iterable
import json
import math
import pandas as pd
from app.config import boutlist_field_text, boutlist_text_value, boutlist_values_equal, canonical_boutlist_value
from app.constants import INFO_EVENTS_COLUMN, OBSOLETE_REVIEWER_METADATA_COLUMN, REVIEWER_METADATA_COLUMN, REVIEWER_METADATA_KEYS, SCALE_CALIBRATION_COLUMN
from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS, annotation_metadata_with_points


class OperationsMetadataMixin:
    def sync_markers_to_boutlist(self) -> None:
        path = getattr(self, 'selected_boutlist_path', None) or self.configured_boutlist_path()
        if path is None:
            QMessageBox.information(self, tr("Boutlist unavailable"), tr("Set an existing default boutlist in Display > Boutlist fields first."))
            return
        if self.scale_edit_active:
            QMessageBox.information(self, tr("Scale edit pending"), tr("Apply or cancel the current Scale calibration changes before syncing to the boutlist."))
            return
        try:
            table = self.read_mapped_boutlist(path)
        except Exception as exc:
            QMessageBox.critical(self, tr('Boutlist read failed'), tr(str(exc)))
            return
        missing = self.missing_marker_columns(table.columns)
        if missing:
            QMessageBox.information(self, tr('Boutlist fields unavailable'), missing)
        fields = self.current_marker_boutlist_fields()
        self.prompt_update_boutlist_fields(
            {key: value for key, value in fields.items() if key in table.columns},
            reason=tr("Sync markers to the Boutlist."),
            notify_no_changes=True,
            include_empty=True,
        )

    def sync_markers_from_boutlist(self) -> None:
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
        current = self.current_marker_boutlist_fields()
        incoming = {key: value for key, value in incoming.items() if key in row.index}
        marker_values, invalid = self.read_marker_boutlist_values(row)
        hive_keys = ('nest_x_px', 'nest_y_px', 'hive_reference_frame')
        if 'hive' not in marker_values and any(
                key in incoming and not boutlist_values_equal(key, current.get(key), incoming[key])
                for key in hive_keys):
            x, y, placement = (incoming.get(key, current.get(key)) for key in hive_keys)
            marker_values['hive'] = dict(x=x, y=y, frame=placement or self.current_frame) if x is not None and y is not None else None
        for key in hive_keys:
            incoming.pop(key, None)
        missing = self.missing_marker_columns(row.index)
        if missing or invalid:
            QMessageBox.information(self, tr('Boutlist fields unavailable'),
                                    '\n\n'.join(text for text in (missing, invalid) if text))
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
        from core.markers import marker_text, marker_value

        marker_values = {key: value for key, value in marker_values.items()
                         if marker_value(self.session, key) != value}
        lines.extend(f"{key}: {marker_text(marker_value(self.session, key)) or '-'} -> {marker_text(value) or '-'}"
                     for key, value in marker_values.items())
        if not lines:
            self.statusBar().showMessage(tr("Marker values already match the Boutlist."), 4000)
            return
        answer = QMessageBox.question(
            self,
            tr("Update from boutlist?"),
            tr("Overwrite the current Markers values with these boutlist values?\n\n") + tr("\n".join(lines)),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if not self.prepare_for_annotation_edit():
            return

        try:
            self.begin_processing()
            command_start = len(self.session.commands)
            previous_capture_frame = self.session.working_capture_frame
            if {'analysis_start_frame', 'analysis_end_frame'} & changes.keys():
                self.session.add_command(
                    EditCommand(
                        "set_window",
                        {
                            "start_frame": incoming.get("analysis_start_frame", current.get("analysis_start_frame")),
                            "end_frame": incoming.get("analysis_end_frame", current.get("analysis_end_frame")),
                        },
                        note="Sync Markers from boutlist",
                    )
                )
            if 'capture_frame' in changes:
                self.session.add_command(EditCommand("set_capture", {"capture_frame": incoming["capture_frame"]}, note="Sync Markers from boutlist"))
            incoming_calibration = normalize_calibration(
                incoming.get("scale_calibration"),
                incoming.get("scale_px_per_cm"),
            )
            incoming_scale = calibration_mean_scale(incoming_calibration, incoming.get("scale_px_per_cm"))
            if 'scale_calibration' in changes and math.isfinite(incoming_scale) and incoming_scale > 0:
                if isinstance(incoming_calibration, (float, int)):
                    incoming_calibration = declared_uniform_scale(incoming_scale)
                self.session.add_command(
                    EditCommand(
                        "set_scale_calibration",
                        {
                            "scale_calibration": calibration_to_json_value(incoming_calibration, incoming_scale),
                            "scale_px_per_cm": float(incoming_scale),
                            "scale_type": calibration_type(incoming_calibration),
                            "display": calibration_display_text(incoming_calibration),
                        },
                        note="Sync Markers from boutlist",
                    )
                )
            info_values = {
                key: value
                for key, value in changes.items()
                if key in ("victim_id_at_capture", "captor_id_at_capture", "review_notes")
            }
            if marker_values:
                info_values['markers'] = {**self.marker_graph(), **marker_values}
            if info_values:
                self.session.add_command(
                    EditCommand(
                        "set_info_points",
                        {"values": info_values},
                        note="Sync Markers from boutlist",
                    )
                )
            if 'camera_motion' in changes:
                self.apply_loaded_camera_enable_state(
                    bool(incoming["camera_motion"]),
                    record_change=True,
                    reason="Camera compensation enabled state synced from boutlist",
                )
            operations = {command.op for command in self.session.commands[command_start:]}
            self.after_model_changed("Synced Markers information from boutlist",
                                     history_ops=operations, previous_capture_frame=previous_capture_frame)
            self.update_marker_table()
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
            video_reference = getattr(self, 'match_video_reference_edit', None)
            if (hasattr(self, 'match_trk_capture_spin') and self.match_trk_capture_spin.text().strip()
                    and (video_reference is None or video_reference.reference.strip() == DEFAULT_VIDEO_REFERENCE)):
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
            values = dict(command.params.get("values", {}) or {})
            fields = {key: value for key, value in values.items() if key not in ('markers', 'marker_types')}
            if 'markers' in values:
                current = self.current_marker_boutlist_fields()
                fields.update({key: current.get(key) for key in ('nest_x_px', 'nest_y_px', 'hive_reference_frame')
                               if key in self._boutlist_field_mapping})
                fields.update(self.marker_boutlist_values(current.keys()))
            return {**fields, 'info_points': self.compact_session_metadata()}
        if command.op == "set_info_events":
            return {'info_events': command.params.get('events', [])}
        return {}

    def prompt_update_boutlist_for_manual_metadata(self) -> None:
        if not hasattr(self, "match_video_reference_edit"):
            return
        self.prompt_update_boutlist_fields(
            self.current_manual_boutlist_fields(),
            reason="Manual-track timing/alignment parameters changed.",
        )

    def current_manual_boutlist_fields(self) -> dict[str, Any]:
        if not hasattr(self, "match_video_reference_edit"):
            return {}
        return {
            "trk_video_reference": self.match_video_reference_edit.reference.strip() or DEFAULT_VIDEO_REFERENCE,
            "trk_capture_frame": float(self.match_trk_capture_spin.value()) if self.match_trk_capture_spin.text().strip() else None,
            "trk_align_first_frame": int(self.match_trk_first_spin.value()),
            "trk_align_last_frame": int(self.match_trk_last_spin.value()),
            "trk_reverse": int(self.match_trk_reverse_check.isChecked()),
            "trk_fps": float(self.match_trk_fps_spin.value()),
            "frame_offset": int(self.match_shift_spin.value()),
            "x_offset": int(self.match_dx_spin.value()),
            "y_offset": int(self.match_dy_spin.value()),
        }

    def saved_match_metadata(self):
        defaults = dict.fromkeys(MATCH_ALIGNMENT_FIELDS, 0)
        defaults.update(trk_capture_frame=None, trk_video_reference=DEFAULT_VIDEO_REFERENCE)
        known = self.session.metadata.keys() | self.manual_metadata.keys()
        return {key: value for key, value in self.current_manual_boutlist_fields().items()
                if key in known or value != defaults[key]}

    def apply_match_metadata(self, fields, *, reset_offsets=False):
        metadata = {**self.manual_metadata, **fields}
        self.set_manual_metadata_controls(metadata)
        alignment = ManualAlignment() if reset_offsets else self.current_manual_alignment()
        self.set_manual_alignment_controls(self.manual_alignment_with_metadata_overrides(alignment, fields))
        self.manual_metadata = self.manual_metadata_from_controls(metadata)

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
            "trk_video_reference": str(row.get('trk_video_reference', '') or DEFAULT_VIDEO_REFERENCE).strip(),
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
        if 'trk_video_reference' in incoming:
            try:
                incoming['trk_video_reference'] = normalize_video_reference(incoming['trk_video_reference'])
            except ValueError as exc:
                QMessageBox.warning(self, tr('Video alignment reference'), tr(str(exc)))
                return
        self.apply_confirmed_bout_metadata(incoming, reason="Imported from Boutlist")

    def normalized_annotation_keys(self, path: Path, df: pd.DataFrame | None = None) -> set[str]:
        stem = path.stem
        keys = {path.name.lower(), stem.lower()}
        from inference.inference_artifacts import RESULT_SUFFIXES
        for suffix in ("_detections_manual_merged", "_manual_merged", *RESULT_SUFFIXES):
            if stem.lower().endswith(suffix):
                keys.add(stem[: -len(suffix)].lower())
        keys.add(infer_bout_id_from_annotation(path, df).lower())
        keys.add(stem.split("__", 1)[0].lower())
        if df is not None and "bout_id" in df.columns:
            vals = df["bout_id"].dropna().astype(str).str.strip()
            keys.update(v.lower() for v in vals.tolist() if v)
        return keys

    def find_bout_metadata_for_annotation(self, annotation_path: Path, boutlist_path: Path, *, session=None) -> dict[str, Any]:
        from core.boutlist_fields import annotation_candidates

        session = self.session if session is None else session
        table = self.read_mapped_boutlist(boutlist_path)
        table, exact = annotation_candidates(table, annotation_path, boutlist_path)
        if exact:
            return table.iloc[0].to_dict() if len(table) == 1 else {}
        if table.empty or getattr(session, '_require_boutlist_annotation_path', False):
            return {}
        df = session.base_df if not session.base_df.empty else None
        keys = self.normalized_annotation_keys(annotation_path, df)
        scored: list[tuple[int, dict[str, Any]]] = []
        for _, row in table.iterrows():
            score = 0
            annotation_name = str(row.get("annotation_file", "")).strip()
            bout_id = bout_identifier(row)
            if annotation_name:
                row_path = Path(annotation_name)
                row_keys = self.normalized_annotation_keys(row_path)
                if annotation_path.name.lower() in row_keys or row_path.name.lower() == annotation_path.name.lower():
                    score = max(score, 100)
                if keys & row_keys:
                    score = max(score, 80)
                if annotation_path.stem.lower().startswith(row_path.stem.lower()) or row_path.stem.lower().startswith(annotation_path.stem.lower()):
                    score = max(score, 60)
            if bout_id and (bout_id.lower() in keys or bout_id_matches_filename(bout_id, infer_bout_id_from_annotation(annotation_path, df))):
                score = max(score, 90)
            if score:
                scored.append((score, row.to_dict()))
        if not scored:
            return {}
        highest = max(score for score, _ in scored)
        matches = [metadata for score, metadata in scored if score == highest]
        return matches[0] if len(matches) == 1 else {}

    def infer_unique_metadata_from_loaded_annotation(self, *, session=None) -> dict[str, Any]:
        session = self.session if session is None else session
        df = session.working_df
        stored_fields = annotation_metadata_with_points(getattr(session, 'annotation_metadata', {}))
        stored = self.essential_metadata_from_mapping(stored_fields, annotation=True)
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
                    elif key in {"review_notes", "bout_id", "trial_id", "trk_video_reference"}:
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
        if not (bout_identifier(compact) or bout_identifier(stored)):
            for key in ('bout_id', 'trial_id'):
                if key in df.columns:
                    names = df[key].dropna().astype(str).str.strip()
                    names = names[names.ne('')].unique()
                    if len(names) == 1:
                        stored[key] = names[0]
        inferred = {key: value for key, value in compact.items() if key not in stored_fields}
        candidates = {
            "analysis_start_frame": ["analysis_start_frame", "start_frame"],
            "analysis_end_frame": ["analysis_end_frame", "end_frame"],
            "capture_frame": ["capture_frame"],
            "nest_x_px": ["nest_x_px", "hive_x_px", "hive_x"],
            "nest_y_px": ["nest_y_px", "hive_y_px", "hive_y"],
            "hive_reference_frame": ["hive_reference_frame"],
            "scale_px_per_cm": ["scale_px_per_cm"],
        }
        for key, columns in candidates.items():
            if key in stored_fields or key in inferred:
                continue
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
                    inferred[key] = int(round(value)) if math.isclose(value, round(value), abs_tol=1e-9) else float(value)
                    break
        return {**inferred, **stored}

    @staticmethod
    def essential_metadata_from_mapping(metadata: dict[str, Any] | None, *, annotation=False, marker_types=None) -> dict[str, Any]:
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
        if marker_types:
            from core.markers import DEFAULT_TYPES, parse_marker_value, reference_key, validate_marker_reference

            markers = dict(source['markers']) if isinstance(source.get('markers'), dict) else {}
            coordinates = {row['key'] for row in marker_types if row['kind'] == 'coordinate'}
            for row in marker_types:
                key = row['key']
                if (not row.get('enabled', True) or key not in source
                        or key in DEFAULT_TYPES.keys() - {'origin', 'hive'}):
                    continue
                try:
                    value = parse_marker_value(row['kind'], source[key], 1, style=row.get('style'))
                except ValueError:
                    continue
                if value is not None:
                    markers[key] = value
            for key in coordinates & markers.keys():
                try:
                    validate_marker_reference(key, reference_key(markers[key]), coordinates, markers)
                except ValueError:
                    markers.pop(key, None)
            if markers:
                source['markers'] = markers
        anchors = source.get('camera_anchor_keyframes')
        if isinstance(anchors, dict) and 'enabled' in anchors and (annotation or source.get('camera_motion') in (None, '')):
            source['camera_motion'] = canonical_boutlist_value('camera_motion', anchors['enabled'])
        name = bout_identifier(points if isinstance(points, dict) else {}) or bout_identifier(source)
        return {
            key: value
            for key, value in {
                **{key: name for key in ('bout_id', 'trial_id') if key in source},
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
                "camera_motion": source.get("camera_motion"),
                **{key: source[key] for key in MATCH_ALIGNMENT_FIELDS if key in source},
                **{key: source[key] for key in ('markers', 'axis_origin') if isinstance(source.get(key), dict)},
                "victim_id_at_capture": source.get("victim_id_at_capture"),
                "captor_id_at_capture": source.get("captor_id_at_capture"),
                "review_notes": source.get("review_notes"),
            }.items()
            if (value is not None and str(value).strip() != "") or (annotation and key in MATCH_ALIGNMENT_FIELDS)
        }

    def verification_keys(self):
        from core.boutlist_fields import verification_field_names
        return verification_field_names(self.verification_types) | (
            set(getattr(self.session, '_verification_fields', ())) - {row['key'] for row in self.marker_definitions()}
        )

    def event_type_map(self):
        rows=getattr(self.session,'annotation_metadata',{}).get('event_types',[])
        saved={row['key']:row for row in rows if isinstance(row,dict) and 'key' in row}
        saved.update({row['key']:row for row in self.event_types})
        return saved

    def event_type_label(self,event):
        from core.type_catalog import event_label
        return event_label(event,{'event_types':self.event_type_map()})

    def compact_session_metadata(self) -> dict[str, Any]:
        from core.markers import default_marker_types

        points = self.session.annotation_markers()
        if hasattr(self, 'match_video_reference_edit'):
            reference = self.match_video_reference_edit.reference.strip() or DEFAULT_VIDEO_REFERENCE
            if ('trk_video_reference' in points or 'trk_video_reference' in self.session.metadata
                    or reference != DEFAULT_VIDEO_REFERENCE):
                points['trk_video_reference'] = reference
        if 'marker_types' not in points and self.marker_types != default_marker_types():
            points['marker_types'] = self.marker_types
        payload = {key: value for key, value in points.items() if value is not None}
        if not math.isfinite(safe_float(payload.get('scale_px_per_cm'), math.nan)):
            payload.pop('scale_px_per_cm', None)
        return payload

    def compact_scale_calibration(self) -> Any:
        """Return the authoritative compact Scale payload; scalar legacy scale remains in info_points."""
        return calibration_to_json_value(
            self.scale_with_annotation_area(self.current_committed_scale_calibration()),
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
            events.append({"type": event_type, "start": int(start), "end": int(end),
                           **({"note": str(event["note"])} if event.get("note") else {}),
                           **({"event_kind":"interval"} if event.get("event_kind")=="interval" else {}),
                           **({"boris": event["boris"]} if isinstance(event.get("boris"), dict) else {})})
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
        events = self.compact_session_events()
        if self.info_events_page_active():
            events.extend(self.boris_events())
        for event in events:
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

    def resolve_metadata_conflicts(self, annotation_meta: dict[str, Any], override: dict[str, Any] | None,
                                   *, alternatives=None) -> dict[str, Any]:
        resolved = dict(annotation_meta)
        if not override:
            return resolved
        override_clean = {str(k): v for k, v in override.items() if v is not None}
        current_calibration = normalize_calibration(annotation_meta.get('scale_calibration'), annotation_meta.get('scale_px_per_cm'))
        scale_values = self.incoming_boutlist_scale(current_calibration, override_clean)
        for key in ('scale_calibration', 'scale_px_per_cm'):
            override_clean.pop(key, None)
        override_clean.update(scale_values)
        comparison = dict(annotation_meta)
        if current_calibration is not None:
            comparison['scale_calibration'] = calibration_to_json_value(current_calibration)
        elif 'scale_px_per_cm' in comparison:
            comparison['scale_calibration'] = comparison['scale_px_per_cm']
        current_camera = annotation_meta.get('camera_anchor_keyframes')
        incoming_camera = override_clean.get('camera_anchor_keyframes')
        if (isinstance(current_camera, dict) and 'keyframes' in current_camera
                and isinstance(incoming_camera, dict) and 'keyframes' in incoming_camera):
            # Camera Enable is resolved separately. Older tables may only store anchors.
            override_clean['camera_anchor_keyframes'] = {
                **current_camera, **incoming_camera, 'enabled': current_camera.get('enabled', False),
            }
        name_keys = ('bout_id', 'trial_id')
        current_name = bout_identifier(annotation_meta)
        boutlist_name = bout_identifier(override_clean)
        name_fields = [key for key in name_keys if key in resolved or key in override_clean]
        for key in name_keys:
            override_clean.pop(key, None)
        name_conflict = bool(current_name and boutlist_name and current_name != boutlist_name)
        conflicts = {}
        file_markers = dict(comparison.get('markers') or {})
        incoming_markers = dict(override_clean.pop('markers', {}) or {})
        if 'axis_origin' in override_clean and ('origin' in file_markers or 'origin' in incoming_markers):
            incoming_markers.setdefault('origin', override_clean.pop('axis_origin'))
        if incoming_markers:
            if 'origin' in incoming_markers and 'axis_origin' in comparison:
                file_markers.setdefault('origin', comparison['axis_origin'])
            resolved['markers'] = {**incoming_markers, **file_markers}
            if any(key in file_markers and not boutlist_values_equal(key, file_markers[key], value)
                   for key, value in incoming_markers.items()):
                conflicts['markers'] = {**file_markers, **incoming_markers}
        for key, value in list(override_clean.items()):
            if key == 'scale_px_per_cm' or key not in comparison:
                continue
            if boutlist_values_equal(key, comparison.get(key), value):
                # Keep the annotation's original precision when values agree.
                override_clean.pop(key, None)
                if key == 'scale_calibration':
                    override_clean.pop('scale_px_per_cm', None)
            elif boutlist_field_text(key, comparison[key]) or key in MATCH_ALIGNMENT_FIELDS:
                conflicts[key] = override_clean.pop(key)
                if key == 'scale_calibration':
                    conflicts['scale_px_per_cm'] = override_clean.pop('scale_px_per_cm')
        if name_conflict:
            conflicts.update(dict.fromkeys(name_fields, boutlist_name))
            boutlist_name = current_name
        if alternatives is not None:
            alternatives.update(conflicts)
        resolved.update(override_clean)
        if name := boutlist_name or current_name:
            resolved.update(dict.fromkeys(name_fields, name))
        calibration = normalize_calibration(resolved.get('scale_calibration'), resolved.get('scale_px_per_cm'))
        if isinstance(calibration, dict):
            resolved['scale_px_per_cm'] = calibration_mean_scale(calibration)
        return resolved

    def show_metadata_conflicts(self, resolved, conflicts, annotation_meta, boutlist_meta):
        if not conflicts:
            return
        from core.annotation_store import STORAGE_METADATA

        session = self.session
        annotation = annotation_metadata_with_points(session.annotation_metadata)
        annotation = {key: value for key, value in annotation.items()
                      if key not in STORAGE_METADATA and not key.startswith('_')}
        annotation.update(annotation_meta)
        for fields in (annotation, boutlist_meta):
            name = bout_identifier(fields)
            if name:
                for key in ('bout_id', 'trial_id'):
                    if key in conflicts:
                        fields.setdefault(key, name)
        if (previous := getattr(self, '_metadata_conflict_dialog', None)) is not None:
            previous.close()
        dialog = QDialog(self)
        self._metadata_conflict_dialog = dialog
        dialog.setWindowTitle(tr('Metadata conflict'))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(dialog)
        source_row = QHBoxLayout()
        layout.addLayout(source_row)
        source = QComboBox(dialog)
        source.addItem(tr('Annotation file'))
        source.addItem(tr('Boutlist'))
        source_row.addWidget(source, 1)
        preview = QPushButton(tr('Preview'), dialog)
        revert = QPushButton(tr('Revert preview'), dialog)
        revert.setEnabled(False)
        confirm = QPushButton(tr('Confirm'), dialog)
        source_row.addWidget(preview)
        source_row.addWidget(revert)
        source_row.addWidget(confirm)
        keys = list(dict.fromkeys((*conflicts, *annotation, *boutlist_meta)))
        values = HorizontalScrollTable(2, len(keys), dialog)
        values.setVerticalHeaderLabels([tr('Annotation file'), tr('Boutlist')])
        values.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        values.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        values.setWordWrap(False)
        values.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        values.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        values.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        conflict_color = QColor('#ff7373' if values.palette().color(QPalette.ColorRole.Base).lightness() < 128
                                else '#b91c1c')
        for column, key in enumerate(keys):
            left, right = annotation.get(key), boutlist_meta.get(key)
            if key == 'markers' and key in conflicts:
                left, right = resolved.get(key), conflicts[key]
            header = QTableWidgetItem(self._boutlist_field_mapping.get(key) or key)
            header.setToolTip(key)
            values.setHorizontalHeaderItem(column, header)
            items = [header]
            for row, value in enumerate((left, right)):
                text = boutlist_field_text(key, value) or '—'
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                values.setItem(row, column, item)
                items.append(item)
            if key in conflicts and not boutlist_values_equal(key, left, right):
                for item in items:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    item.setForeground(conflict_color)
        values.resizeColumnsToContents()
        for column in range(len(keys)):
            values.setColumnWidth(column, min(300, values.columnWidth(column)))
        values.setFixedHeight(values.horizontalHeader().sizeHint().height()
                              + sum(values.rowHeight(row) for row in range(values.rowCount()))
                              + values.horizontalScrollBar().sizeHint().height() + 2 * values.frameWidth())
        layout.addWidget(values)
        applying = False
        preview_changes = {}

        def can_apply():
            if self.session is not session:
                dialog.reject()
                return False
            if (applying or self.annotation_commit_busy() or self.manual_worker_running()
                    or getattr(self, '_manual_prepare_context', None) is not None):
                self.statusBar().showMessage(tr('Wait for the current operation to finish.'), 4000)
                return False
            return True

        def apply_choice(*, close=False):
            nonlocal applying
            if not can_apply():
                return
            fields = conflicts if source.currentIndex() == 1 else {key: resolved.get(key) for key in conflicts}
            applying = True
            try:
                if not close:
                    _, before = self.capture_project_state(frozen=True)
                reason = "Imported from Boutlist" if source.currentIndex() == 1 else "Restored annotation file metadata"
                self.apply_confirmed_bout_metadata(fields, reason=reason)
                if close and isValid(dialog):
                    dialog.accept()
                elif isValid(dialog):
                    _, after = self.capture_project_state(frozen=True)
                    for key in before.keys() | after.keys():
                        old, new = before.get(key), after.get(key)
                        if old == new:
                            continue
                        initial, last = preview_changes.get(key, (old, old))
                        initial = initial if old == last else old
                        if initial == new:
                            preview_changes.pop(key, None)
                        else:
                            preview_changes[key] = (initial, new)
                    revert.setEnabled(bool(preview_changes))
            finally:
                applying = False

        def revert_preview():
            nonlocal applying
            if not can_apply():
                return
            _, current = self.capture_project_state()
            stale = {key for key, (_before, after) in preview_changes.items() if current.get(key) != after}
            # Keep related values together when a field was edited outside this dialog.
            for group in (
                {"analysis_start_frame", "analysis_end_frame"},
                {"capture_frame", "trk_capture_frame", "trk_video_reference"},
                {"camera_anchor_keyframes", "camera_anchor_count"},
                {"nest_x_px", "nest_y_px", "hive_reference_frame", "axis_origin", "markers"},
            ):
                if stale & group:
                    stale.update(group)
            restore = {key: before for key, (before, _after) in preview_changes.items() if key not in stale}
            applying = True
            try:
                if restore:
                    self.restore_project_fields(restore, reason="Reverted metadata preview")
                preview_changes.clear()
                revert.setEnabled(False)
            finally:
                applying = False
            if stale:
                self.statusBar().showMessage(tr("Kept fields changed after the preview."), 5000)

        def clear_dialog(_result):
            if self._metadata_conflict_dialog is dialog:
                self._metadata_conflict_dialog = None

        preview.clicked.connect(lambda: apply_choice())
        revert.clicked.connect(revert_preview)
        confirm.clicked.connect(lambda: apply_choice(close=True))
        dialog.finished.connect(clear_dialog)
        dialog.resize(660, dialog.sizeHint().height())
        dialog.show()

    def apply_bout_metadata_commands(self, points, *, reason="Imported from Boutlist"):
        """Apply project metadata without importing Boutlist-only fields into history."""
        current = self.current_marker_boutlist_fields()
        current.update(self.session.working_info_points)
        changed = {key for key, value in points.items()
                   if not boutlist_values_equal(key, current.get(key), value)}
        commands = []
        for op, names in (
            ('set_window', {'start_frame': 'analysis_start_frame', 'end_frame': 'analysis_end_frame'}),
            ('set_capture', {'capture_frame': 'capture_frame'}),
            ('set_hive', {'x': 'nest_x_px', 'y': 'nest_y_px', 'frame': 'hive_reference_frame'}),
            ('set_scale_calibration', {'scale_calibration': 'scale_calibration', 'scale_px_per_cm': 'scale_px_per_cm'}),
            ('set_info_events', {'events': 'info_events'}),
        ):
            if changed.intersection(names.values()):
                commands.append(EditCommand(op, {name: points.get(key, current.get(key)) for name, key in names.items()},
                                            note=reason))
        extras = {key: points[key] for key in ('victim_id_at_capture', 'captor_id_at_capture', 'review_notes',
                                              'bout_id', 'trial_id', 'axis_origin', 'markers', 'marker_types', 'trk_video_reference')
                  if key in changed}
        if extras:
            commands.append(EditCommand('set_info_points', {'values': extras}, note=reason))
        for command in commands:
            self.session.add_command(command)
        return {command.op for command in commands}

    def apply_confirmed_bout_metadata(self, fields, *, reason="Imported from Boutlist", refresh=True,
                                      preserve_legacy_camera=False):
        session = self.session
        before_match = self.current_manual_boutlist_fields()
        timing = self.manual_timing_key(self.manual_metadata_from_controls(self.manual_metadata))
        previous_capture = session.working_capture_frame
        ops = self.apply_bout_metadata_commands(fields, reason=reason)
        if 'set_capture' in ops:
            self.preserve_manual_capture_alignment(previous_capture)
        current_match = self.current_manual_boutlist_fields()
        match = {key: fields[key] for key in MATCH_ALIGNMENT_FIELDS
                 if key in fields and not boutlist_values_equal(key, fields[key], current_match.get(key))}
        if match:
            self.manual_undo_stack.append(self.match_metadata_undo_snapshot())
            self.manual_redo_stack.clear()
            self.apply_match_metadata(match)
            after = self.current_manual_boutlist_fields()
            if after != current_match:
                session.mark_metadata_dirty()
                details = ', '.join(f"{key}: {current_match[key]} → {after[key]}" for key in match)
                self.add_history_event('match_metadata', f"{tr(reason)} | {details}")
        if 'camera_anchor_keyframes' in fields:
            previous = self.camera_state_snapshot(include_session_df=False)
            camera = fields['camera_anchor_keyframes']
            enabled = fields.get('camera_motion', self.camera_motion_enable_check.isChecked())
            self.load_camera_motion_from_working_df(compact_override=camera, resolved_enable=enabled,
                                                   use_legacy_motion=preserve_legacy_camera)
            current = self.camera_state_snapshot(include_session_df=False)
            if any(previous[key] != current[key] for key in ('camera_motion_keyframes', 'camera_anchor_count', 'camera_anchor_names',
                                                                  'camera_motion_model', 'camera_controls')):
                self.camera_undo_stack.append(previous)
                self.camera_redo_stack.clear()
                self.add_history_event('camera_control', tr(reason), kind='camera')
                self.mark_camera_motion_modified()
        elif 'camera_motion' in fields:
            enabled = self.metadata_bool(fields['camera_motion'])
            self.apply_loaded_camera_enable_state(
                enabled, record_change=enabled != self.camera_motion_enable_check.isChecked(),
                reason=tr(reason))
        if refresh and self.manual_bundle is not None and self.manual_track_path is not None and (
            self.current_manual_boutlist_fields() != before_match
            or self.manual_timing_key(self.manual_metadata_from_controls(self.manual_metadata)) != timing
        ):
            self.preview_manual_alignment_from_controls()
        if not refresh:
            return
        if ops or session.dirty:
            self._annotation_revision += 1
            self.refresh_bounds()
            self.set_scale_field_text(self.current_committed_scale_calibration())
            self.update_marker_table()
            self.update_info_events_table()
            self.update_history_table()
            self.update_window_title()
            self.update_file_panel()
            self.refresh_display()
            self.schedule_recovery_snapshot('metadata')
        self.statusBar().showMessage(tr('Metadata selection applied.'), 5000)

    def commit_info_points(self, values: dict[str, Any], *, note: str, sync=True) -> bool:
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
        self.after_lightweight_metadata_changed(note, command)
        if sync:
            self.prompt_update_boutlist_fields(self.boutlist_fields_for_command(command), reason=note, include_empty=True)
        return True

    def boris_events(self):
        if getattr(self,'_boris_video',None) != self.session.video_path:
            self._boris_video = self.session.video_path
            self._boris_reference = []
        return getattr(self,'_boris_reference',[])

    def set_boris_reference(self, events):
        self._boris_video = self.session.video_path
        self._boris_reference = events
        self.update_info_events_table(preserve_columns=[])
        self.update_slider_marks()
        self.refresh_active_info_event_hud()

    def normalized_info_events(self) -> list[dict[str, Any]]:
        return self.compact_session_events()

    def commit_info_events(self, events: list[dict[str, Any]], *, note: str, edited_indices=None) -> bool:
        normalized: list[dict[str, Any]] = []
        normalized_by_index = {}
        for index, event in enumerate(events):
            event_type = str(event.get("type", "")).strip()
            start = safe_int(event.get("start"), None)
            end = safe_int(event.get("end"), None)
            if not event_type or start is None or end is None:
                continue
            start = max(1, min(int(start), int(self.session.max_frame)))
            end = max(1, min(int(end), int(self.session.max_frame)))
            if start > end:
                start, end = end, start
            record = {"type": event_type, "start": start, "end": end}
            if event.get("note"):
                record["note"] = str(event["note"])
            if event.get('event_kind') == 'interval':
                record['event_kind'] = 'interval'
            if isinstance(event.get('boris'),dict):
                record['boris'] = event['boris']
            normalized.append(record)
            normalized_by_index[index] = record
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
            counts = Counter((event["type"],event["start"],event["end"],event.get("note", ""),event.get("event_kind")) for event in other)
            result = []
            for event in items:
                key = event["type"],event["start"],event["end"],event.get("note", ""),event.get("event_kind")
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
        if edited_indices is not None:
            command.params["_event_replacements"] = [
                (previous[index], normalized_by_index[index]) for index in edited_indices
                if index < len(previous) and index in normalized_by_index
                and previous[index] != normalized_by_index[index]
            ]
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
        native_count = len(events)
        events.extend(self.boris_events())
        table = self.info_events_table
        table.blockSignals(True)
        table.clearContents()
        table.setColumnCount(len(events))
        table.setHorizontalHeaderLabels([str(i+1) if i < native_count else f'R{i-native_count+1}'
                                         for i in range(len(events))])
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
            note = QTableWidgetItem(event.get("note", ""))
            interval = (event["start"] != event["end"] or event.get("event_kind") == "interval"
                        or event.get("boris",{}).get("kind","").startswith("State"))
            note.setData(Qt.UserRole, tr("Interval") if interval else tr("Point"))
            note.setToolTip('\n'.join(filter(None, (note.text(), tr("Click to pick a box or marker. Double-click to type a note."),
                                                       tr("Right-click to set the event duration type.")))))
            table.setItem(2, column, note)
            if column >= native_count:
                type_item.setForeground(QColor('#008B91'))
                table.horizontalHeaderItem(column).setToolTip(tr('Read-only BORIS reference'))
                note.setToolTip(note.text() or tr('Read-only BORIS reference'))
                for row in range(3):
                    item = table.item(row,column)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            table.setColumnWidth(column, table._shared_column_width)
        table.blockSignals(False)
        self.select_info_event_columns(preserve_columns)
        if self.canvas_pick and self.canvas_pick[0] == 'event':
            _, column, event = self.canvas_pick
            if column < len(events) and events[column] == event:
                self.paint_pick_cell(True)
            else:
                self.end_canvas_pick()
        self.info_event_selection_changed()
        self._info_event_center_key = None
        self.update_info_event_focus(center=False)

    def update_info_event_focus(self, *, center: bool = True, force_center: bool = False) -> None:
        if not hasattr(self, "info_events_table"):
            return
        table = self.info_events_table
        events = self.normalized_info_events() + self.boris_events()
        active_columns = tuple(
            column
            for column, event in enumerate(events)
            if int(event["start"]) <= int(self.current_frame) <= int(event["end"])
        )
        if active_columns != self._info_event_bold_columns:
            active_set = set(active_columns)
            with QSignalBlocker(table):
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

    def event_kind_menu(self, pos):
        from PySide6.QtWidgets import QMenu
        table = self.info_events_table
        item = table.itemAt(pos)
        events = self.normalized_info_events()
        if not item or item.row() != 2 or item.column() >= len(events):
            return
        col = item.column()
        event = events[col]
        self.end_canvas_pick()
        menu = QMenu(self)
        point = menu.addAction(tr('Point event'))
        interval = menu.addAction(tr('Interval event'))
        point.setEnabled(event['start'] == event['end'])
        current = interval if not point.isEnabled() or event.get('event_kind') == 'interval' else point
        current.setCheckable(True)
        current.setChecked(True)
        choice = menu.exec(table.viewport().mapToGlobal(pos))
        menu.deleteLater()
        if choice is None or choice == current or self.normalized_info_events() != events:
            return
        if choice == interval:
            event['event_kind'] = 'interval'
        else:
            event.pop('event_kind', None)
        self.commit_info_events(events, note="Edit event duration type", edited_indices=(col,))

    def info_event_cell_clicked(self, _row: int, column: int) -> None:
        events = self.normalized_info_events()
        if not (0 <= int(column) < len(events)):
            return
        event = events[int(column)]
        if _row == 2:
            target = ('event', column, event)
            if self.canvas_pick == target:
                self.end_canvas_pick()
            elif self.prepare_for_annotation_edit():
                self.select_info_event_columns([column])
                self.start_canvas_pick(target, tr("Pick an ID box or marker for the note. Esc cancels."))
            return
        self.end_canvas_pick()
        combo_index = self.info_event_type_combo.findData(event["type"])
        if combo_index >= 0:
            self.info_event_type_combo.blockSignals(True)
            self.info_event_type_combo.setCurrentIndex(combo_index)
            self.info_event_type_combo.blockSignals(False)

    def info_event_cell_double_clicked(self, row: int, column: int) -> None:
        events=self.normalized_info_events()
        if column >= len(events):
            index = column-len(events)
            if index < len(self.boris_events()):
                self.sync_video_to_frame(self.boris_events()[index]['start'],update_panels=True)
            return
        if 0 <= column < len(events):
            self.end_canvas_pick()
            self.select_info_event_columns([column])
            event=events[column]
            if row == 2:
                from PySide6.QtWidgets import QInputDialog
                text, accepted = QInputDialog.getText(self, tr('Events'), tr('Note:'), text=event.get('note', ''))
                if accepted and self.normalized_info_events() == events:
                    event['note'] = text
                    self.commit_info_events(events, note="Edit event note", edited_indices=(column,))
                return
            target=max(int(event["start"]),min(int(self.current_frame),int(event["end"])))
            self.sync_video_to_frame(target,update_panels=True)

    def info_event_selection_changed(self) -> None:
        if not hasattr(self,"slider"):
            return
        events=self.normalized_info_events() + self.boris_events()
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
        elif item.row() == 2:
            self.end_canvas_pick()
            events[column]["note"] = item.text()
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
        self.commit_info_events(events, note="Edit information event", edited_indices=(column,))

    def info_event_type_changed(self, _index: int) -> None:
        columns = self.selected_info_event_columns()
        if not columns:
            return
        events = self.normalized_info_events()
        if any(i>=len(events) for i in columns):
            return
        event_type = str(self.info_event_type_combo.currentData() or "")
        for column in columns:
            if 0 <= column < len(events):
                events[column]["type"] = event_type
        self.commit_info_events(events, note="Change information event type", edited_indices=columns)

    def set_selected_info_event_boundary(self, which: str) -> None:
        columns = self.selected_info_event_columns()
        events = self.normalized_info_events()
        if any(i>=len(events) for i in columns):
            return
        selected_keys: list[tuple[str, int, int, str]] = []
        if not columns:
            event_type = str(self.info_event_type_combo.currentData() or '')
            if not event_type:
                return
            event = {"type": event_type, "start": int(self.current_frame), "end": int(self.current_frame)}
            events.append(event)
            selected_keys.append((event_type, int(self.current_frame), int(self.current_frame), ""))
        else:
            for column in columns:
                if 0 <= column < len(events):
                    events[column][which] = int(self.current_frame)
                    start = min(int(events[column]["start"]), int(events[column]["end"]))
                    end = max(int(events[column]["start"]), int(events[column]["end"]))
                    selected_keys.append((str(events[column]["type"]), start, end, events[column].get("note", "")))
        if not self.commit_info_events(events, note=f"Set information event {which}", edited_indices=columns):
            return
        if which == "end":
            self.info_events_table.clearSelection()
            return
        normalized = self.normalized_info_events()
        remaining = list(selected_keys)
        selected_columns: list[int] = []
        for column, event in enumerate(normalized):
            key = (str(event["type"]), int(event["start"]), int(event["end"]), event.get("note", ""))
            if key in remaining:
                selected_columns.append(column)
                remaining.remove(key)
        self.select_info_event_columns(selected_columns)
        self.update_info_event_focus(center=True, force_center=True)

    def delete_selected_info_events(self) -> None:
        columns = set(self.selected_info_event_columns())
        if columns and max(columns)<len(self.normalized_info_events()):
            events = [event for index, event in enumerate(self.normalized_info_events()) if index not in columns]
            self.select_info_event_columns([])
            if not self.commit_info_events(events, note="Delete information event"):
                self.select_info_event_columns(columns)

    def show_review_verification_dialog(self, *, after_save: bool = False) -> bool:
        from datetime import date
        from html import escape

        if self.annotation_commit_busy() or (not after_save and self.annotation_save_thread is not None):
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
        elif self.session.annotation_path is not None or self.session.video_path is not None:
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
                    matches = [int(index) for index, value in table.get('annotation_file', {}).items()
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
