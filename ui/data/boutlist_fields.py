"""Bout-list field preferences, shown between Playback and Others."""
from ui.help_text import help_message, set_help
from PySide6.QtWidgets import QGroupBox, QGridLayout, QLabel, QPushButton, QMessageBox, QSizePolicy
from core.boutlist_fields import BOUTLIST_FIELDS, validate_mapping
from core.reviewer_core import read_boutlist
from ui.widgets import QLineEdit


class BoutlistFieldsMixin:
    def _build_boutlist_fields_group(self):
        group = QGroupBox('Boutlist fields')
        layout = QGridLayout(group)
        self.boutlist_field_edits = {}
        values = {key: self.settings.value('boutlist_fields/'+key, key) for key in BOUTLIST_FIELDS}
        self._boutlist_field_mapping = validate_mapping(values)
        for index, key in enumerate(BOUTLIST_FIELDS):
            label = QLabel(key.replace('_', ' ') + ':')
            label.setWordWrap(True)
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            edit = QLineEdit(self._boutlist_field_mapping[key])
            edit.setMinimumWidth(0)
            edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            set_help(edit, help_message('data.boutlist_fields.edit', v0=key))
            set_help(label, str(edit.property('helpText') or ''))
            row, col = divmod(index, 2)
            layout.addWidget(label, row, col*2)
            layout.addWidget(edit, row, col*2+1)
            self.boutlist_field_edits[key] = edit
        button = QPushButton('Apply fields')
        set_help(button, help_message('data.boutlist_fields.button'))
        button.clicked.connect(self.apply_boutlist_fields)
        row = (len(BOUTLIST_FIELDS)+1)//2
        note = QLabel('Blank disables an item. Full scale JSON is saved only in result CSV.')
        note.setWordWrap(True)
        layout.addWidget(note,row,0,1,3)
        layout.addWidget(button,row,3)
        for column in range(4):
            layout.setColumnStretch(column, 1)
        return group

    def apply_boutlist_fields(self):
        try:
            mapping = validate_mapping({key:edit.text() for key,edit in self.boutlist_field_edits.items()})
        except ValueError as exc:
            QMessageBox.warning(self,'Invalid boutlist fields',str(exc))
            return False
        changed = mapping != self._boutlist_field_mapping
        self._boutlist_field_mapping = mapping
        for key, value in mapping.items():self.settings.setValue('boutlist_fields/'+key,value)
        self.settings.sync()
        if changed and self.selected_boutlist_row_index is not None:
            self.selected_boutlist_row_snapshot = None
        self.statusBar().showMessage('Boutlist fields saved. Reopen a selected bout list after changing its mapping.',7000)
        return True

    def read_mapped_boutlist(self, path):
        return read_boutlist(path, field_mapping=self._boutlist_field_mapping)
