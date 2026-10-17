"""Bout-list field preferences, shown between Playback and Others."""
from ui.help_text import help_message, set_help, VERIFICATION_HELP, REVIEW_VERIFICATION_ITEMS
from PySide6.QtWidgets import QGroupBox, QGridLayout, QLabel, QSizePolicy, QCheckBox, QWidget, QHBoxLayout
from core.boutlist_fields import BOUTLIST_FIELDS, DEFAULT_MAPPING, validate_mapping
from core.reviewer_core import read_boutlist
from ui.widgets import QLineEdit
from PySide6.QtCore import Qt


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
        verification = dict(REVIEW_VERIFICATION_ITEMS)
        ordinary = [key for key in BOUTLIST_FIELDS if key not in verification]
        for index, key in enumerate((*ordinary,*verification)):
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
            if key in verification:
                row = 3+(len(ordinary)+1)//2+list(verification).index(key)
                col = 1
            else:
                row, col = divmod(index, 2)
                row += 2
            layout.addWidget(label, row, col*2)
            layout.addWidget(edit, row, col*2+1)
            self.boutlist_field_edits[key] = edit
        row = 2+(len(ordinary)+1)//2
        self.verify_before_save_check = QCheckBox('Verify review status before saving')
        self.verify_before_save_check.setChecked(str(self.settings.value('review/verify_before_save','1')).lower() in ('1','true'))
        set_help(self.verify_before_save_check, help_message('review.before_save'))
        layout.addWidget(self.verify_before_save_check,row,0,1,4)
        self.review_prompt_checks = {}
        for index,(key,text) in enumerate(REVIEW_VERIFICATION_ITEMS, row+1):
            box = QWidget()
            box_layout = QHBoxLayout(box)
            box_layout.setContentsMargins(0,0,0,0)
            check = QCheckBox()
            check.setAccessibleName(text)
            check.setChecked(str(self.settings.value('review/ask_'+key,'1')).lower() in ('1','true'))
            label = QLabel(text)
            label.setWordWrap(True)
            label.mousePressEvent = lambda event,check=check: check.click() if event.button() == Qt.MouseButton.LeftButton else None
            label.setMinimumWidth(0)
            label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            tip = help_message('review.ask_item')+'\n'+VERIFICATION_HELP[key]
            set_help(check,tip)
            set_help(label,tip)
            box_layout.addWidget(check)
            box_layout.addWidget(label,1)
            self.review_prompt_checks[key] = check
            layout.addWidget(box,index,0,1,2)
        for column in range(4):
            layout.setColumnStretch(column, 1)
        return group

    def read_mapped_boutlist(self, path):
        return read_boutlist(path, field_mapping=self._boutlist_field_mapping)
