"""Bout-list field preferences, shown between Playback and Others."""
from ui.help_text import help_message, set_help
from PySide6.QtWidgets import QGroupBox, QGridLayout, QLabel, QSizePolicy
from core.boutlist_fields import BOUTLIST_FIELDS, DEFAULT_MAPPING, validate_mapping
from core.reviewer_core import read_boutlist
from ui.widgets import QLineEdit


class BoutlistFieldsMixin:
    def _build_boutlist_fields_group(self):
        group = QGroupBox('Boutlist fields')
        layout = QGridLayout(group)
        layout.addWidget(QLabel('Boutlist:'), 0, 0)
        layout.addWidget(self.default_boutlist_edit, 0, 1, 1, 2)
        layout.addWidget(self.default_boutlist_browse_btn, 0, 3)
        layout.addWidget(self.auto_open_video_check, 1, 1, 1, 3)
        self.boutlist_field_edits = {}
        self.boutlist_field_labels = {}
        values = {key: self.settings.value('boutlist_fields/'+key, DEFAULT_MAPPING[key]) for key in BOUTLIST_FIELDS}
        self._boutlist_field_mapping = validate_mapping(values)
        for index, key in enumerate(BOUTLIST_FIELDS):
            label = QLabel(('camera motion enable' if key == 'camera_motion' else key.replace('_', ' ')) + ':')
            label.setWordWrap(True)
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            edit = QLineEdit(self._boutlist_field_mapping[key])
            edit.setMinimumWidth(0)
            edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            set_help(edit, help_message('data.boutlist_fields.edit', v0=key))
            set_help(label, str(edit.property('helpText') or ''))
            label.setEnabled(bool(edit.text().strip()))
            edit.textChanged.connect(lambda text, label=label: label.setEnabled(bool(text.strip())))
            self.boutlist_field_labels[key] = label
            row, col = divmod(index, 2)
            row += 2
            layout.addWidget(label, row, col*2)
            layout.addWidget(edit, row, col*2+1)
            self.boutlist_field_edits[key] = edit
        for column in range(4):
            layout.setColumnStretch(column, 1)
        return group

    def read_mapped_boutlist(self, path):
        return read_boutlist(path, field_mapping=self._boutlist_field_mapping)
