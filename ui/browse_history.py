"""Transient navigation history; it never changes annotation History or data."""
from app.i18n import tr
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import wraps
import time

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QApplication, QAbstractSpinBox, QLineEdit, QPlainTextEdit, QTextEdit, QWidget
from ui.widgets import QComboBox

from media.mpv import PlaybackState
from media.video_timeline import get_video_timeline, UnresolvedPicture
from core.reviewer_core import bool_keep_mask


@dataclass(frozen=True)
class BrowseEntry:
    frame: int
    selection: tuple = ()
    picture: dict = field(default_factory=dict, compare=False)
    manual_pictures: tuple = field(default_factory=tuple, compare=False)


class BrowseStack:
    def __init__(self, *, selection=False):
        self.entries = []
        self.index = -1
        self.selection = selection
        self.last_step = -1.

    def key(self, entry):
        return entry.selection if self.selection else entry.frame

    def record(self, before, after, *, step=False, now=None):
        now = time.monotonic() if now is None else now
        if self.key(before) == self.key(after):
            return
        coalesce = step and self.index == len(self.entries)-1 and now-self.last_step <= .5
        if not self.entries:
            self.entries.append(before)
            self.index = 0
        elif self.key(self.entries[self.index]) != self.key(before):
            self.entries = self.entries[:self.index+1] + [before]
            self.index += 1
            coalesce = False
        elif not self.selection:
            # A seek between selections must not overwrite the frame where the previous object was picked.
            self.entries[self.index] = before
        self.entries = self.entries[:self.index+1]
        if coalesce and self.index > 0:
            self.entries[self.index] = after
        else:
            self.entries.append(after)
            self.index += 1
        if len(self.entries) > 500:
            self.entries = self.entries[-500:]
            self.index = len(self.entries)-1
        self.last_step = now if step else -1.

    def move(self, direction, current):
        # Playback is not recorded, but its current position remains a return point.
        if direction < 0 and (not self.entries or self.key(current) != self.key(self.entries[self.index])):
            self.record(self.entries[self.index] if self.entries else current, current)
        target = self.index + direction
        if not 0 <= target < len(self.entries):
            return None
        self.index = target
        self.last_step = -1.
        return self.entries[target]


def browse_navigation(*, step=False):
    def decorate(method):
        @wraps(method)
        def call(window, *args, **kwargs):
            history = getattr(window, 'browse_history', None)
            enabled = kwargs.get('browse', True)
            frame = args[0] if args else kwargs['delta' if step else 'frame']
            if (history is None or history.suppressed or not enabled or history.scrub_origin is not None
                    or (getattr(window, '_loading_depth', 0) and not history.selection_depth)):
                return method(window, *args, **kwargs)
            before = history.capture()
            with history.suspend():
                result = method(window, *args, **kwargs)
            target = window.navigation_frame(before.frame + int(frame) if step else frame)
            history.positions.record(before, history.capture(frame=target), step=step)
            return result
        return call
    return decorate


def browse_selection(method):
    @wraps(method)
    def call(window, *args, **kwargs):
        history = getattr(window, 'browse_history', None)
        if (history is None or history.suppressed or history.selection_depth
                or getattr(window, '_table_updating', False) or getattr(window, '_loading_depth', 0)):
            return method(window, *args, **kwargs)
        before = history.capture(selection=True)
        history.selection_depth += 1
        try:
            result = method(window, *args, **kwargs)
        finally:
            history.selection_depth -= 1
        history.selections.record(before, history.capture(selection=True))
        return result
    return call


class BrowseHistory(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.suppressed = self.selection_depth = 0
        self.scrub_origin = None
        self.reset()
        QApplication.instance().installEventFilter(self)

    @contextmanager
    def suspend(self):
        self.suppressed += 1
        try:
            yield
        finally:
            self.suppressed -= 1

    def reset(self, *, selection_only=False):
        self.selections = BrowseStack(selection=True)
        if not selection_only:
            self.positions = BrowseStack()
            self.scrub_origin = None

    def frame(self):
        window = self.window
        for name in ('mpv_gl_queued_frame', 'exact_paused_pending_frame', 'mpv_gl_pending_frame'):
            frame = getattr(window, name, None)
            if frame is not None:
                return int(frame)
        return int(window.current_frame)

    def capture(self, *, frame=None, selection=False):
        window = self.window
        frame = self.frame() if frame is None else int(frame)
        book = get_video_timeline(window.session.video_path)
        picture = book.reference(frame) if book is not None else {'ordinal': frame}
        values = ()
        manual_pictures = ()
        if selection:
            whole = set(window.selected_manual_whole_track_names)
            partial = frozenset(key for key in window.selected_manual_keys if key[0] not in whole)
            # current_active_row follows playback. Only store the user's selected records.
            uids = frozenset(window.selected_uids)
            active_uid = window.active_uid if window.active_uid in uids else min(uids, default=None)
            values = (frozenset(window.selected_track_ids), uids,
                      frozenset(whole), partial, window.active_track_id, active_uid,
                      window.active_manual_track_name if whole or partial else None,
                      window.active_manual_frame if partial else None,
                      window.selection_indicator_prefer_manual, window.hive_selected)
            if book is not None and not book.active:
                manual_pictures = tuple((key, book.reference(key[1])) for key in partial if key[1] is not None)
        return BrowseEntry(frame, values, picture, manual_pictures)

    def observe_frame(self, frame):
        for stack in (self.positions, self.selections):
            if stack.index >= 0 and stack.entries[stack.index].frame == frame:
                entry = stack.entries[stack.index]
                if entry.picture.get('boundary') or 'unresolved' in entry.picture:
                    book = get_video_timeline(self.window.session.video_path)
                    if book is not None:
                        stack.entries[stack.index] = replace(entry, picture=book.reference(frame))

    def begin_scrub(self):
        if not self.suppressed:
            self.scrub_origin = self.capture()

    def end_scrub(self, frame):
        before, self.scrub_origin = self.scrub_origin, None
        if before is not None and not self.suppressed:
            self.positions.record(before, self.capture(frame=self.window.navigation_frame(frame)))

    def reconcile(self, mapper):
        for stack in (self.positions, self.selections):
            entries, index = [], -1
            for old_index, entry in enumerate(stack.entries):
                try:
                    frame = mapper(entry.picture)
                except UnresolvedPicture:
                    continue  # Navigation hints must not block annotation reconciliation.
                selection = entry.selection
                if selection and entry.manual_pictures:
                    keys = set(selection[3])
                    manual_frame = selection[7]
                    for key, reference in entry.manual_pictures:
                        keys.discard(key)
                        try:
                            mapped_frame = mapper(reference)
                        except UnresolvedPicture:
                            continue
                        keys.add((key[0], mapped_frame, key[2]))
                        if key[1] == manual_frame:
                            manual_frame = mapped_frame
                    selection = selection[:3] + (frozenset(keys),) + selection[4:7] + (manual_frame,) + selection[8:]
                entries.append(replace(entry, frame=frame, selection=selection, picture={'ordinal': frame}, manual_pictures=()))
                if old_index <= stack.index:
                    index = len(entries)-1
            stack.entries, stack.index = entries, max(0, index) if entries else -1
        self.scrub_origin = None

    def restore_selection(self, entry):
        window = self.window
        ids, uids, whole, partial, active_id, active_uid, name, manual_frame, prefer_manual, hive = entry.selection
        ids = {tid for tid in ids if window.session.track_frames(tid, kept_only=True)}
        uids = {uid for uid in uids if (row := window.session.row_by_uid(uid)) is not None
                and bool(bool_keep_mask(row.to_frame().T).iloc[0])}
        available = set()
        names = set(whole) | {key[0] for key in partial}
        if names:
            rows = window.manual_track_rows()
            if not rows.empty:
                rows = rows[rows['manual_track_name'].astype(str).isin(names)]
                available = {window.manual_point_key(row) for row in rows.to_dict('records')}
        whole = set(whole) & {key[0] for key in available}
        keys = set(partial) & available
        keys.update(key for key in available if key[0] in whole)
        window.release_binding_table_field_source()
        window.release_id_input_user_ownership()
        window.selected_track_ids, window.selected_uids = ids, uids
        window.selected_manual_whole_track_names, window.selected_manual_keys = whole, keys
        window.active_track_id = active_id if active_id in ids else next(iter(sorted(ids)), None)
        window.active_uid = active_uid if active_uid in uids else next(iter(sorted(uids)), None)
        window.active_manual_track_name = name if any(key[0] == name for key in keys) else next(iter(sorted(whole)), None)
        window.active_manual_frame = manual_frame if keys else None
        window.selection_indicator_prefer_manual = bool(prefer_manual and keys)
        window.hive_selected = bool(hive)
        window.sync_range_after_id_selection()
        window.track_table_dirty = True
        # Only selection changed. Preserve summary contents and let the exact seek
        # refresh the visible sidebar once, after the target picture is confirmed.
        previous_guard = window._table_updating
        window._table_updating = True
        try:
            table = window.manual_summary_table
            selected_names = set(window.selected_manual_names())
            window.select_table_rows(table, [row for row in range(table.rowCount())
                if str(table.item(row, 0).data(Qt.ItemDataRole.UserRole)) in selected_names])
        finally:
            window._table_updating = previous_guard

    def browse(self, direction, *, selection=False):
        window = self.window
        stack = self.selections if selection else self.positions
        entry = stack.move(direction, self.capture(selection=selection))
        if entry is None:
            return
        self.scrub_origin = None
        with self.suspend():
            window.timer.stop()
            window.stop_decode_worker()
            window.native_set_paused(True)
            window.set_playback_state(PlaybackState.PAUSED)
            window.tracking_controller.navigation()
            if selection:
                self.restore_selection(entry)
            window.seek_frame(entry.frame, preserve_playback=False)
            window.request_selection_indicator(entry.frame)

    def eventFilter(self, watched, event):
        if (not isinstance(watched, QWidget)
                or watched.window() not in (self.window, self.window.canvas)):
            return False
        kind = event.type()
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
            button = event.button()
            if button in (Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton):
                if kind == QEvent.Type.MouseButtonPress:
                    self.browse(-1 if button == Qt.MouseButton.BackButton else 1,
                                selection=bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier))
                return True
        if kind != QEvent.Type.KeyPress:
            return False
        key, mods = event.key(), event.modifiers()
        alt, ctrl = bool(mods & Qt.KeyboardModifier.AltModifier), bool(mods & Qt.KeyboardModifier.ControlModifier)
        if key == Qt.Key.Key_Backspace and isinstance(QApplication.focusWidget(), (QLineEdit, QAbstractSpinBox, QComboBox, QTextEdit, QPlainTextEdit)):
            return False
        if mods & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.MetaModifier):
            return False
        direction = (-1 if key == Qt.Key.Key_Left else 1) if alt and key in (Qt.Key.Key_Left, Qt.Key.Key_Right) else None
        if key == Qt.Key.Key_Backspace and not alt:
            direction = -1
        if direction is not None:
            self.browse(direction, selection=ctrl)
            return True
        return False
