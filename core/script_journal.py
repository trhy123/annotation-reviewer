"""Build portable box changes from the SQLite save ledger in one read transaction."""
from collections import Counter
import json

from core.annotation_store import reader
from examples.analysis_example.reproduce import AUDIT_FIELDS, annotation_key, state_digest


def _project(row, config):
    if row is None or not any(a <= row[0] <= b for a, b in config['ranges']):
        return None
    if config['classes'] and row[1] not in config['classes']:
        return None
    if config['track_ids'] and str(row[2]).removesuffix('.0') not in config['track_ids']:
        return None
    return annotation_key(row)


def _counts(rows, config):
    return Counter(k for row in rows.values() if (k := _project(row, config)) is not None)


def _merge(row, change):
    if row is None and not all(k in change for k in AUDIT_FIELDS[:-1]):
        raise ValueError('incomplete_row')
    return tuple(change.get(k, row[i] if row else None) for i, k in enumerate(AUDIT_FIELDS))


def _reverse(rows, uid, operation, before, after):
    current = rows.get(uid)
    if operation not in ('insert', 'delete', 'update') or (current is None) != (operation == 'delete'):
        raise ValueError('missing_row_or_conflicting_operation')
    if after is not None:
        expected = _merge(current, json.loads(after))
        if expected != current and annotation_key(expected) != annotation_key(current):
            raise ValueError('inconsistent_after_image')
    if (before is None) != (operation == 'insert') or (after is None) != (operation == 'delete'):
        raise ValueError('missing_change_record')
    return _merge(current, json.loads(before)) if before is not None else None


def compile_saves(source, config, check):
    """Reverse to the earliest consistent boundary, then emit forward deltas."""
    if not source or not source[0]:
        return dict(start={}, steps=[], unavailable='no_saved_project')
    path, revision = source
    with reader(path) as db:
        saved = db.execute("SELECT value FROM metadata WHERE key='save_revision'").fetchone()
        if revision != (int(json.loads(saved[0])) if saved else 0):
            return dict(start={}, steps=[], unavailable='saved_revision_changed')
        saves = db.execute('SELECT transaction_id, added, modified, deleted FROM save_transactions ORDER BY rowid').fetchall()
        if len(saves) < 2:
            return dict(start={}, steps=[], unavailable='no_save_transitions')
        cols = {r[1] for r in db.execute('PRAGMA table_info(reviewed_detections)')}
        fields = ','.join('"' + k + '"' if k in cols else 'NULL' for k in AUDIT_FIELDS)
        rows = {}
        for i, (uid, *row) in enumerate(db.execute('SELECT _review_uid,' + fields + ' FROM reviewed_detections')):
            if i % 4096 == 0:
                check()
            rows[uid] = tuple(row)
        audit = dict(steps=[], saved_digest=state_digest(_counts(rows, config)),
                     start_basis='reversed_save_journal', transactions=len(saves), journal_rows=0)
        edits = iter(db.execute('SELECT transaction_id,row_uid,operation,before_json,after_json '
                                'FROM manual_edits ORDER BY edit_id DESC'))
        item = next(edits, None)
        for index in range(len(saves)-1, 0, -1):
            check()
            transaction, added, modified, deleted = saves[index]
            remove, add, counts = Counter(), Counter(), Counter()
            rollback = {}
            try:
                while item and item[0] == transaction:
                    _, uid, operation, before, after = item
                    if audit['journal_rows'] % 2048 == 0:
                        check()
                    current = rows.get(uid)
                    old = _reverse(rows, uid, operation, before, after)
                    if old != current:
                        rollback.setdefault(uid, current)
                        if old is None:
                            del rows[uid]
                        else:
                            rows[uid] = old
                        if (key := _project(old, config)) is not None:
                            remove[key] += 1
                        if (key := _project(current, config)) is not None:
                            add[key] += 1
                    counts[operation] += 1
                    audit['journal_rows'] += 1
                    item = next(edits, None)
                # Row hashes can change without any stored value changing.
                if counts['insert'] != added or counts['delete'] != deleted or (modified and not counts['update']):
                    raise ValueError('incomplete_transaction')
            except (TypeError, ValueError, KeyError, AttributeError, OverflowError) as exc:
                for uid, row in rollback.items():
                    if row is None:
                        rows.pop(uid, None)
                    else:
                        rows[uid] = row
                audit['journal_gap'] = dict(save=index+1, reason=exc.args[0] if exc.args and exc.args[0] in (
                    'incomplete_row', 'missing_row_or_conflicting_operation', 'inconsistent_after_image',
                    'missing_change_record', 'incomplete_transaction') else type(exc).__name__)
                break
            if counts['update'] != modified:
                audit.setdefault('update_count_differences', []).append(dict(
                    save=index+1, changed_hashes=modified, logged_updates=counts['update']))
            audit['steps'].append(dict(operation='save', remove=remove-add, add=add-remove,
                                       journal_rows=sum(counts.values())))
        if item and 'journal_gap' not in audit:
            audit['journal_gap'] = dict(save=1, reason='unlinked_changes')
        audit['prior_history'] = len(saves)-len(audit['steps'])-1
        if not audit['steps']:
            return dict(audit, start={}, unavailable='no_consistent_save_transitions')
        audit['steps'].append(dict(operation='baseline'))
        audit['steps'].reverse()
        audit['start'] = _counts(rows, config)
        return audit
