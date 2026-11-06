"""Compact, non-activating telemetry window."""
from app.i18n import tr
from PySide6.QtCore import Qt, QThread, Signal, Slot
from PySide6.QtWidgets import QWidget, QGridLayout, QHBoxLayout, QFrame
from ui.widgets import QLabel
from html import escape
from ui.widgets import QComboBox
from ui.help_text import help_message, set_help
from workers.performance_monitor import PerformanceMonitorWorker


def memory_text(values):
    if values is None:
        return 'Unavailable'
    used, total = values
    if used is None or not total:
        return 'Unavailable'
    return f'{used/1024**3:.1f} / {total/1024**3:.1f} GiB ({used/total*100:.1f}%)'


def size_text(value):
    return 'Unavailable' if value is None else f'{value/1024**3:.2f} GiB'


def usage_color(percent):
    value = max(0, min(100, percent))/50
    colors = ((0, 150, 50), (180, 130, 0), (210, 35, 35))
    index = min(1, int(value))
    fraction = value-index
    channels = [round(a+(b-a)*fraction) for a,b in zip(colors[index], colors[index+1])]
    return '#'+''.join(f'{channel:02x}' for channel in channels)


def usage_lines(label, lines):
    text = []
    for prefix, value, percent in lines:
        value = escape(value)
        if percent is not None:
            value = f'<span style="color:{usage_color(percent)}">{value}</span>'
        text.append(escape(prefix)+value)
    label.setText(tr('<br>'.join(text) or 'Unavailable'))


class PerformanceMonitor(QWidget):
    activity = Signal(bool)
    stopping = Signal()
    closed = Signal()

    def __init__(self, parent=None, device_provider=None):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.WindowDoesNotAcceptFocus |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowCloseButtonHint)
        self.setWindowTitle(tr('Performance monitor'))
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        font = self.font()
        font.setPointSizeF(9)
        self.setFont(font)
        self.resize(380, 180)
        self.device_provider = device_provider or (lambda: '')
        self.last_sample = None
        self.last_shape = None
        grid = QGridLayout(self)
        grid.setContentsMargins(5, 4, 5, 4)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(1)
        self.cpu_choice, self.gpu_choice = QComboBox(), QComboBox()
        self.cpu_choice.addItem('Total', 'total')
        self.cpu_choice.addItem('All CPUs', 'all')
        self.cpu_choice.addItem('In use', 'used')
        self.gpu_choice.addItem('All GPUs', 'all')
        self.gpu_choice.addItem('In use', 'used')
        self.cpu_choice.setCurrentIndex(self.cpu_choice.findData('total'))
        self.gpu_choice.setCurrentIndex(self.gpu_choice.findData('used'))
        selectors = QHBoxLayout()
        for title, choice, key in (('CPU:', self.cpu_choice, 'cpu_devices'), ('GPU:', self.gpu_choice, 'gpu_devices')):
            label = QLabel(tr(title))
            set_help(label, help_message('monitor.'+key))
            choice.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            choice.setMinimumContentsLength(6)
            choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            choice.currentIndexChanged.connect(self.refresh_values)
            selectors.addWidget(label)
            selectors.addWidget(choice, 1)
        grid.addLayout(selectors, 0, 0, 1, 3)
        grid.addWidget(QLabel(tr('System')), 1, 1)
        own_header = QLabel(tr('Reviewer'))
        set_help(own_header, help_message('monitor.reviewer'))
        grid.addWidget(own_header, 1, 2)
        self.values, self.own_values, self.titles = {}, {}, {}
        for index, (key, title) in enumerate((('cpu','CPU:'), ('gpu','GPU:'), ('vram','VRAM:'),
                 ('gpu_commit','GPU commit:'), ('memory','RAM:'), ('commit','Committed:'))):
            row = 2+index*2
            label = QLabel(tr(title))
            value = QLabel(tr('Waiting...'))
            self.titles[key] = label
            set_help(label, help_message('monitor.'+key))
            grid.addWidget(label, row, 0)
            grid.addWidget(value, row, 1)
            self.values[key] = value
            own_value = QLabel(tr('Waiting...'))
            grid.addWidget(own_value, row, 2)
            self.own_values[key] = own_value
            for widget in (label, value, own_value):
                widget.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            if index < 5:
                separator = QFrame()
                separator.setFixedHeight(1)
                separator.setStyleSheet('background: palette(mid); border: none;')
                grid.addWidget(separator, row+1, 0, 1, 3)
        grid.setColumnStretch(1, 2)
        grid.setColumnStretch(2, 1)
        self.thread = QThread(self)
        self.worker = PerformanceMonitorWorker()
        self.worker.moveToThread(self.thread)
        self.activity.connect(self.worker.set_active)
        self.stopping.connect(self.worker.stop)
        self.worker.sampled.connect(self.show_sample)
        self.worker.finished.connect(self.thread.quit, Qt.ConnectionType.DirectConnection)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.start()

    @Slot(object)
    def show_sample(self, sample):
        if not self.isVisible():
            return
        self.last_sample = sample
        for choice, items in ((self.cpu_choice, [(f'CPU {i}', i) for i, group in enumerate(sample['cpu_packages'])]),
                              (self.gpu_choice, [(f"{g['index']} · {g['name']}", g['key']) for g in sample['gpus']])):
            start = 3 if choice is self.cpu_choice else 2
            if [choice.itemData(i) for i in range(start, choice.count())] != [value for _, value in items]:
                selected = choice.currentData()
                choice.blockSignals(True)
                while choice.count() > start:
                    choice.removeItem(start)
                for text, value in items:
                    choice.addItem(text, value)
                choice.setCurrentIndex(max(0, choice.findData(selected)))
                choice.blockSignals(False)
        self.refresh_values()

    def selected_gpus(self, sample):
        selected = self.gpu_choice.currentData()
        gpus = sample['gpus']
        if selected == 'all':
            return gpus
        if selected != 'used':
            return [gpu for gpu in gpus if gpu['key'] == selected]
        used = [gpu for gpu in gpus if any((gpu['own'].get(key) or 0) > 0
                 for key in ('utilization', 'dedicated', 'shared', 'process_committed'))]
        if used:
            return used
        device = str(self.device_provider()).lower()
        if device in ('cuda', 'auto', ''):
            return [gpu for gpu in gpus if gpu.get('nvidia_index') == '0'] or gpus[:1]
        indexes = device.removeprefix('cuda:').split(',')
        selected = [gpu for gpu in gpus if gpu.get('nvidia_index') in indexes]
        if not selected and (device.startswith('cuda') or all(index.strip().isdigit() for index in indexes)):
            # Identical adapters cannot be mapped to CUDA ordinals by name.
            return [gpu for gpu in gpus if gpu.get('vendor') == 0x10de]
        return selected

    def refresh_values(self, *_):
        sample = self.last_sample
        if sample is None:
            return
        own = sample['own']
        selected = self.cpu_choice.currentData()
        cpu_lines = []
        for index, group in enumerate(sample['cpu_packages']):
            if selected == 'used':
                group = sorted(set(group) & set(own['affinity']))
            if group and (selected in ('all', 'used') or selected == index):
                values = [sample['cpu_values'][i] for i in group if i < len(sample['cpu_values'])]
                if values:
                    percent = sum(values)/len(values)
                    cpu_lines.append((f'CPU {index}: ', f'{percent:.1f}%', percent))
        self.titles['cpu'].setText(tr('\n'.join(prefix.strip() for prefix, _, _ in cpu_lines) if selected != 'total' and cpu_lines else 'CPU:'))
        usage_lines(self.values['cpu'], [('', value, percent) for _, value, percent in cpu_lines]
                    if selected != 'total' else [('', f"{sample['cpu']:.1f}%", sample['cpu'])])
        usage_lines(self.own_values['cpu'], [('', f"{own['cpu']:.1f}%" + (' (total)' if selected != 'total' else ''), own['cpu'])])
        for key in ('memory', 'commit'):
            system = sample[key]
            total = system[1] if system else None
            percent = system[0]/total*100 if total else None
            own_percent = own[key]/total*100 if total and own[key] is not None else None
            usage_lines(self.values[key], [('', memory_text(system), percent)])
            usage_lines(self.own_values[key], [('', size_text(own[key]), own_percent)])
        lines = {key: [] for key in ('gpu', 'vram', 'gpu_commit')}
        own_lines = {key: [] for key in lines}
        selected_gpus = self.selected_gpus(sample)
        for gpu in selected_gpus:
            utilization = 'N/A' if gpu['utilization'] is None else f"{gpu['utilization']:.0f}%"
            own_gpu = gpu['own']
            own_utilization = own_gpu.get('utilization')
            def ratio(value):
                return value/gpu['total']*100 if value is not None and gpu['total'] else None
            lines['gpu'].append(('', utilization, gpu['utilization']))
            lines['vram'].append(('', memory_text((gpu['used'], gpu['total'])), ratio(gpu['used'])))
            lines['gpu_commit'].append(('', size_text(gpu['committed']), None))
            own_lines['gpu'].append(('', 'N/A' if own_utilization is None else f'{own_utilization:.0f}%', own_utilization))
            own_lines['vram'].append(('', size_text(own_gpu.get('dedicated')), ratio(own_gpu.get('dedicated'))))
            own_lines['gpu_commit'].append(('', size_text(own_gpu.get('process_committed')), None))
        for key in lines:
            title = {'gpu': 'GPU', 'vram': 'VRAM', 'gpu_commit': 'GPU commit'}[key]
            self.titles[key].setText(tr('\n'.join(f"{title} {gpu['index']}:" for gpu in selected_gpus) or title+':'))
            usage_lines(self.values[key], lines[key])
            usage_lines(self.own_values[key], own_lines[key])
        set_help(self.values['gpu'], sample['gpu_error'] or help_message('monitor.gpu'))
        set_help(self.own_values['gpu_commit'], help_message('monitor.gpu_commit'))
        shape = (len(cpu_lines), len(selected_gpus))
        if self.last_shape != shape:
            self.last_shape = shape
            self.adjustSize()

    def showEvent(self, event):
        self.activity.emit(True)
        super().showEvent(event)

    def closeEvent(self, event):
        self.activity.emit(False)
        self.closed.emit()
        super().closeEvent(event)

    def shutdown(self):
        self.close()
        if self.thread.isRunning():
            self.stopping.emit()
            self.thread.wait(2500)
