"""Picture identities for edits made while the decoded-frame index is building.

References are plain dictionaries so History and recovery snapshots retain them.
The source CSV is already in ordinal coordinates and is never relabelled here.
"""
import bisect
import copy
import math
import threading
from pathlib import Path


def format_video_time(seconds, *, milliseconds=True, show_hours=None):
    total_ms = max(0, round(float(seconds)*1000))
    total_s, ms = divmod(total_ms, 1000)
    total_m, second = divmod(total_s, 60)
    hour, minute = divmod(total_m, 60)
    with_hours = hour > 0 if show_hours is None else show_hours
    text = f'{hour}:{minute:02d}:{second:02d}' if with_hours else f'{total_m:02d}:{second:02d}'
    return text+f'.{ms:03d}' if milliseconds else text


def parse_video_time(text):
    parts = str(text).strip().split(':')
    if len(parts) not in (2, 3) or not all(part.isdecimal() for part in parts[:-1]):
        raise ValueError('Use m:ss.SSS or h:mm:ss.SSS.')
    second = float(parts[-1])
    minute = int(parts[-2])
    if not math.isfinite(second) or not 0 <= second < 60 or (len(parts) == 3 and minute >= 60):
        raise ValueError('Minutes and seconds must be below 60.')
    return (int(parts[0])*3600 if len(parts) == 3 else 0)+minute*60+second


class UnresolvedPicture(ValueError):
    pass


class VideoTimeline:
    def __init__(self, path, fps, future):
        self.path = str(Path(path).resolve())
        self.fps = float(fps) if fps > 0 else 25.
        self.future = future
        self.identities = {}
        self.active = False
        self.epoch = 0
        self.lock = threading.RLock()

    def remember(self, frame, *, seconds=None, ordinal=None):
        if ordinal is not None:
            ref = {'ordinal': int(ordinal)}
            if seconds is not None and math.isfinite(seconds) and seconds >= 0:
                ref['seconds'] = float(seconds)
        elif seconds is not None and math.isfinite(seconds) and seconds >= 0:
            ref = {'seconds': float(seconds)}
        else:
            ref = {'unresolved': int(frame)}
        with self.lock:
            self.identities[int(frame)] = ref
        return ref

    def reference(self, frame):
        frame = int(frame)
        with self.lock:
            if self.active:
                return {'ordinal': frame}
            ref = self.identities.get(frame)
            if ref is None:
                if self.indexed_seconds(frame) is not None:
                    return {'ordinal': frame}
                return {'seconds': (frame-1)/self.fps, 'boundary': True}
            return dict(ref)

    def mapper(self, index):
        return PictureMapper(index)

    def indexed_frame_at(self, seconds, *, nearest=False):
        raw = getattr(self.future, "partial_raw_pts", ())
        if not getattr(self.future, "partial_valid", False) or not raw:
            return None
        size = len(raw)
        if not getattr(self.future, "partial_valid", False):
            return None
        value = float(seconds) + raw[0]
        if value < raw[0]-1e-7 or value > raw[size-1]+1e-7:
            return None
        pos = max(0, bisect.bisect_right(raw, value+1e-7, hi=size)-1)
        if nearest and pos+1 < size and abs(raw[pos+1]-value) < abs(raw[pos]-value):
            pos += 1
        return pos+1

    def indexed_seconds(self, frame):
        raw = getattr(self.future, "partial_raw_pts", ())
        size = len(raw)
        if getattr(self.future, "partial_valid", False) and 1 <= frame <= size:
            return raw[frame-1]-raw[0]
        return None

    def can_edit(self, frame):
        # A decoded ordinal, measured timestamp or nominal boundary can be replayed.
        # A decoder that explicitly failed to identify the picture must not be guessed.
        return 'unresolved' not in self.reference(frame)

    def preview_picture_known(self, frame):
        with self.lock:
            ref = self.identities.get(int(frame), {})
        if "ordinal" in ref:
            return ref["ordinal"] == frame
        return "seconds" in ref and self.indexed_frame_at(ref["seconds"]) == frame

    def snapshot_identities(self):
        with self.lock:
            return {f: dict(ref) for f, ref in self.identities.items()} if not self.active else {}

    def activate(self):
        with self.lock:
            self.active = True
            self.epoch += 1
            self.identities.clear()


class PictureMapper:
    def __init__(self, index):
        self.index = index
        raw = index.raw_pts or index.pts
        first = next((t for t in raw if t is not None and math.isfinite(t)), 0.)
        self.origin = first if index.seekable else 0.
        self.pictures = None if index.seekable else sorted(
            (float(t)-first, i+1) for i, t in enumerate(raw) if t is not None and math.isfinite(t))
        self.times = raw if self.pictures is None else [t for t, _ in self.pictures]

    def __call__(self, ref):
        if 'ordinal' in ref:
            return int(ref['ordinal'])
        if 'seconds' not in ref or not self.times:
            raise UnresolvedPicture('A preview picture has no usable timestamp; its edits remain pending.')
        t = float(ref['seconds']) + self.origin
        i = bisect.bisect_left(self.times, t)
        candidates = range(max(0, i-1), min(len(self.times), i+2))
        nearest = min(candidates, key=lambda j: abs(self.times[j]-t))
        if not ref.get('boundary'):
            if abs(self.times[nearest]-t) > .00001:
                raise UnresolvedPicture(f'Preview timestamp {t:.6f} is absent from the decoded index.')
            lo = bisect.bisect_left(self.times, t-.00001)
            hi = bisect.bisect_right(self.times, t+.00001)
            if hi-lo != 1:
                raise UnresolvedPicture(f'Preview timestamp {t:.6f} identifies multiple pictures.')
        return nearest+1 if self.pictures is None else self.pictures[nearest][1]


_timelines = {}
_timeline_paths = {}
_lock = threading.Lock()


def get_video_timeline(path):
    if not path:
        return None
    with _lock:
        text = str(path)
        key = _timeline_paths.get(text)
        if key is None:
            key = str(Path(path).resolve())
            _timeline_paths[text] = key
        return _timelines.get(key)


def begin_video_timeline(path, fps, future):
    key = str(Path(path).resolve())
    with _lock:
        _timeline_paths[str(path)] = key
        _timeline_paths[key] = key
        book = _timelines.get(key)
        if book is None or book.future is not future:
            book = VideoTimeline(path, fps, future)
            _timelines[key] = book
        return book


_FRAME_KEYS = {'frame_a', 'frame_b', 'frame', 'start_frame', 'end_frame', 'capture_frame', 'template_frame',
               'analysis_start_frame', 'analysis_end_frame', 'source_observation_frame', 'from_frame', 'to_frame',
               'placement_frame', 'created_frame', 'last_edited_frame'}
_RANGE_KEYS = {'ranges', 'gap_ranges', 'curve_ranges'}


def _reference_list(value):
    if value is None or (isinstance(value, float) and math.isnan(value)) or (
            isinstance(value, str) and not value.strip()):
        return ()
    if isinstance(value, (list, tuple)):
        return value
    raise UnresolvedPicture('Invalid picture identity metadata; edits are retained until it can be verified.')


def picture_fields(value, path=(), parent=''):
    if isinstance(value, dict):
        if path and _reference_list(value.get('_picture_refs')):
            return
        for key, child in value.items():
            if key.startswith('_picture') or key == 'geometry_change':
                continue
            loc = path+(key,)
            if key in _FRAME_KEYS or (key in {'start', 'end'} and parent == 'events'):
                if isinstance(child, (int, float)) and math.isfinite(child) and child > 0:
                    yield loc, int(child)
            elif key in _RANGE_KEYS:
                for i, bounds in enumerate(child or []):
                    for j, frame in enumerate(bounds):
                        yield loc+(i, j), int(frame)
            else:
                yield from picture_fields(child, loc, key)
    elif isinstance(value, (tuple, list)):
        for i, child in enumerate(value):
            yield from picture_fields(child, path+(i,), parent)


def _replace_at(value, path, replacement):
    key, *tail = path
    if isinstance(value, tuple):
        items = list(value)
        items[key] = _replace_at(items[key], tail, replacement) if tail else replacement
        return tuple(items)
    value[key] = _replace_at(value[key], tail, replacement) if tail else replacement
    return value


def capture_picture_refs(params, timeline):
    """Freeze identities now, not from a mutable navigation cache at save time."""
    if timeline is None or timeline.active or _reference_list(params.get('_picture_refs')):
        return
    refs = [(list(path), timeline.reference(frame))
            for path, frame in picture_fields(params)]
    if refs:
        params['_picture_refs'] = refs
    else:
        params.pop('_picture_refs', None)


def capture_command_pictures(session, command):
    timeline = get_video_timeline(getattr(session, 'video_path', None))
    # Imported detector output already counts decoded pictures independently.
    params = command.params
    if params.get('import_source_csv') or _reference_list(params.get('_picture_refs')):
        return
    capture_picture_refs(params, timeline)
    if not params.get('_picture_refs') or command.op not in ('set_info_events', 'set_info_points', 'set_scale_calibration'):
        return
    # Metadata commands contain the whole table. Editing a note or endpoint
    # must not re-stamp unchanged observations with the current seek position.
    if command.op == 'set_info_events':
        previous = session.working_info_events
        retained = {}
        for i, event in enumerate(params['events']):
            old = next((a for a, b in params.get('_event_replacements', ()) if b == event), event)
            if old in previous:
                j = previous.index(old)
                for field in ('start', 'end'):
                    if old[field] == event[field]:
                        retained[('events', i, field)] = ('events', j, field)
        prior = next((c.params for c in reversed(session.commands) if c.op == command.op), {})
    else:
        scale = command.op == 'set_scale_calibration'
        previous = {'scale_calibration': session.scale_calibration} if scale else {'values': session.working_info_points}
        old_fields = dict(picture_fields(previous))
        retained = {path: path for path, frame in picture_fields(params) if old_fields.get(path) == frame}
        prior = next((c.params for c in reversed(session.commands) if c.op == command.op
                      and (scale or 'markers' in c.params.get('values', {}))), {})
    frozen = {tuple(path): ref for path, ref in prior.get('_picture_refs', ())}
    refs = []
    for path, ref in params['_picture_refs']:
        old_path = retained.get(tuple(path))
        if old_path is not None:
            if old_path not in frozen:
                continue  # Existing decoded ordinal.
            ref = frozen[old_path]
        refs.append((path, ref))
    params['_picture_refs'] = refs


def has_picture_refs(value):
    if isinstance(value, dict):
        return bool(_reference_list(value.get('_picture_refs'))) or any(has_picture_refs(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(has_picture_refs(v) for v in value)
    return False


def session_has_picture_refs(session):
    """Check pending frame identities in current rows and both History branches."""
    if any(has_picture_refs(command.params)
           for commands in (session.commands, session.redo_commands) for command in commands):
        return True
    frame = session.working_df
    return '_picture_refs' in frame and any(
        bool(_reference_list(value))
        for value in frame['_picture_refs'])


def resolve_picture_refs(params, mapper):
    result = copy.deepcopy(params)
    refs = _reference_list(result.pop('_picture_refs', None))
    for path, ref in refs:
        frame = mapper(ref)
        result = _replace_at(result, path, frame)
        if path[-1] in ('source_observation_frame', 'created_frame') and mapper.index.seekable:
            observed = result
            for part in path[:-1]:
                observed = observed[part]
            timestamp = round(mapper.index.pts[frame-1] * 1e6)
            if path[-1] == 'created_frame':
                observed['created_timestamp_us'] = timestamp
            else:
                observed.update(source_observation_pts=timestamp, timestamp_source='pts')
    def children(value):
        if isinstance(value, dict):
            if '_picture_refs' in value:
                return resolve_picture_refs(value, mapper)
            return {k: children(v) for k, v in value.items()}
        if isinstance(value, list):
            return [children(v) for v in value]
        if isinstance(value, tuple):
            return tuple(children(v) for v in value)
        return value
    result = children(result)
    return result


def reconcile_session(session, timeline, index, *, replay=False):
    """Prepare all History replacements before mutation, then replay once.

    Replaying range/interpolation commands recomputes their frame-dependent
    results. The original CSV and pre-existing commands retain their ordinals.
    """
    # Rebuild can only retain working rows represented by replayable commands.
    # Refuse orphan picture references before replacing any History payloads.
    if '_picture_refs' in session.working_df:
        mask = session.working_df['_picture_refs'].map(lambda value: bool(_reference_list(value)))
        pending = session.working_df.loc[mask].to_dict('records')
        if pending:
            outputs = {}

            def collect(value):
                if isinstance(value, dict):
                    for key, child in value.items():
                        if key in {'added_rows', 'modified_rows', 'add_rows'}:
                            for row in child or []:
                                identity = (row.get('_review_uid'), row.get('frame'))
                                outputs.setdefault(identity, []).append(_reference_list(row.get('_picture_refs')))
                        else:
                            collect(child)
                elif isinstance(value, (tuple, list)):
                    for child in value:
                        collect(child)

            for command in session.commands:
                collect(command.params)
            for row in pending:
                identity = (row.get('_review_uid'), row.get('frame'))
                if _reference_list(row['_picture_refs']) not in outputs.get(identity, []):
                    raise UnresolvedPicture('A pending annotation has no replayable edit; its rows are retained unchanged.')
    mapper = timeline.mapper(index)
    commands = session.commands+session.redo_commands
    replacements = []
    for command in commands:
        if has_picture_refs(command.params):
            params = resolve_picture_refs(command.params, mapper)
            if command.op == 'tracking_session':
                params['_picture_rebase'] = True
            replacements.append((command, command.params, params))
    if not replacements and not replay:
        return mapper
    was_dirty = session.dirty
    try:
        for command, _, params in replacements:
            command.params = params
        session.rebuild()
        session.dirty |= was_dirty
    except Exception:
        for command, original, _ in replacements:
            command.params = original
        session.rebuild()
        raise
    return mapper


def remap_camera_keyframes(points, baseline, references, mapper):
    result = copy.deepcopy(points)
    additions = []
    for frame, ref in references.items():
        frame = int(frame)
        if frame not in points:
            continue
        additions.append((mapper(ref), points[frame]))
        if frame in baseline:
            result[frame] = copy.deepcopy(baseline[frame])
        else:
            result.pop(frame, None)
    for frame, value in additions:
        result[frame] = copy.deepcopy(value)
    return result


def reconcile_staged_steps(session, steps, timeline, mapper):
    """Replay Continuous edits, reconstructing small before/after row deltas."""
    import pandas as pd
    result = []
    for old in steps:
        step = dict(old)
        commands = []
        for command in old['commands']:
            command = copy.copy(command)
            params = copy.deepcopy(command.params)
            capture_picture_refs(params, timeline)
            command.params = resolve_picture_refs(params, mapper)
            commands.append(command)

        def touched():
            df = session.working_df
            if df.empty:
                return df.copy()
            mask = pd.Series(False, index=df.index)
            for command in commands:
                for a, b in command.params.get('ranges', []):
                    mask |= df['frame'].between(min(a, b), max(a, b)) & df['track_id'].eq(command.params.get('track_id'))
            return df.loc[mask].copy()
        before = touched()
        for command in commands:
            if not session.apply_incremental(command):
                session.working_df = session._apply_command(session.working_df, command)
                session.rebuild_indexes()
        step['before'] = dict(old['before'], rows=before)
        step['after'] = dict(old['after'], rows=touched())
        step['commands'] = commands
        step['frame'] = mapper(timeline.reference(old['frame']))
        if 'added_frames' in step:
            step['added_frames'] = [frame for command in commands if command.op == 'add'
                                    for start,end in command.params.get('ranges', [])
                                    for frame in range(min(start,end), max(start,end)+1)]
        result.append(step)
    return result


def stamp_manual_rows(rows, timeline, shift):
    if timeline is not None and not timeline.active:
        for row in rows:
            row['_picture_manual'] = dict(reference=timeline.reference(
                int(row['manual_frame_in_video'])+int(shift)), shift=int(shift))


def remap_manual_bundle(bundle, mapper):
    """Only newly created points carry provenance; imported source rows stay fixed."""
    if bundle is None or not any('_picture_manual' in t for t in bundle.tracks):
        return bundle
    import pandas as pd
    result = copy.deepcopy(bundle)
    for track in result.tracks:
        if '_picture_manual' not in track:
            continue
        for index, value in track['_picture_manual'].items():
            if isinstance(value, dict):
                frame = mapper(value['reference'])-value['shift']
                track.at[index, 'manual_frame_in_video'] = frame
                track.at[index, 'frame_reverse_abs'] = frame
        track.drop(columns=['_picture_manual'], inplace=True)
    result.raw_df = pd.concat(result.tracks, ignore_index=True) if result.tracks else pd.DataFrame()
    return result
