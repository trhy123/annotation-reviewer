"""Source-pixel shape properties for the shared calibration ROI."""
import copy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDoubleSpinBox, QFormLayout, QHBoxLayout, QSpinBox
from app.i18n import tr
from core.inference_roi import outline
from ui.widgets import QCheckBox, QDialog, QLabel, QLineEdit, QPlainTextEdit, QPushButton


def shape_summary(shape):
    if 'points' in shape:
        return tr('{n} vertices · original pixels', n=len(shape['points']))
    x, y = shape['center']
    xy = f'X {x:g}   Y {y:g}   '
    if 'radius' in shape:
        return xy + f"R {shape['radius']:g}" + (f" / {shape['inner_radius']:g}" if 'inner_radius' in shape else '') + ' px'
    a, b = shape.get('size', shape.get('radii'))
    return xy + f"{a:g} × {b:g} px   {shape.get('angle', 0):g}°"


class ShapeDialog(QDialog):
    def __init__(self, panel, shape):
        super().__init__(panel)
        self.panel, self.original, self.key = panel, shape, panel.key
        self.setWindowTitle(tr('Shape properties'))
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(390, 240)
        form = QFormLayout(self)
        self.name = QLineEdit(str(shape.get('name', shape.get('id', ''))))
        self.enabled = QCheckBox(tr('Enabled'))
        self.enabled.setChecked(shape.get('enabled', True))
        self.exclude = QCheckBox(tr('Exclude'))
        self.exclude.setChecked(shape['op'] == 'exclude')
        self.locked = QCheckBox(tr('Locked'))
        self.locked.setChecked(shape.get('locked', False))
        form.addRow(tr('Name'), self.name)
        options = QHBoxLayout()
        for check in (self.enabled, self.exclude, self.locked):
            options.addWidget(check)
        form.addRow(options)
        self.fields = {}
        if 'points' in shape:
            self.vertices = QPlainTextEdit()
            self.vertices.setPlainText('\n'.join(f'{x}, {y}' for x, y in shape['points']))
            form.addRow(tr('Vertices (x, y)'), self.vertices)
        else:
            groups = [('center', ('Center X', 'Center Y'))]
            if 'radius' in shape:
                groups.append(('radius', ('Radius',)))
                if 'inner_radius' in shape:
                    groups.append(('inner_radius', ('Inner radius',)))
            elif 'size' in shape:
                groups.append(('size', ('Width', 'Height')))
            else:
                groups.append(('radii', ('Radius X', 'Radius Y')))
            if shape['type'] in ('ellipse', 'rotated_rectangle'):
                groups.append(('angle', ('Rotation',)))
            for key, titles in groups:
                values = shape.get(key, 0)
                for i, title in enumerate(titles):
                    spin = QDoubleSpinBox()
                    spin.setDecimals(3)
                    spin.setRange(-1e6 if key in ('angle', 'center') else .001, 1e6)
                    spin.setValue(values[i] if len(titles) > 1 else values)
                    spin.setSuffix('°' if key == 'angle' else ' px')
                    form.addRow(tr(title), spin)
                    self.fields[key + str(i)] = spin
        self.opacity = QSpinBox()
        self.opacity.setRange(0, 100)
        self.opacity.setSuffix('%')
        self.opacity.setValue(panel.opacity)
        form.addRow(tr('Mask opacity'), self.opacity)
        self.error = QLabel()
        self.error.setWordWrap(True)
        form.addRow(self.error)
        actions = QHBoxLayout()
        self.cancel = QPushButton(tr('Cancel'))
        self.save = QPushButton(tr('Apply'))
        self.cancel.clicked.connect(self.reject)
        self.save.clicked.connect(self.apply)
        actions.addWidget(self.cancel)
        actions.addWidget(self.save)
        form.addRow(actions)
        self.locked.toggled.connect(self.sync_lock)
        self.sync_lock()

    def sync_lock(self):
        for field in [self.name, self.enabled, self.exclude, *self.fields.values()]:
            field.setEnabled(not self.locked.isChecked())
        if hasattr(self, 'vertices'):
            self.vertices.setReadOnly(self.locked.isChecked())

    def apply(self):
        panel = self.panel
        panel.refresh()
        if self.key != panel.key:
            self.error.setText(tr('The active video or ROI changed. Reopen the shape.'))
            return
        item = copy.deepcopy(self.original)
        try:
            item.update(name=self.name.text().strip(), enabled=self.enabled.isChecked(),
                        op='exclude' if self.exclude.isChecked() else 'include', locked=self.locked.isChecked())
            if hasattr(self, 'vertices') and self.vertices.document().isModified():
                item['points'] = [[float(v) for v in line.split(',')]
                                  for line in self.vertices.toPlainText().splitlines() if line.strip()]
            for field, spin in self.fields.items():
                key, index = field[:-1], int(field[-1])
                if isinstance(item.get(key), list):
                    if round(item[key][index], 3) != spin.value():
                        item[key][index] = spin.value()
                elif round(item.get(key, 0), 3) != spin.value():
                    item[key] = spin.value()
            outline(item)
            if item != self.original:
                panel.modify('apply', item, unlock=not item['locked'])
                if panel.key == self.key:
                    self.error.setText(panel.hint.text())
                    return
        except (ValueError, TypeError, IndexError) as exc:
            self.error.setText(tr(str(exc)))
            return
        panel.opacity = self.opacity.value()
        panel.w.settings.setValue('roi/opacity', panel.opacity)
        panel.w.canvas.update()
        self.accept()
