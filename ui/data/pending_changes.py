"""Compare the working project with the last successful save."""
from collections import Counter, defaultdict, deque
from copy import deepcopy
from dataclasses import dataclass
from itertools import zip_longest
import json

from app.config import boutlist_field_text
from app.i18n import tr
from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS
from core.display_settings import PROJECT_DISPLAY_STYLE_KEY
from core.markers import HIVE_REFERENCE, analysis_boundary, analysis_boundary_key, reference_key, validate_marker_reference
from core.reviewer_core import EditCommand
from ui.widgets import QMessageBox


COMMAND_FIELDS = {
    "set_window": {"analysis_start_frame", "analysis_end_frame"},
    "set_capture": {"capture_frame", "trk_capture_frame"},
    "set_hive": {"nest_x_px", "nest_y_px", "hive_reference_frame", "markers"},
    "set_scale": {"scale_calibration"},
    "set_scale_calibration": {"scale_calibration"},
    "set_info_events": {"info_events"},
    "set_track_label": {"track_labels"},
}
CAMERA_FIELDS = {
    "camera_motion", "camera_anchor_count", "camera_threshold", "camera_hud_scale", "camera_anchor_keyframes",
    "camera_anchor_names", "camera_motion_model", "camera_review",
}
MATCH_FIELDS = set(MATCH_ALIGNMENT_FIELDS)
BINDING_EVENTS = {"manual_bind", "manual_unbind", "manual_reject", "manual_ignore", "manual_restore"}


def action_fields(action):
    if isinstance(action, EditCommand):
        if action.op == "set_info_points":
            return action.params.get("values", {}).keys()
        return COMMAND_FIELDS.get(action.op)
    if action.get("kind") == "camera" and action["op"] != "camera_clear_legacy":
        return CAMERA_FIELDS
    if action["op"] in {"manual_control", "match_metadata"}:
        return MATCH_FIELDS
    return None


def command_key(command):
    return ("command", command.history_order or id(command))


def event_key(event):
    return ("event", event.get("seq", 0))


def internal_history_command(command):
    return (command.op == "binding_delta" and not command.params.get("import_source_csv")
            or command.params.get("_manual_history_owner"))


def field_text(key, value):
    if key == "camera_anchor_keyframes" and value:
        return tr("{count} keyframe(s)", count=len(value))
    return boutlist_field_text(key, value) or "—"


@dataclass(frozen=True)
class RestoreItem:
    key: str
    field: str
    label: str
    before: object
    after: object
    part: object = None

    def description(self):
        def text(value):
            if self.field == "info_events" and value is not None:
                note = f" · {value['note']}" if value.get("note") else ""
                ids = ' · ID=' + ','.join(map(str,value['ids'])) if value.get('ids') else ''
                return f"{value['type']} · {value['start']}–{value['end']}" + ids + note
            if self.field == "camera_anchor_keyframes":
                if isinstance(value, bool):
                    return tr("Present") if value else "—"
                if value:
                    return f"({value[0]}, {value[1]})"
            return field_text(self.field, value)
        return f"{self.label}: {text(self.before)} → {text(self.after)}"


def marker_values(metadata):
    """Get the effective values of legacy Origin/Hive and explicitly stored markers."""
    x, y = metadata.get("nest_x_px"), metadata.get("nest_y_px")
    hive = dict(x=x, y=y, frame=metadata.get("hive_reference_frame")) if x is not None and y is not None else None
    origin = metadata.get("axis_origin")
    return {"origin": origin if isinstance(origin, dict) else hive,
            "hive": hive if hive is not None and isinstance(origin, dict) and hive != origin else HIVE_REFERENCE,
            **(metadata.get("markers") or {})}


def event_identity(event):
    return (event["type"], event["start"], event["end"], event.get('note',''), tuple(event.get('ids', ())),
            event.get('event_kind'), json.dumps(event.get('boris'), sort_keys=True, ensure_ascii=False))


def event_differences(before, after, operations):
    """Keep edited intervals paired through repeated edits using recorded replacements."""
    added = Counter(map(event_identity, after))
    removed = Counter(map(event_identity, before))
    origins = defaultdict(deque)
    for event in before:
        identity = event_identity(event)
        origins[identity].append(identity)
    for command, undone in operations:
        delta = command.params.get("_event_changes")
        if not delta:
            continue
        old, new = ("after", "before") if undone else ("before", "after")
        remaining = Counter(map(event_identity, delta[new]))
        remaining.subtract(map(event_identity, delta[old]))
        replacements = command.params.get("_event_replacements")
        if replacements is None:
            replacements = [(delta["before"][0], delta["after"][0])] if len(delta["before"]) == len(delta["after"]) == 1 else []
        moved = []
        for left, right in replacements:
            source, target = map(event_identity, (right, left) if undone else (left, right))
            if origins[source]:
                remaining[source] += 1
                remaining[target] -= 1
                moved.append((target, origins[source].popleft()))
        for identity, count in remaining.items():
            for _ in range(min(-count, len(origins[identity]))):
                origins[identity].popleft()
            origins[identity].extend([None] * max(0, count))
        for target, origin in moved:
            origins[target].append(origin)

    def record(identity):
        if identity is None:
            return None
        from core.markers import event_fields
        kind,start,end,note,ids,event_kind,boris = identity
        return dict(type=kind, start=start, end=end,
                    **event_fields(dict(note=note, ids=ids, event_kind=event_kind, boris=json.loads(boris))))

    # Only trust a pairing if both endpoints still exist on its corresponding
    # side of the saved/current comparison.
    for target, sources in origins.items():
        for origin in sources:
            if origin != target and added[target] and removed[origin]:
                yield record(origin), record(target)
                added[target] -= 1
                removed[origin] -= 1
    equal = added & removed
    added -= equal
    removed -= equal
    for identity in removed.elements():
        yield record(identity), None
    for identity in added.elements():
        yield None, record(identity)


def display_edits(styles):
    """Scheduling, caches and picking can be retained without prompting to save annotations."""
    if not styles:
        return {}
    options = {key: value for key, value in styles.get('global', {}).items()
               if not key.startswith('display/pick_')
               and not (key.startswith('display/overlay_') and
                        key.endswith(('_workers', '_batch', '_queue', '_frames', '_mib', '_cache_layers')))
               and key not in ('display/gpu_layer_cache_limit', 'display/gpu_allow_tf32')}
    return {**styles, 'global': options}


class PendingChangesMixin:
    def capture_project_state(self, *, frozen=False):
        session = self.session
        metadata = dict(session.working_info_points)
        camera = self.compact_camera_state()
        # Compare editable settings only. The full camera timeline may contain millions of timestamps.
        if (review := getattr(self, "_camera_review_settings", None)):
            metadata["camera_review"] = {k: review.get(k) for k in (
                "policy", "roi_px", "observation_sigma_px", "max_disagreement_px")}
            metadata["camera_review"]["reference_frame"] = camera.get("geometry_reference_frame")
        metadata.update(
            analysis_start_frame=session.working_analysis_start_frame,
            analysis_end_frame=session.working_analysis_end_frame,
            capture_frame=session.working_capture_frame,
            nest_x_px=session.working_hive_x_px, nest_y_px=session.working_hive_y_px,
            scale_calibration=self.compact_scale_calibration(), info_events=self.compact_session_events(),
            inference_roi=session.metadata.get("inference_roi"),
            camera_motion=int(camera["enabled"]), camera_anchor_count=camera["anchor_count"],
            camera_threshold=camera["threshold"], camera_hud_scale=camera["hud_scale"],
            camera_anchor_keyframes=camera["keyframes"], camera_anchor_names=camera["anchor_names"],
            camera_motion_model=camera["model"],
            **self.current_manual_boutlist_fields(),
        )
        if session.working_track_labels:
            metadata['track_labels'] = dict(session.working_track_labels)
        if PROJECT_DISPLAY_STYLE_KEY in session.metadata:
            metadata[PROJECT_DISPLAY_STYLE_KEY] = session.metadata[PROJECT_DISPLAY_STYLE_KEY]
        actions = {command_key(command): command for command in session.commands}
        actions.update({event_key(event): dict(event) if frozen else event
                        for event in self.manual_history_entries
                        if not event.get("undone") and event["op"] != "manual_preview"})
        return actions, deepcopy(metadata) if frozen else metadata

    def pending_project_changes(self):
        saved = getattr(self.session, "_saved_project_state", None)
        if saved is None:
            # Older recovery snapshots and unsaved, newly created documents
            # have no saved snapshot to compare against.
            if not self.session.dirty:
                return {}, {}, {}, ""
            if getattr(self.session, "_recovered_without_saved_state", False):
                return {}, {}, {}, "Recovered changes"
            actions, _ = self.capture_project_state()
            return actions, actions, {}, "" if actions else "Annotation data changed"
        old_actions, before = saved
        actions, after = self.capture_project_state()
        fields = {key: (before.get(key), after.get(key)) for key in sorted(before.keys() | after.keys())
                  if key != PROJECT_DISPLAY_STYLE_KEY and before.get(key) != after.get(key)}
        # Working marker edits may materialize the legacy Origin/Hive defaults.
        old_markers, new_markers = marker_values(before), marker_values(after)
        marker_keys = (before.get("markers") or {}).keys() | (after.get("markers") or {}).keys()
        marker_keys = {key for key in marker_keys if old_markers.get(key) != new_markers.get(key)}
        if marker_keys:
            fields["markers"] = ({key: old_markers.get(key) for key in marker_keys},
                                 {key: new_markers.get(key) for key in marker_keys})
        else:
            fields.pop("markers", None)
        changed_actions = {key: action for current, other in ((actions, old_actions), (old_actions, actions))
                           for key, action in reversed(current.items())
                           if key not in other}
        pending_actions = {}
        pending_history = {}
        events = {(action["op"], key in old_actions) for key, action in changed_actions.items() if key[0] == "event"}
        for key, action in changed_actions.items():
            if isinstance(action, EditCommand) and internal_history_command(action):
                names = BINDING_EVENTS if action.op == "binding_delta" else {f"filter_{action.op}"}
                if any((name, key in old_actions) in events for name in names):
                    continue
            scope = action_fields(action)
            if scope is None:
                pending_actions[key] = action
            if scope is None or fields.keys() & scope:
                pending_history[key] = action
        reason = "Continuous position edit in progress" if getattr(self, "_continuous_steps", ()) else ""
        # These settings are not individually restorable Boutlist fields.
        if fields.pop("camera_review", None) and not reason:
            reason = "Camera model review changed"
        if fields.pop("inference_roi", None) and not reason:
            reason = "ROI changed"
        if (not reason and before.get(PROJECT_DISPLAY_STYLE_KEY) != after.get(PROJECT_DISPLAY_STYLE_KEY)
                and display_edits(before.get(PROJECT_DISPLAY_STYLE_KEY)) != display_edits(after.get(PROJECT_DISPLAY_STYLE_KEY))):
            reason = "Display styles changed"
        return pending_actions, pending_history, fields, reason

    def pending_restore_items(self, fields):
        result = {}
        for field, (before, after) in fields.items():
            if field == "markers":
                names = {row["key"]: self.marker_name(row) for row in self.marker_definitions()}
                parts = [(key, names.get(key, key), before.get(key), after.get(key))
                         for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)]
            elif field == "track_labels":
                before, after = before or {}, after or {}
                parts = [(tid, tr('Label · ID {v0}', v0=tid), before.get(tid), after.get(tid))
                         for tid in sorted(before.keys() | after.keys()) if before.get(tid) != after.get(tid)]
            elif field == "info_events":
                saved_actions = self.session._saved_project_state[0]
                commands = {command_key(command): command for command in self.session.commands}
                operations = [(command, True) for key, command in reversed(saved_actions.items())
                              if key not in commands and isinstance(command, EditCommand) and command.op == "set_info_events"]
                operations.extend((command, False) for key, command in commands.items()
                                  if key not in saved_actions and command.op == "set_info_events")
                parts = []
                for index, (old, new) in enumerate(event_differences(before, after, operations)):
                    event = new or old
                    label = f"{tr('Event')} · {event['type']} · {event['start']}–{event['end']}"
                    parts.append((index, label, old, new))
            elif field == "camera_anchor_keyframes":
                parts = []
                for frame in sorted(before.keys() | after.keys(), key=int):
                    old, new = before.get(frame, ()), after.get(frame, ())
                    if not old and not new and (frame in before) != (frame in after):
                        parts.append(((frame, None), tr("Keyframe {frame}", frame=frame), frame in before, frame in after))
                    for index, (a, b) in enumerate(zip_longest(old, new)):
                        if a != b:
                            parts.append(((frame, index), tr("Frame {frame} · Anchor {anchor}", frame=frame, anchor=index + 1), a, b))
            else:
                parts = [(None, tr(field), before, after)]
            for index, (part, label, old, new) in enumerate(parts):
                key = f"{field}/{index}"
                result[key] = RestoreItem(key, field, label, old, new, part)
        return result

    def refresh_pending_project_state(self):
        actions, history, fields, reason = self.pending_project_changes()
        self.session.dirty = bool(actions or fields or reason)
        if not hasattr(self, "history_pending_btn"):
            return
        count = len(actions) + len(self.pending_restore_items(fields)) + bool(reason)
        self.history_pending_btn.setText(tr("Unsaved changes ({count})", count=count))
        self.history_pending_btn.setEnabled(bool(count))
        signature = (self.session._document_generation, tuple(sorted(history)), fields, reason)
        if signature != getattr(self, "_history_pending_signature", None):
            self._history_pending_signature = signature
            self._history_table_dirty = True
            if self.tabs.currentWidget() is self.history_table.parentWidget():
                self.update_history_table()
        if (refresh := getattr(self, "_refresh_pending_changes_dialog", None)) is not None:
            refresh()

    def revert_pending_field(self, key):
        _, _, fields, _ = self.pending_project_changes()
        if key not in fields or not self.prepare_for_annotation_edit():
            return
        before = self.session._saved_project_state[1]
        restore = {key: before.get(key)}
        if key in {"nest_x_px", "nest_y_px", "hive_reference_frame"}:
            restore.update({name: before.get(name) for name in ("nest_x_px", "nest_y_px", "hive_reference_frame")})
        if key in {"analysis_start_frame", "analysis_end_frame"}:
            _, current = self.capture_project_state()
            start, end = (restore.get(name, current[name]) for name in ("analysis_start_frame", "analysis_end_frame"))
            if start is not None and end is not None and start > end:
                restore.update({name: before.get(name) for name in ("analysis_start_frame", "analysis_end_frame")})
        if key in {"camera_anchor_names", "camera_anchor_keyframes"} and "camera_anchor_names" in fields:
            restore.update({name: before.get(name) for name in
                            ("camera_anchor_names", "camera_anchor_keyframes", "camera_anchor_count")})
        linked = fields.keys() & (restore.keys() - {key})
        if linked:
            message = tr("Restore the saved values of these linked fields?") + "\n\n"
            message += "\n".join(str(tr(name)) for name in sorted(linked | {key}))
            if QMessageBox.question(self, tr("Restore saved value"), message,
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.restore_project_fields(restore, reason="Restored saved value")

    def revert_pending_item(self, key):
        _, _, fields, _ = self.pending_project_changes()
        item = self.pending_restore_items(fields).get(key)
        if item is None:
            return
        if item.part is None:
            return self.revert_pending_field(item.field)
        if not self.prepare_for_annotation_edit():
            return
        if item.field == "markers":
            graph = self.marker_graph()
            graph[item.part] = item.before
            coordinates = {row["key"] for row in self.marker_definitions() if row["kind"] == "coordinate"}
            try:
                for name in coordinates:
                    validate_marker_reference(name, reference_key(graph.get(name)), coordinates, graph)
                if (boundary := analysis_boundary(item.part)) and isinstance(item.before, int):
                    side, number = boundary
                    pair = analysis_boundary_key("end" if side == "start" else "start", number)
                    other = graph.get(pair)
                    if isinstance(other, int) and (item.before > other if side == "start" else item.before < other):
                        raise ValueError("Start must not be after End.")
            except ValueError as exc:
                QMessageBox.warning(self, tr("Restore saved value"), tr(str(exc)))
                return
            self.commit_info_points({"markers": graph}, note="Restored saved value", sync=False)
        elif item.field == "track_labels":
            self.set_track_label(item.part, item.before)
        elif item.field == "info_events":
            events = self.compact_session_events()
            edits = []
            if item.after is not None:
                index = events.index(item.after)
                if item.before is None:
                    del events[index]
                else:
                    events[index] = item.before
                    edits.append(index)
            else:
                events.append(item.before)
            self.commit_info_events(events, note="Restored saved value", edited_indices=edits)
        elif item.field == "camera_anchor_keyframes":
            frame, index = item.part
            current = self.compact_camera_state()
            frames = current["keyframes"]
            if index is None:
                if item.before:
                    frames[frame] = []
                else:
                    frames.pop(frame, None)
            else:
                if index >= current["anchor_count"]:
                    self.statusBar().showMessage(tr("Restore the saved anchor count before restoring this slot."), 6000)
                    return
                points = frames.setdefault(frame, [])
                points.extend([None] * (index + 1 - len(points)))
                points[index] = item.before
                if not any(point is not None for point in points):
                    if self.session._saved_project_state[1]["camera_anchor_keyframes"].get(frame) == []:
                        frames[frame] = []
                    else:
                        frames.pop(frame)
            self.restore_project_fields({"camera_anchor_keyframes": frames}, reason="Restored saved value")

    def restore_project_fields(self, fields, *, reason):
        restore = dict(fields)
        if CAMERA_FIELDS & restore.keys():
            current = self.compact_camera_state()
            for field, name in (("camera_motion", "enabled"), ("camera_anchor_count", "anchor_count"),
                                ("camera_threshold", "threshold"), ("camera_hud_scale", "hud_scale"),
                                ("camera_anchor_keyframes", "keyframes"), ("camera_anchor_names", "anchor_names"),
                                ("camera_motion_model", "model")):
                if field in restore:
                    current[name] = restore.pop(field)
            restore.update(camera_anchor_keyframes=current, camera_motion=current["enabled"])
        if "scale_calibration" in restore:
            restore["scale_px_per_cm"] = None
        preserve_legacy_camera = ("camera_anchor_keyframes" in restore and not self.camera_motion_keyframes
                                  and not fields.get("camera_anchor_keyframes") and bool(self.camera_motion_by_frame))
        self.apply_confirmed_bout_metadata(restore, reason=reason,
                                           preserve_legacy_camera=preserve_legacy_camera)
