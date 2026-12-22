"""Revision-bound replay state for a whole SQLite project."""
from __future__ import annotations

import json
import zlib
from dataclasses import replace

import numpy as np
import pandas as pd

from core.annotation_store import command_value, restore_command_value


VERSION = 1
SESSION_FIELDS = (
    'analysis_start_frame', 'analysis_end_frame', 'capture_frame', 'hive_x_px', 'hive_y_px',
    'info_points', 'info_events', 'base_scale_px_per_cm', 'base_scale_calibration',
    'working_analysis_start_frame', 'working_analysis_end_frame', 'working_capture_frame',
    'working_hive_x_px', 'working_hive_y_px', 'working_info_points', 'working_info_events',
    'scale_px_per_cm', 'scale_calibration', 'original_columns',
    'base_track_labels', 'working_track_labels',
)
STACKS = ('manual_undo_stack', 'manual_redo_stack', 'camera_undo_stack', 'camera_redo_stack')
POINT_COLUMNS = {'info_points', 'annotation_reviewer_metadata'}


def undo_state_without_verification(state):
    if state is None:
        return state
    from core.boutlist_fields import point_command_without_verification, standard_points

    def clean_commands(commands):
        clean = []
        for command in commands:
            params = point_command_without_verification(command.params) if command.op == 'set_info_points' else command.params
            if params is not None:
                clean.append(command if params is command.params else replace(command, params=params))
        return clean

    state = dict(state)
    for key in ('commands', 'redo_commands'):
        state[key] = clean_commands(state[key])
    session_fields = dict(state['session_fields'])
    for key in ('info_points', 'working_info_points'):
        session_fields[key] = standard_points(session_fields[key])
    state['session_fields'] = session_fields
    for stack in STACKS:
        state[stack] = [
            {key: clean_commands(value) if key in ('session_commands', 'session_redo_commands', '_picture_session_commands') else value
             for key, value in snapshot.items()}
            for snapshot in state[stack]
        ]
    return state if state['commands'] or state['redo_commands'] or any(state[key] for key in STACKS) else None


class UndoCodec:
    def __init__(self, saved_rows: pd.DataFrame):
        self.rows = saved_rows
        self.uids = pd.Index(saved_rows['_review_uid'])

    def encode_frame(self, frame: pd.DataFrame):
        # Replay uses the original order, including rows since removed from the result.
        uids = frame.get('_review_uid')
        if uids is None:
            uids = ['orig:' + str(i) for i in range(len(frame))]
        positions = self.uids.get_indexer(uids)
        matched = positions >= 0
        identity = np.array_equal(positions, np.arange(len(frame)))
        if identity:
            taken = self.rows.iloc[:len(frame)]
            order = None
        else:
            taken = self.rows
            if len(self.rows):
                taken = self.rows.take(np.maximum(positions, 0))
                taken.index = pd.RangeIndex(len(taken))
            # A few inserted/deleted rows split an otherwise ordered table into a few runs.
            consecutive = (np.diff(positions) == 1) & matched[:-1] & matched[1:]
            consecutive |= ~matched[:-1] & ~matched[1:]
            starts = np.r_[0, np.flatnonzero(~consecutive) + 1]
            if 2 * len(starts) < len(positions):
                lengths = np.diff(np.r_[starts, len(frame)])
                order = {'runs': list(zip(positions[starts].tolist(), lengths.tolist()))}
            else:
                order = positions.tolist()
        columns = []
        for name in frame.columns:
            # The archive stores Points state separately from result table cells.
            if name in POINT_COLUMNS:
                continue
            column = frame[name].reset_index(drop=True)
            dtype = str(column.dtype)
            if name in taken and len(taken) == len(frame):
                original = taken[name]
                equal = column.eq(original) | (column.isna() & original.isna())
                changed = np.flatnonzero(~(matched & equal.fillna(False).to_numpy(dtype=bool)))
                columns.append([name, dtype, 'patch', changed.tolist(), command_value(column.iloc[changed].tolist())])
            elif not len(column):
                columns.append([name, dtype, 'constant', None])
            elif pd.api.types.is_integer_dtype(column.dtype) and np.array_equal(column.to_numpy(), np.arange(len(column))):
                columns.append([name, dtype, 'range'])
            elif pd.api.types.is_scalar(column.iloc[0]) and column.eq(column.iloc[0]).fillna(False).all():
                columns.append([name, dtype, 'constant', command_value(column.iloc[0])])
            else:
                columns.append([name, dtype, 'values', command_value(column.tolist())])
        return {
            '$type': 'review_frame', 'size': len(frame), 'columns': columns,
            'positions': order,
            'index': None if frame.index.equals(pd.RangeIndex(len(frame))) else command_value(frame.index.tolist()),
        }

    def decode_frame(self, value):
        size = int(value['size'])
        index = pd.RangeIndex(size)
        positions = value['positions']
        if positions is None:
            taken = self.rows.iloc[:size]
        elif len(self.rows):
            if isinstance(positions, dict):
                positions = np.concatenate([
                    np.full(count, -1, dtype=np.intp) if first < 0 else np.arange(first, first+count, dtype=np.intp)
                    for first, count in positions['runs']
                ])
            taken = self.rows.take(np.maximum(positions, 0))
        else:
            taken = self.rows
        columns = {}
        for name, dtype, kind, *data in value['columns']:
            if name in POINT_COLUMNS:
                continue
            if kind == 'patch':
                positions, values = data
                column = taken[name].reset_index(drop=True)
                if positions:
                    column = column.astype(object)
                    # An object Series keeps list/dict cells intact on assignment.
                    column.iloc[positions] = pd.Series(restore_command_value(values), dtype=object).to_numpy()
                columns[name] = column.astype(dtype, copy=False)
            elif kind == 'range':
                columns[name] = pd.Series(np.arange(size), dtype=dtype)
            elif kind == 'values':
                columns[name] = pd.Series(restore_command_value(data[0]), dtype=dtype)
            elif kind == 'constant':
                scalar = restore_command_value(data[0])
                columns[name] = pd.Series([scalar] * size, dtype=dtype)
            else:
                raise ValueError('Unknown undo column encoding.')
        if any(len(column) != size for column in columns.values()):
            raise ValueError('Undo table has inconsistent row counts.')
        frame = pd.DataFrame(columns, index=index, copy=False)
        if value['index'] is not None:
            frame.index = restore_command_value(value['index'])
        return frame

    def encode_extra(self, value):
        from core.reviewer_core import EditCommand
        from matching.manual_track_matching import ManualAlignment, ManualTrackBundle
        if isinstance(value, pd.DataFrame) and (
                '_review_uid' in value or {'frame', 'track_id', 'class', 'x', 'y', 'w', 'h'} <= set(value.columns)):
            return self.encode_frame(value)
        for kind, cls in (('edit_command', EditCommand), ('manual_alignment', ManualAlignment),
                          ('manual_bundle', ManualTrackBundle)):
            if isinstance(value, cls):
                state = vars(value).copy()
                # Keep the constructor payload readable by previous archive readers.
                wire = {'$type': kind}
                if kind == 'edit_command':
                    wire['interpolation_rule'] = state.pop('interpolation_rule', None)
                wire['state'] = command_value(state, extra=self.encode_extra)
                return wire
        return None

    def decode_extra(self, kind, value):
        if kind == 'review_frame':
            return self.decode_frame(value)
        if kind in ('edit_command', 'manual_alignment', 'manual_bundle'):
            from core.reviewer_core import EditCommand
            from matching.manual_track_matching import ManualAlignment, ManualTrackBundle
            cls = {'edit_command': EditCommand, 'manual_alignment': ManualAlignment, 'manual_bundle': ManualTrackBundle}[kind]
            state = restore_command_value(value['state'], extra=self.decode_extra)
            if kind == 'edit_command':
                state['interpolation_rule'] = value.get('interpolation_rule')
            return cls(**state)
        return None


def encode_undo_state(state, saved_rows):
    codec = UndoCodec(saved_rows)
    wire = command_value(state, extra=codec.encode_extra)
    return zlib.compress(json.dumps(wire, ensure_ascii=False, separators=(',', ':')).encode(), level=1)


def decode_undo_state(payload, saved_rows):
    from core.reviewer_core import EditCommand

    state = restore_command_value(json.loads(zlib.decompress(payload)), extra=UndoCodec(saved_rows).decode_extra)
    for name in ('base_track_labels', 'working_track_labels'):
        state['session_fields'].setdefault(name, {})
    if (not isinstance(state['base_df'], pd.DataFrame) or not isinstance(state['working_df'], pd.DataFrame)
            or set(state['session_fields']) != set(SESSION_FIELDS)
            or not isinstance(state['prior_count'], int) or state['prior_count'] < 0
            or not isinstance(state['manual_history_entries'], list)
            or not isinstance(state['history_sequence'], int)
            or not all(isinstance(command, EditCommand) for key in ('commands', 'redo_commands') for command in state[key])
            or not all(isinstance(snapshot, dict) for key in STACKS for snapshot in state[key])):
        raise ValueError('Invalid undo state.')
    return state
