"""Search preferences shared by calibration and automatic batch ROI fitting."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDoubleSpinBox, QGridLayout, QHBoxLayout, QSpinBox
from app.i18n import tr
from ui.widgets import QCheckBox, QComboBox, QDialog, QLabel, QPushButton


def search_preferences(settings):
    defaults = dict(unit='percent', minimum=0., maximum=0., min_short=0., max_short=0.,
                    sensitivity=50, priority='fit', samples=5, motion=False, interval=0.)
    return {k:settings.value('roi_search/'+k, v, type=type(v)) for k,v in defaults.items()}


class SearchDialog(QDialog):
    def __init__(self, panel):
        super().__init__(panel)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(tr('ROI search settings'))
        self.settings = panel.w.settings
        values = search_preferences(self.settings)
        layout = QGridLayout(self)
        self.unit = QComboBox()
        self.unit.add_translated_item(tr('% of shorter image side'), 'percent')
        self.unit.add_translated_item(tr('Source pixels'), 'px')
        self.priority = QComboBox()
        for label,key in [('Best fit','fit'),('Largest first','large'),('Smallest first','small'),
                          ('Nearest existing ROI','nearest')]:
            self.priority.add_translated_item(tr(label),key)
        self.priority.setToolTip(tr('Without an existing shape of this type, nearest uses best fit.'))
        for combo,key in [(self.unit,'unit'),(self.priority,'priority')]:
            combo.setCurrentIndex(max(0,combo.findData(values[key])))
        layout.addWidget(QLabel(tr('Size unit:')),0,0)
        layout.addWidget(self.unit,0,1,1,2)
        layout.addWidget(QLabel(tr('Minimum size')),1,1)
        layout.addWidget(QLabel(tr('Maximum size')),1,2)
        round_shape = panel.kind.currentData() in ('circle','ring')
        layout.addWidget(QLabel(tr('Diameter:') if round_shape else tr('Long side:')),2,0)
        self.limits = {}
        for i,key in enumerate(('minimum','maximum','min_short','max_short')):
            spin = QDoubleSpinBox()
            spin.setRange(0,100000)
            spin.setDecimals(2)
            spin.setSpecialValueText(tr('Auto'))
            spin.setValue(values[key])
            self.limits[key] = spin
            layout.addWidget(spin,2+i//2,1+i%2)
            spin.setEnabled(i<2 or not round_shape)
        layout.addWidget(QLabel(tr('Short side:')),3,0)
        self.sensitivity = QSpinBox()
        self.sensitivity.setRange(0,100)
        self.sensitivity.setSuffix('%')
        self.sensitivity.setToolTip(tr('Higher values admit weaker edges and more false positives.'))
        self.samples = QSpinBox()
        self.samples.setRange(1,31)
        self.sensitivity.setValue(values['sensitivity'])
        self.samples.setValue(values['samples'])
        for i,(name,widget) in enumerate([('Sensitivity:',self.sensitivity),('Priority:',self.priority),
                                           ('Background samples:',self.samples)],4):
            layout.addWidget(QLabel(tr(name)),i,0)
            layout.addWidget(widget,i,1,1,2)
        self.motion = QCheckBox(tr('Follow moving shapes'))
        self.motion.setChecked(values['motion'])
        self.motion.setToolTip(tr('Fit frame 1, then follow boundary motion. Requires a visible, textured rim.'))
        self.interval = QDoubleSpinBox()
        self.interval.setRange(0,600)
        self.interval.setDecimals(1)
        self.interval.setSpecialValueText(tr('Auto'))
        self.interval.setSuffix(' s')
        self.interval.setValue(values['interval'])
        self.interval.setEnabled(self.motion.isChecked())
        self.samples.setDisabled(self.motion.isChecked())
        self.motion.toggled.connect(self.interval.setEnabled)
        self.motion.toggled.connect(self.samples.setDisabled)
        layout.addWidget(self.motion,7,0,1,2)
        self.interval.setToolTip(tr('Auto samples five evenly spaced frames and refines only intervals with motion.'))
        layout.addWidget(self.interval,7,2)
        self.message = QLabel(tr('Size limits apply before scaling. Zero means automatic.'))
        layout.addWidget(self.message,8,0,1,3)
        buttons = QHBoxLayout()
        self.ok = QPushButton(tr('OK'))
        self.cancel = QPushButton(tr('Cancel'))
        self.ok.clicked.connect(self.accept)
        self.cancel.clicked.connect(self.reject)
        buttons.addStretch()
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.ok)
        layout.addLayout(buttons,9,0,1,3)

    def accept(self):
        values = {key:spin.value() for key,spin in self.limits.items()}
        for low,high in [('minimum','maximum'),('min_short','max_short')]:
            if values[high] and values[low] > values[high]:
                self.message.setText(tr('Minimum cannot exceed maximum.'))
                return
        values.update(unit=self.unit.currentData(),priority=self.priority.currentData(),
                      sensitivity=self.sensitivity.value(),samples=self.samples.value(),
                      motion=self.motion.isChecked(),interval=self.interval.value())
        for key,value in values.items():
            self.settings.setValue('roi_search/'+key,value)
        self.settings.sync()
        super().accept()


class MaskDialog(QDialog):
    def __init__(self,panel):
        super().__init__(panel)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(tr('Input mask settings'))
        grid = QGridLayout(self)
        self.fill = QComboBox()
        for name,code in [('Black','black'),('Gray (114)','gray'),('Boundary mean','mean')]:
            self.fill.add_translated_item(tr(name),code)
        self.fill.setCurrentIndex(self.fill.findData(panel.mask_options['fill']))
        self.feather = QSpinBox()
        self.feather.setRange(0,256)
        self.feather.setSuffix(' px')
        self.feather.setValue(panel.mask_options['feather'])
        for i,(key,widget) in enumerate([('Fill:',self.fill),('Outer feather:',self.feather)]):
            grid.addWidget(QLabel(tr(key)),i,0)
            grid.addWidget(widget,i,1)
        self.cancel = QPushButton(tr('Cancel'))
        self.ok = QPushButton(tr('OK'))
        self.cancel.clicked.connect(self.reject)
        self.ok.clicked.connect(self.accept)
        grid.addWidget(self.cancel,2,0)
        grid.addWidget(self.ok,2,1)

    def accept(self):
        panel = self.parent()
        panel.mask_options = dict(fill=self.fill.currentData(),feather=self.feather.value())
        for key,value in panel.mask_options.items():
            panel.w.settings.setValue('roi/mask_'+key,value)
        panel.options()
        super().accept()
