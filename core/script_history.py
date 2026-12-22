"""Compile review edits on isolated, complete tracks before selecting the export scope."""
import copy
from datetime import datetime

import numpy as np
import pandas as pd

from core.reviewer_core import AnnotationSession, V5AnnotationSession
from examples.analysis_example.reproduce import AUDIT_FIELDS, annotation_counts


_METADATA = {'set_window', 'set_capture', 'set_hive', 'set_scale', 'set_scale_calibration',
             'set_info_points', 'set_info_events', 'set_track_label'}
# c98c01c changed non-overwriting interpolation into inactive rows. Archive
# timestamps are local and cannot identify a build on the transition date.
_INTERPOLATION_CHANGE = '20261114'


def _scope(op, params):
    """None selects the whole table for global/implicit-ID operations."""
    if op in ('batch_edit', 'change_position'):
        children = params.get('commands') or []
        if not children:
            raise ValueError('Empty batch')
        parts = [_scope(child['op'], child['params']) for child in children]
        return None if None in parts else set().union(*parts)
    if op in ('binding_delta', 'tracking_session', 'swap_rows') or params.get('remove_uids'):
        return None
    if op == 'merge':
        return {int(params['source_id']), int(params['target_id'])}
    if op == 'swap_range':
        return {int(params['id_a']), int(params['id_b'])}
    if op not in {'add', 'update_box', 'interpolate', 'delete', 'split', 'class', 'set_id'}:
        raise NotImplementedError(op)
    if params.get('track_id') is None:
        return None
    ids = {int(params['track_id'])}
    if op == 'split' and params.get('new_id') is None:
        return None
    if op in ('split', 'set_id'):
        ids.add(int(params['new_id']))
    return ids


def _may_create(op, params, ranges):
    """An edit can add boxes in the window even if its track was initially absent."""
    if op in ('batch_edit', 'change_position'):
        return any(_may_create(c['op'], c['params'], ranges) for c in params['commands'])
    if op == 'merge':
        return bool(params.get('interpolate_between') or params.get('interpolate_anchors'))
    if op not in ('add', 'interpolate'):
        return False
    spans = params.get('ranges' if op == 'add' else 'gap_ranges')
    return not spans or any(min(a, b) <= hi and lo <= max(a, b) for a, b in spans for lo, hi in ranges)


def _relevant_commands(rows, commands, config, select):
    """Keep every possible writer and all earlier dependencies on its tracks."""
    visible = set(select(rows, dict(config, classes=[], track_ids=[])).track_id)
    requested = {int(i) for i in config['track_ids'] if i.lstrip('-').isdigit()}
    scopes, relevant = {}, set()
    for i, cmd in enumerate(commands):
        if cmd.op in _METADATA:
            continue
        try:
            ids = _scope(cmd.op, cmd.params)
            if ids is None:
                return None
            scopes[i] = ids
            if not visible.isdisjoint(ids) or _may_create(cmd.op, cmd.params, config['ranges']):
                visible.update(ids)
                if not requested or not requested.isdisjoint(ids):
                    relevant.add(i)
        except (KeyError, TypeError, ValueError, AttributeError, NotImplementedError):
            return None
    needed = set()
    for i in reversed(scopes):
        if i in relevant or not needed.isdisjoint(scopes[i]):
            relevant.add(i)
            needed.update(scopes[i])
    return relevant


def _partition(rows):
    groups = rows.groupby('track_id', sort=False, dropna=False, observed=True)
    return {key: part for key, part in groups}


class _Tracks:
    """Retain global row order, including the editor's first-row template for additions."""

    def __init__(self, rows):
        self.empty = rows.iloc[:0]
        self.parts = _partition(rows.reset_index(drop=True))
        self.next_index = len(rows)
        self.local = (pd.api.types.is_integer_dtype(rows.track_id) and not rows.track_id.isna().any()
                      and rows['_review_uid'].is_unique)

    def subset(self, ids, command):
        if not self.local or ids is None:
            ids = set(self.parts)
        first = None
        if self.parts and command.op in ('add', 'interpolate', 'batch_edit', 'change_position'):
            first = min(self.parts, key=lambda k: self.parts[k].index[0])
            if first in ids and any(child['op'] in ('delete', 'merge', 'batch_edit', 'change_position')
                                    for child in command.params.get('commands', [])):
                # Removing the first row can change the template inside a batch.
                ids = set(self.parts)
        blocks = [self.parts[i] for i in ids if i in self.parts]
        template = first is not None and first not in ids
        if template:
            blocks.append(self.parts[first].iloc[:1])
        if not blocks:
            return ids, self.empty.copy(), False
        local = blocks[0] if len(blocks) == 1 else pd.concat(blocks).sort_index()
        return ids, local, template

    def replace(self, ids, old, new):
        if old['_review_uid'].is_unique and new['_review_uid'].is_unique:
            pos = pd.Index(old['_review_uid']).get_indexer(new['_review_uid'])
            added = pos < 0
            pos[~added] = old.index.to_numpy()[pos[~added]]
            pos[added] = np.arange(self.next_index, self.next_index + added.sum())
            new.index = pos
            self.next_index += int(added.sum())
        elif set(self.parts).issubset(ids):
            new = new.reset_index(drop=True)
            self.local = False
            self.next_index = len(new)
        else:
            raise ValueError('Ambiguous row order')
        parts = _partition(new)
        for i in ids:
            self.parts.pop(i, None)
        self.parts.update(parts)


def _changed(before, after):
    """Compare aligned rows only. Added/deleted boxes retain their multiplicity."""
    if not before['_review_uid'].is_unique or not after['_review_uid'].is_unique:
        return before, after
    first = before.set_index('_review_uid').reindex(columns=AUDIT_FIELDS)
    last = after.set_index('_review_uid').reindex(columns=AUDIT_FIELDS)
    aligned = last.reindex(first.index)
    same = first.eq(aligned).fillna(False) | (first.isna() & aligned.isna())
    unchanged = first.index[same.all(axis=1)]
    return first.loc[~first.index.isin(unchanged)], last.loc[~last.index.isin(unchanged)]


def _policy(command, choice):
    if choice != 'auto':
        return choice, 'explicit'
    if command.interpolation_rule in ('legacy', 'current'):
        return command.interpolation_rule, 'recorded'
    try:
        date = datetime.strptime(command.created_at, '%Y%m%d_%H%M%S').strftime('%Y%m%d')
    except (ValueError, TypeError):
        return 'current', 'unknown_date'
    return ('legacy' if date < _INTERPOLATION_CHANGE else 'current',
            'transition_date' if date == _INTERPOLATION_CHANGE else 'inferred_from_date')


def compile_history(history, config, select, check):
    if not history or not history.get('commands'):
        return dict(start={}, steps=[], unavailable='no_active_annotation_commands',
                    prior_history=int((history or {}).get('prior_count', 0)))
    engine = V5AnnotationSession()
    engine.base_df = history['base_df'].copy()
    for key, value in history['session_fields'].items():
        setattr(engine, key, copy.deepcopy(value))
    engine.total_frames = int(history.get('total_frames') or config['ranges'][-1][1])
    engine._edit_cancel_check = check
    # The compiler owns its track index. Do not build the GUI's navigation caches.
    AnnotationSession.rebuild(engine)
    rows = engine.working_df

    def project(frame):
        return annotation_counts(select(frame, config) if not frame.empty else frame)

    audit = dict(start=project(rows), steps=[], prior_history=int(history.get('prior_count', 0)),
                 manual_snapshots=history.get('manual_snapshots', len(history.get('manual_undo_stack', []))),
                 camera_snapshots=history.get('camera_snapshots', len(history.get('camera_undo_stack', []))))
    tracks = _Tracks(rows)
    active = None
    # For narrow windows it costs less to count the selected rows than to
    # compare the entire track and then filter the difference.
    short_range = sum(b-a+1 for a, b in config['ranges']) <= 100
    if tracks.local and (config['track_ids'] or len(config['ranges']) > 1 or
                         config['ranges'][0][0] > 1 or config['ranges'][0][1] < engine.total_frames):
        active = _relevant_commands(rows, history['commands'], config, select)
    for i, command in enumerate(history['commands']):
        check()
        step = dict(operation=command.op)
        audit['steps'].append(step)
        if command.op in _METADATA:
            step['skip'] = 'final_metadata_used'
            continue
        try:
            if active is not None and i not in active:
                step['skip'] = 'outside_scope'
                continue
            ids = _scope(command.op, command.params)
            policy, basis = _policy(command, config.get('interpolation', 'auto'))
            engine._replay_preserve_inactive = policy == 'legacy'
            if command.op in ('interpolate', 'batch_edit', 'change_position', 'merge'):
                step.update(interpolation=policy, policy_basis=basis)
            ids, rows, template = tracks.subset(ids, command)
            candidate = engine._apply_command(rows.reset_index(drop=True), copy.deepcopy(command))
            if template:
                rows, candidate = rows.iloc[1:], candidate.iloc[1:].copy()
            if active is not None and short_range:
                previous, current = project(rows), project(candidate)
            else:
                old, new = _changed(rows, candidate)
                previous, current = project(old), project(new)
            tracks.replace(ids, rows, candidate)
        except InterruptedError:
            raise
        except Exception as exc:
            step['skip'] = type(exc).__name__
            continue
        if current == previous:
            step['skip'] = 'no_change_in_scope'
        else:
            step.update(remove=previous-current, add=current-previous)
    return audit
