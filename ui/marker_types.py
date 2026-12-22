
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QDoubleValidator
from PySide6.QtWidgets import QColorDialog, QFormLayout, QHBoxLayout, QLineEdit, QVBoxLayout

from app.i18n import tr
from core.boutlist_fields import verification_field_names
from core.markers import (
    analysis_boundary, analysis_boundary_key, clean_marker_style, marker_coordinate,
    marker_value, reference_key, validate_marker_reference,
)
from core.type_catalog import catalog_settings, validate_catalog
from ui.type_settings import TypeSettingsTable, table_buttons
from ui.widgets import QComboBox, QDialog, QDialogButtonBox, QMessageBox, QPushButton


class MarkerStyleDialog(QDialog):
    def __init__(self, kind, style, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.style_values = clean_marker_style(kind, style)
        self.setWindowTitle(tr('Style'))
        form = QFormLayout(self)
        self.fields = {}
        if kind in ('coordinate', 'direction'):
            if kind == 'coordinate':
                self.add_text(form, 'symbol', 'Symbol:')
            else:
                for key, label in [('start', 'Start style:'), ('end', 'End style:')]:
                    box = self.fields[key] = QComboBox()
                    for value, title in [('none', 'None'), ('arrow', 'Arrow'), ('circle', 'Circle'), ('square', 'Square')]:
                        box.add_translated_item(tr(title), value)
                    box.setCurrentIndex(box.findData(self.style_values[key]))
                    form.addRow(tr(label), box)
            self.add_text(form, 'size', 'Arrow size:' if kind == 'direction' else 'Size:', minimum=1)
            self.add_text(form, 'outline', 'Outline:', minimum=0)
            self.add_color(form, 'fill', 'Fill color:')
            self.add_color(form, 'border', 'Outline color:')
            fill = self.fields['fill']

            def preview_symbol(text):
                color = QColor(text)
                background = self.fields['symbol'].palette().color(self.fields['symbol'].backgroundRole())
                contrast = 'white' if color.lightness() < 128 else 'black'
                needs_background = abs(color.lightness() - background.lightness()) < 80
                css = f'color: {color.name()};' + (f' background-color: {contrast};' if needs_background else '')
                self.fields['symbol'].setStyleSheet(css if color.isValid() else '')

            if kind == 'coordinate':
                fill.textChanged.connect(preview_symbol)
                preview_symbol(fill.text())
        else:
            self.add_color(form, 'color', 'Outline color:')
            self.add_text(form, 'width', 'Box line:', minimum=0)
            for edit in self.fields.values():
                edit.setPlaceholderText(tr('Inherit'))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.setProperty("reviewerChoices", True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def add_text(self, form, key, label, *, minimum=None):
        edit = self.fields[key] = QLineEdit(str(self.style_values.get(key, '')))
        if minimum is not None:
            edit.setValidator(QDoubleValidator(minimum, 256.0, 3, edit))
        form.addRow(tr(label), edit)

    def add_color(self, form, key, label):
        edit = self.fields[key] = QLineEdit(str(self.style_values.get(key, '')))
        button = QPushButton(tr('Choose color'))

        def preview(text):
            color = QColor(text)
            contrast = 'white' if color.lightness() < 128 else 'black'
            edit.setStyleSheet(f'background-color: {color.name()}; color: {contrast};' if color.isValid() else '')

        edit.textChanged.connect(preview)
        preview(edit.text())

        def choose():
            color = QColorDialog.getColor(QColor(edit.text()), self, tr(label))
            if color.isValid():
                edit.setText(color.name())

        button.clicked.connect(choose)
        layout = QHBoxLayout()
        layout.addWidget(edit)
        layout.addWidget(button)
        form.addRow(tr(label), layout)

    def accept(self):
        try:
            self.style_values = clean_marker_style(
                self.kind, {key: edit.currentData() if isinstance(edit, QComboBox) else edit.text().strip()
                            for key, edit in self.fields.items()})
        except ValueError as exc:
            QMessageBox.warning(self, tr('Invalid style'), tr(str(exc)))
            return
        super().accept()


class MarkerTypesDialog(QDialog):
    def __init__(self, window):
        super().__init__(window, Qt.WindowType.Window)
        self.main = window
        self.setWindowTitle(tr('Marker types'))
        layout = QVBoxLayout(self)
        self.table = TypeSettingsTable(window.marker_definitions(), 'marker_types', self)
        layout.addWidget(self.table)
        actions = table_buttons(self.table, window, move=self.table.move_selected, track_dirty=False)
        self.style_btn = QPushButton(tr('Style'))
        self.style_btn.clicked.connect(self.edit_style)
        self.table.itemSelectionChanged.connect(self.update_style_button)
        self.table.currentCellChanged.connect(self.update_style_button)
        self.table.itemChanged.connect(self.update_style_button)
        self.update_style_button()
        actions.insertWidget(4, self.style_btn)
        ranges = QPushButton(tr('Add range'))
        ranges.clicked.connect(self.add_analysis_range)
        actions.insertWidget(1, ranges)
        save = QPushButton(tr('Save settings'))
        save.clicked.connect(self.accept)
        actions.addWidget(save)
        layout.addLayout(actions)
        self.resize(800, 350)
        self.document = self.document_key()

    def document_key(self):
        session = self.main.session
        return session, getattr(session, '_document_generation', 0)

    def reload(self):
        self.document = self.document_key()
        self.table.reset_definitions(self.main.marker_definitions())
        self.update_style_button()

    def add_analysis_range(self):
        keys = [row['key'] for row in self.table.definitions()]
        keys.extend(self.main.session.working_info_points.get('markers', {}))
        number = max((boundary[1] for key in keys if (boundary := analysis_boundary(key))), default=1) + 1
        for side in ('start', 'end'):
            self.table.add_definition(dict(key=analysis_boundary_key(side, number),
                                          kind='frame', name='', tip='', enabled=True, style={}))

    def update_style_button(self):
        item = self.table.currentItem()
        self.style_btn.setEnabled(bool(item and item.isSelected() and self.table.marker_style_kind(item.row())))

    def edit_style(self):
        row = self.table.currentRow()
        if row >= 0:
            self.table.choose_marker_style(row, self.table.fields.index('style'))

    def accept(self):
        window = self.main
        if self.document != self.document_key():
            self.reload()
            QMessageBox.information(self, tr('Marker types'), tr('The annotation changed. The table now shows its marker types.'))
            return
        self.setFocus()
        pending = {}
        try:
            rows = validate_catalog(self.table.definitions(), 'marker_types')
            reserved = verification_field_names(window.verification_types)
            if reserved & {row['key'] for row in rows}:
                raise ValueError('A marker key cannot be used for a verification field.')
            if window.session.video_path or window.session.annotation_path:
                values = window.marker_graph()
                coordinates = {row['key'] for row in rows if row['kind'] == 'coordinate'}
                for key in coordinates:
                    target = reference_key(values.get(key))
                    if target and target not in coordinates:
                        # Keep a linked coordinate when its source definition is deleted.
                        values[key] = marker_coordinate(window.session, key)
                        pending['markers'] = values
                for row in rows:
                    key, kind = row['key'], row['kind']
                    if kind == 'coordinate':
                        value = marker_value(window.session, key, values, kind=kind)
                        validate_marker_reference(key, reference_key(value), coordinates, values)
        except ValueError as exc:
            QMessageBox.warning(self, tr('Invalid marker types'), tr(str(exc)))
            return
        if (window.session.video_path or window.session.annotation_path) and rows != window.marker_definitions():
            window.clear_marker_draft()
            if not window.commit_info_points({**pending, 'marker_types': rows}, note='Change marker types', sync=False):
                return
        window.settings.remove('marker_types')
        for key, value in catalog_settings(rows, 'marker_types').items():
            window.settings.setValue(key, value)
        window.settings.sync()
        window.marker_types = rows
        window.session.default_marker_types = rows
        window.update_marker_table()
        super().accept()
