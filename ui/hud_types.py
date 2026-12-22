"""Edit the HUD rows offered by Display, independently of their visibility switches."""
import json
import re
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QTableWidgetItem, QVBoxLayout
from app.i18n import join_text, tr
from rendering.hud_renderer import HUD_TEMPLATES, HUD_VARIABLES
from ui.widgets import QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton, QTableWidget


def default_hud_definitions():
    return [dict(key=key, name=key.title(), enabled=True, text=text) for key, text in HUD_TEMPLATES.items()]


def validate_hud(rows):
    if not isinstance(rows, list):
        raise ValueError('Invalid HUD list.')
    keys, names = set(), set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('enabled'), bool):
            raise ValueError('Invalid HUD item.')
        key, name, text = row['key'], row['name'], row['text']
        if (not isinstance(key, str) or not isinstance(name, str) or not isinstance(text, str)
                or key not in HUD_TEMPLATES and not re.fullmatch(r'custom_[0-9a-f]{12}', key)
                or key in keys or name.casefold() in names or not name.strip() or not text.strip()):
            raise ValueError('Use unique names and nonempty HUD text.')
        keys.add(key)
        names.add(name.casefold())
        allowed = HUD_VARIABLES + (('cm', 'cm:g') if key == 'scale' else ())
        remaining = re.sub(r'\{(' + '|'.join(allowed) + r')\}', '', text)
        if '{' in remaining or '}' in remaining:
            raise ValueError('Unknown HUD variable. Use the names shown below the table.')
    return rows


def load_definitions(value):
    try:
        return validate_hud(json.loads(value))
    except (KeyError, TypeError, ValueError):
        return default_hud_definitions()


class HudTypesDialog(QDialog):
    def __init__(self, parent, definitions):
        super().__init__(parent)
        self.setWindowTitle(tr('HUD items'))
        self.resize(680, 390)
        layout = QVBoxLayout(self)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels([tr('Enable'), tr('Name'), tr('Content')])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.setColumnWidth(1, 145)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table)
        for row in definitions:
            self.insert(row)
        hint = QLabel(join_text('\n', [
            tr('Enable lists an item in Display. Use its checkbox there to show it. Variables:'),
            '  '.join('{' + k + '}' for k in HUD_VARIABLES),
            tr('Scale also accepts {cm:g}. Default templates follow the interface language.')]))
        hint.setWordWrap(True)
        hint.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(hint)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        for label, slot in [('Add', self.add_item), ('Delete', self.remove_item), ('Restore defaults', self.restore)]:
            button = QPushButton(tr(label))
            button.clicked.connect(slot)
            actions.addWidget(button)
        actions.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.setProperty("reviewerChoices", True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        actions.addWidget(buttons)

    def insert(self, row):
        table = self.table
        i = table.rowCount()
        table.insertRow(i)
        enabled = QTableWidgetItem()
        enabled.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable)
        enabled.setData(Qt.UserRole, row['key'])
        enabled.setCheckState(Qt.Checked if row['enabled'] else Qt.Unchecked)
        table.setItem(i, 0, enabled)
        table.setItem(i, 1, QTableWidgetItem(row['name']))
        table.setItem(i, 2, QTableWidgetItem(row['text']))

    def add_item(self):
        self.insert(dict(key='custom_'+uuid4().hex[:12], name='HUD '+str(self.table.rowCount()+1),
                         enabled=True, text='{frame}/{total}'))
        self.table.setCurrentCell(self.table.rowCount()-1, 1)

    def remove_item(self):
        if self.table.currentRow() >= 0:
            self.table.removeRow(self.table.currentRow())

    def restore(self):
        self.table.setRowCount(0)
        for row in default_hud_definitions():
            self.insert(row)

    def definitions(self):
        t = self.table
        return validate_hud([dict(key=t.item(i, 0).data(Qt.UserRole), enabled=t.item(i, 0).checkState() == Qt.Checked,
                                  name=t.item(i, 1).text().strip(), text=t.item(i, 2).text().strip())
                             for i in range(t.rowCount())])

    def accept(self):
        try:
            self.definitions()
        except ValueError as exc:
            QMessageBox.warning(self, tr('HUD items'), tr(str(exc)))
            return
        super().accept()
