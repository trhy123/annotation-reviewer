"""Text-preserving Boutlist cell transactions, independent of annotation History."""
from dataclasses import dataclass
from collections import Counter
from decimal import Decimal, localcontext
from difflib import SequenceMatcher
import csv
import hashlib
import io
import os
from pathlib import Path
import re
import tempfile


class BoutlistConflict(ValueError):
    pass


@dataclass(frozen=True)
class CellEdit:
    row: int
    column: str
    before: str
    after: str


@dataclass(frozen=True)
class CellBatch:
    edits: tuple[CellEdit, ...]


def fill_values(seeds, count, *, series=False, direction=1):
    """Return subsequent fill values; seed order follows the drag direction."""
    seeds = [str(value) for value in seeds]
    count = int(count)
    if count < 0 or not seeds:
        raise ValueError('Fill requires at least one source cell and a non-negative count.')
    copy_values = [seeds[i % len(seeds)] for i in range(count)]
    numbers = [value.strip() for value in seeds]
    if not series or len(numbers) > 2 or not all(
            re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)', value) for value in numbers):
        return copy_values
    places = max(len(value.partition('.')[2]) for value in numbers)
    integers = [value.lstrip('+-').partition('.')[0] for value in numbers]
    width = max(map(len, integers)) if any(value.startswith('0') and len(value) > 1 for value in integers) else 0
    plus = all(value.startswith('+') for value in numbers)
    result = []
    with localcontext() as context:
        context.prec = max(28, max(map(len, numbers)) + len(str(count)) + 4)
        values = [Decimal(value) for value in numbers]
        step = values[1] - values[0] if len(values) == 2 else Decimal(-1 if direction < 0 else 1)
        for i in range(1, count + 1):
            text = format(values[-1] + step*i, f'.{places}f')
            sign = '-' if text.startswith('-') else '+' if plus else ''
            integer, dot, fraction = text.lstrip('-').partition('.')
            result.append(sign + integer.zfill(width) + dot + fraction)
    return result


class BoutlistEditor:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.undo_stack = []
        self.redo_stack = []
        self.baseline = {}
        self.origins = {}
        self.reload()

    def reload(self, *, trusted=False):
        content = self.path.read_bytes()
        digest = hashlib.sha256(content).digest()
        if hasattr(self, 'digest') and digest == self.digest:
            return
        rows = list(csv.reader(io.StringIO(content.decode('utf-8-sig'), newline='')))
        if not rows or not rows[0] or len(set(rows[0])) != len(rows[0]):
            raise ValueError('Boutlist must have a header with unique column names.')
        columns, data = rows[0], rows[1:]
        if any(len(row) != len(columns) for row in data):
            raise ValueError('Boutlist rows must have the same number of cells as the header.')
        if hasattr(self, 'digest') and not trusted:
            self.undo_stack.clear()
            self.redo_stack.clear()
        if hasattr(self, 'digest'):
            common = [column for column in columns if column in self.columns]
            old_columns = [self.columns.index(column) for column in common]
            new_columns = [columns.index(column) for column in common]
            old = [tuple(row[c] for c in old_columns) for row in self.rows]
            new = [tuple(row[c] for c in new_columns) for row in data]
            previous = {}
            if common:
                old_counts,new_counts = Counter(row[0] for row in old),Counter(row[0] for row in new)
                identities = {row[0]:i for i,row in enumerate(old) if row[0] and old_counts[row[0]] == 1}
                previous = {i:identities[row[0]] for i,row in enumerate(new)
                            if row[0] in identities and new_counts[row[0]] == 1}
            used = set(previous.values())
            for tag, a, b, c, d in SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
                if tag == 'equal' or tag == 'replace' and b-a == d-c:
                    for row,old_row in zip(range(c,d),range(a,b)):
                        if row not in previous and old_row not in used:
                            previous[row] = old_row
                            used.add(old_row)
            baseline, origins = {}, {}
            for row, values in enumerate(data):
                old_row = previous.get(row)
                for index, column in enumerate(columns):
                    key = (row,column)
                    old_key = (old_row,column)
                    before = self.value(old_row,column) if old_row is not None and column in self.columns else None
                    if old_key in self.baseline:
                        baseline[key] = self.baseline[old_key]
                        origins[key] = self.origins.get(old_key, 'internal')
                    if before != values[index]:
                        baseline.setdefault(key,before)
                        origins[key] = 'internal' if trusted else 'external'
            self.baseline, self.origins = baseline, origins
        self.columns, self.rows, self.digest = columns, data, digest
        self.bom = content.startswith(b'\xef\xbb\xbf')
        self.newline = '\r\n' if b'\r\n' in content else '\n'

    def value(self, row, column):
        return self.rows[row][self.columns.index(column)]

    def changed(self, row, column):
        key = (row, column)
        return key in self.baseline and self.value(row, column) != self.baseline[key]

    def check_version(self):
        if hashlib.sha256(self.path.read_bytes()).digest() != self.digest:
            raise BoutlistConflict('The Boutlist changed outside this editor. Reopen Select bout to refresh before editing.')

    def _write(self, edit, *, undo=False):
        edits = edit.edits if isinstance(edit, CellBatch) else (edit,)
        self.check_version()
        changes = {}
        for cell in edits:
            expected, value = (cell.after, cell.before) if undo else (cell.before, cell.after)
            if self.value(cell.row, cell.column) != expected:
                raise BoutlistConflict('This cell no longer has the expected value. The change was not applied.')
            changes.setdefault(cell.row, {})[self.columns.index(cell.column)] = value
        output = io.StringIO(newline='')
        writer = csv.writer(output, lineterminator=self.newline)
        writer.writerow(self.columns)
        for row_index, row in enumerate(self.rows):
            if row_index in changes:
                row = list(row)
                for column_index, value in changes[row_index].items():
                    row[column_index] = value
            writer.writerow(row)
        payload = output.getvalue().encode('utf-8-sig' if self.bom else 'utf-8')
        fd, name = tempfile.mkstemp(prefix='.' + self.path.name + '.', suffix='.tmp', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if hashlib.sha256(self.path.read_bytes()).digest() != self.digest:
                raise BoutlistConflict('The Boutlist changed during saving. The change was not applied.')
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
        for row_index, cells in changes.items():
            for column_index, value in cells.items():
                self.rows[row_index][column_index] = value
                self.origins[(row_index,self.columns[column_index])] = 'internal'
        self.digest = hashlib.sha256(payload).digest()

    def commit(self, row, column, value):
        batch = self.commit_cells([(row, column, value)])
        return batch.edits[0] if batch is not None else None

    def commit_cells(self, changes):
        edits, seen = [], set()
        for row, column, value in changes:
            row, column, value = int(row), str(column), str(value)
            if row < 0 or row >= len(self.rows):
                raise ValueError('The source Boutlist row is outside the loaded table.')
            if (row, column) in seen:
                raise ValueError('A batch cannot change the same Boutlist cell more than once.')
            seen.add((row, column))
            before = self.value(row, column)
            if before != value:
                edits.append(CellEdit(row, column, before, value))
        if not edits:
            return None
        batch = CellBatch(tuple(edits))
        self._write(batch)
        for cell in edits:
            self.baseline.setdefault((cell.row, cell.column), cell.before)
        self.undo_stack.append(batch if len(edits) > 1 else edits[0])
        self.redo_stack.clear()
        return batch

    def undo(self):
        if not self.undo_stack:
            return None
        edit = self.undo_stack[-1]
        self._write(edit, undo=True)
        self.undo_stack.pop()
        self.redo_stack.append(edit)
        return edit

    def redo(self):
        if not self.redo_stack:
            return None
        edit = self.redo_stack[-1]
        self._write(edit)
        self.redo_stack.pop()
        self.undo_stack.append(edit)
        return edit
