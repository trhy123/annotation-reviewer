from dataclasses import dataclass
from uuid import uuid4
from bisect import bisect_right
from collections import deque

import pandas as pd

from core.reviewer_core import EditCommand, contiguous_ranges


class FrameIntervals:
    """Maintain disjoint inclusive ranges; sequential insertion touches one tail."""
    def __init__(self, frames=()):
        self.ranges = list(contiguous_ranges(sorted(frames)))

    def set(self, frame, present):
        ranges = self.ranges
        i = bisect_right(ranges, (frame, float('inf')))-1
        inside = i >= 0 and ranges[i][0] <= frame <= ranges[i][1]
        if present and not inside:
            left = i >= 0 and ranges[i][1] == frame-1
            right = i+1 < len(ranges) and ranges[i+1][0] == frame+1
            if left and right:
                ranges[i:i+2] = [(ranges[i][0], ranges[i+1][1])]
            elif left:
                ranges[i] = (ranges[i][0], frame)
            elif right:
                ranges[i+1] = (frame, ranges[i+1][1])
            else:
                ranges.insert(i+1, (frame, frame))
        elif not present and inside:
            a, b = ranges[i]
            ranges[i:i+1] = ([(a, frame-1)] if a < frame else []) + ([(frame+1, b)] if frame < b else [])


@dataclass(frozen=True)
class TrackingSettings:
    search_mode: str = "Predict"
    search_width: int = 90
    search_height: int = 90
    threshold: float = 0.72
    margin: float = 0.06
    evolution: float = 0.05
    tether: float = 0.10
    stop: str = "Poor match"
    weights: tuple = (0.35, 0.30, 0.15, 0.15, 0.05)
    search_offset: tuple = (0., 0.)
    fixed_center: tuple | None = None
    rotation_range: float = 0.0
    scale_range: float = 0.0
    mark_offset: tuple = (0., 0.)
    prefetch: bool = True
    match_workers: int = 4
    weight_mode: str = 'Calibrated'
    background_box: tuple | None = None
    candidate_strategy: str = 'Combined'
    candidate_budget: int = 12
    color_method: str = 'Mean'
    guard_update: bool = False
    update_score: float = .85
    update_margin: float = .10
    update_streak: int = 3
    search_rotation: float = 0.0


class TrackingBuffer:
    """Only Python dictionaries change on the manual input path."""

    def __init__(self, session, track_id, class_name, mode):
        self.video_path = getattr(session, 'video_path', None)
        self.track_id = int(track_id)
        self.class_name = class_name.strip().lower()
        if not self.class_name:
            raise ValueError("Class cannot be empty")
        self.mode = mode
        self.token = uuid4().hex
        self.rows = {}
        self.revisions = {}
        self.version = 0
        self.deleted = set()
        self.undo_steps = []
        self.redo_steps = []
        self.frame_steps = {}
        self.original = {}
        # Snapshot just this track once, never scan pandas for every click.
        for row in session.track_rows(track_id).to_dict("records"):
            self.original.setdefault(int(row["frame"]), []).append(row)
        self.first_frame = min(self.original, default=None)
        self.last_frame = max(self.original, default=None)
        self.visible_intervals = FrameIntervals(self.original)
        self.pending_intervals = FrameIntervals()
        self.changes = deque(maxlen=2048)
        self.recovery_blocks = {}
        self.recovery_dirty = set()

    def position_row(self, frame, box, source, **scores):
        original = self.original.get(frame, [])
        row = dict(original[0]) if original else {
            "_review_uid": f"track:{self.token}:{frame}",
            "_source_row_index": -1,
            "detected": 0, "confidence": float("nan"),
            "source": "manual_edit", "state": "active", "analysis_keep": 1,
        }
        row.update(frame=frame, track_id=self.track_id, **{"class": self.class_name})
        row.update({k: float(box[k]) for k in ("x", "y", "w", "h")})
        for key in ("best_score", "second_score", "margin", "assist_confidence", "match_rotation_deg", "match_scale", "template_frame", "recognition_x", "recognition_y"):
            if key in row:
                row[key] = float("nan")
        row.update(position_source=source, **scores)
        from media.video_timeline import get_video_timeline, capture_picture_refs
        book = get_video_timeline(self.video_path)
        if book is not None and not book.active:
            row.pop('_picture_refs', None)
            if source in {'curve_edit', 'curve_fill'}:
                # These points belong to an existing annotation trajectory,
                # whose frame membership is already ordinal.
                row['_picture_refs'] = [(['frame'], {'ordinal': frame})]
            else:
                capture_picture_refs(row, book)
            row['_picture_serial'] = self.version+1
        if bool(row.get("_bind_derived", False)) and pd.notna(row.get("_bind_derived")):
            row["_bind_modified"] = True
        return row

    def put(self, frame, box, source, **scores):
        frame = int(frame)
        before = self.snapshot(frame)
        row = self.position_row(frame, box, source, **scores)
        self.rows[frame] = row
        self.deleted.discard(frame)
        self.touch(frame)
        self.first_frame = frame if self.first_frame is None else min(self.first_frame, frame)
        self.last_frame = frame if self.last_frame is None else max(self.last_frame, frame)
        self.record(frame, before)
        return row

    def snapshot(self, frame):
        row = self.rows.get(frame)
        return (dict(row) if row is not None else None, frame in self.deleted)

    def record(self, frame, before):
        step = dict(frame=frame, before=before, after=self.snapshot(frame))
        from media.video_timeline import get_video_timeline, capture_picture_refs
        capture_picture_refs(step, get_video_timeline(self.video_path))
        self.undo_steps.append(step)
        self.redo_steps.clear()
        self.frame_steps[frame] = step

    def delete(self, frame):
        if frame in self.deleted or (frame not in self.rows and frame not in self.original):
            return False
        before = self.snapshot(frame)
        self.rows.pop(frame, None)
        if frame in self.original:
            self.deleted.add(frame)
        self.touch(frame)
        self.record(frame, before)
        return True

    def delete_ranges(self, ranges):
        frames=sorted(f for f in self.rows.keys() | self.original.keys() if any(a<=f<=b for a,b in ranges))
        changes=[]
        for frame in frames:
            if self.delete(frame):
                changes.append(self.undo_steps.pop())
        if changes:
            self.undo_steps.append(dict(frame=changes[0]['frame'],changes=changes))
            self.frame_steps.clear()
        return len(changes)

    def undo(self, redo=False):
        source, target = (self.redo_steps, self.undo_steps) if redo else (self.undo_steps, self.redo_steps)
        if not source:
            return None
        step = source.pop()
        for change in step.get('changes',[step]):
            frame = change['frame']
            row, deleted = change['after' if redo else 'before']
            if row is None:
                self.rows.pop(frame, None)
            else:
                self.rows[frame] = dict(row)
            self.deleted.discard(frame)
            if deleted:
                self.deleted.add(frame)
            self.touch(frame)
        self.frame_steps.clear()
        target.append(step)
        return step['frame']

    def amend(self, frame):
        # Async Assist belongs to the originating point, never a separate step.
        if frame in self.frame_steps:
            self.frame_steps[frame]['after'] = self.snapshot(frame)

    def touch(self, frame):
        self.revisions[frame] = self.revisions.get(frame, 0) + 1
        self.version += 1
        self.visible_intervals.set(frame, frame not in self.deleted and (frame in self.rows or frame in self.original))
        self.pending_intervals.set(frame, frame in self.rows and frame not in self.deleted)
        self.changes.append((self.version, frame))
        self.recovery_dirty.add(frame//256)

    def frozen_blocks(self):
        for block in self.recovery_dirty:
            self.recovery_blocks[block] = tuple(dict(self.rows[f]) for f in range(block*256, (block+1)*256) if f in self.rows)
        self.recovery_dirty.clear()
        return tuple(self.recovery_blocks.values())

    def merged_rows(self):
        rows = {frame: values[0] for frame, values in self.original.items()}
        rows.update(self.rows)
        for frame in self.deleted:
            rows.pop(frame, None)
        return rows

    def command(self, pending_rows=None):
        rows = self.rows if pending_rows is None else pending_rows
        if not rows and not self.deleted:
            return None
        added, modified, removed = [], [], []
        command = EditCommand("tracking_session", note=f"{self.mode} Track Session")
        for frame, pending in sorted(rows.items()):
            row = dict(pending)
            row.update(review_edit_time=command.created_at, review_edit_op="tracking_session",
                       review_edit_note=command.note,
                       review_edit_status="modified" if frame in self.original else "added")
            if frame in self.original:
                modified.append(row)
                removed.extend(self.original[frame])
            else:
                added.append(row)
        command.params = {"track_id": self.track_id, "class": self.class_name,
                          "ranges": contiguous_ranges(rows.keys() | self.deleted),
                          "added_rows": added, "modified_rows": modified,
                          "removed_rows": removed, "mode": self.mode}
        for frame in self.deleted:
            removed.extend(self.original.get(frame, []))
        return command

    def remapped(self, timeline, mapper):
        """Prepare a remapped copy without discarding local point Undo/Redo."""
        import copy
        from media.video_timeline import capture_picture_refs, resolve_picture_refs
        result = copy.deepcopy(self)
        rows = {}
        for row in sorted(result.rows.values(), key=lambda r: r.get('_picture_serial', 0)):
            capture_picture_refs(row, timeline)
            row = resolve_picture_refs(row, mapper)
            rows[int(row['frame'])] = row
        result.rows = rows
        result.deleted = {mapper(timeline.reference(f)) for f in self.deleted}
        result.undo_steps = [resolve_picture_refs(s, mapper) for s in result.undo_steps]
        result.redo_steps = [resolve_picture_refs(s, mapper) for s in result.redo_steps]
        result.frame_steps = {}
        result.revisions = {}
        result.visible_intervals = FrameIntervals(result.original.keys() | rows.keys())
        result.pending_intervals = FrameIntervals(rows)
        result.changes.clear()
        result.recovery_blocks.clear()
        result.recovery_dirty.clear()
        for frame in rows.keys() | result.deleted:
            result.touch(frame)
        result.first_frame = min(result.original.keys() | rows.keys(), default=None)
        result.last_frame = max(result.original.keys() | rows.keys(), default=None)
        return result


def centered_box(x, y, width, height, image_width, image_height, *, allow_outside=False):
    if allow_outside:
        return {"x": float(x), "y": float(y),
                "w": max(1., float(width)), "h": max(1., float(height))}
    width = min(max(1., float(width)), float(image_width))
    height = min(max(1., float(height)), float(image_height))
    return {"x": min(max(width / 2, x), image_width - width / 2),
            "y": min(max(height / 2, y), image_height - height / 2),
            "w": width, "h": height}


@dataclass(frozen=True)
class DeferredTrackingRecovery:
    session: object
    original: dict
    blocks: tuple
    deleted: frozenset
    track_id: int
    class_name: str
    mode: str

    def materialize(self):
        snapshot = self.session.copy_for_recovery()
        buffer = TrackingBuffer.__new__(TrackingBuffer)
        buffer.original, buffer.deleted = self.original, self.deleted
        buffer.rows = {row['frame']: row for block in self.blocks for row in block}
        buffer.track_id, buffer.class_name, buffer.mode = self.track_id, self.class_name, self.mode
        command = buffer.command()
        if command is not None:
            snapshot.add_command(command)
        return snapshot
