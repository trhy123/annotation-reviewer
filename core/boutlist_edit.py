"""Text-preserving Boutlist cell transactions, independent of annotation History."""
from dataclasses import dataclass
import csv
import hashlib
import io
import os
from pathlib import Path
import tempfile


class BoutlistConflict(ValueError):
    pass


@dataclass(frozen=True)
class CellEdit:
    row: int
    column: str
    before: str
    after: str


class BoutlistEditor:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.undo_stack = []
        self.redo_stack = []
        self.baseline = {}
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
            self.baseline.clear()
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
        expected, value = (edit.after, edit.before) if undo else (edit.before, edit.after)
        self.check_version()
        if self.value(edit.row, edit.column) != expected:
            raise BoutlistConflict('This cell no longer has the expected value. The change was not applied.')
        output = io.StringIO(newline='')
        writer = csv.writer(output, lineterminator=self.newline)
        writer.writerow(self.columns)
        column_index = self.columns.index(edit.column)
        for row_index, row in enumerate(self.rows):
            if row_index == edit.row:
                row = list(row)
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
        self.rows[edit.row][column_index] = value
        self.digest = hashlib.sha256(payload).digest()

    def commit(self, row, column, value):
        before = self.value(row, column)
        if before == value:
            return None
        edit = CellEdit(int(row), str(column), before, str(value))
        self._write(edit)
        self.baseline.setdefault((edit.row, edit.column), edit.before)
        self.undo_stack.append(edit)
        self.redo_stack.clear()
        return edit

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
