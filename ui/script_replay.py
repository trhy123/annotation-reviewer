"""Read-only, source-pixel comparison of successive recorded annotation states."""
import json
from pathlib import Path

from PySide6.QtCore import QProcess, QThread, QTimer, Qt, QRectF
from PySide6.QtGui import QImage, QColor, QPainter, QPen
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from app.i18n import tr
from core.script_replay import Replay
from ui.widgets import QCheckBox, QLabel, QLineEdit, QPushButton


def admission_text(report):
    counts = report.get('admission_counts', {})
    text = tr('{valid} of {rows} positions included.', valid=report.get('valid', 0), rows=report.get('rows', 0))
    if counts and report.get('valid') != report.get('rows'):
        text += ' ' + tr('Excluded by flag {flag}, duplicate {dup}, extrapolation {ext}, other {other}.',
                         flag=counts.get('excluded_analysis_keep', 0), dup=counts.get('excluded_duplicate', 0),
                         ext=counts.get('excluded_extrapolated', 0), other=counts.get('excluded', 0))
    return text


class LoadReplay(QThread):
    def __init__(self, parent, folder, baseline):
        super().__init__(parent)
        self.folder = folder
        self.baseline = baseline
        self.cancelled = False
        self.result = None
        self.error = ''

    def check(self):
        if self.isInterruptionRequested():
            raise InterruptedError()

    def run(self):
        try:
            self.result = Replay(self.folder, self.check, baseline=self.baseline)
            self.check()
        except InterruptedError:
            self.cancelled = True
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__


class Comparison(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(480, 190)
        self.data = None

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor('#17212b'))
        if not self.data:
            p.end()
            return
        first, second, size, focus = self.data
        slot = self.width() / 2
        width, height = size
        view = QRectF(0, 0, width, height)
        if focus:
            changed_area = QRectF()
            for key in first.keys() | second.keys():
                if first[key] == second[key]:
                    continue
                x, y, w, h = json.loads(key)[3:7]
                if None not in (x, y, w, h) and w > 0 and h > 0:
                    changed_area = changed_area.united(QRectF(x-w/2, y-h/2, w, h))
            if not changed_area.isEmpty():
                pad = max(12, 1.5 * max(changed_area.width(), changed_area.height()))
                view = changed_area.adjusted(-pad, -pad, pad, pad)
        scale = min((slot-16) / view.width(), (self.height()-38) / view.height())
        dy = (self.height()+20)/2 - view.center().y()*scale
        for col, (label, rows, other, accent) in enumerate([
                (tr('Before step'), first, second, '#ffb665'), (tr('After step'), second, first, '#4ee1ce')]):
            x0 = col * slot
            p.setClipRect(QRectF(x0, 0, slot, self.height()))
            p.setPen(QColor(accent))
            p.drawText(int(x0+8), 17, f'{label} · {sum(rows.values())}')
            dx = x0 + slot/2 - view.center().x()*scale
            p.setClipRect(QRectF(x0+3, 23, slot-6, self.height()-26))
            for key, count in sorted(rows.items(), key=lambda kv: kv[1] != other[kv[0]]):
                _, _, tid, x, y, w, h, keep, *pose = json.loads(key)
                if count <= 0 or None in (x, y, w, h):
                    continue
                changed = count != other[key]
                pen = QPen(QColor(accent if changed else '#9aafc1'), 2 if changed else 1)
                if not keep:
                    pen.setStyle(Qt.DashLine)
                p.setPen(pen)
                box = QRectF(dx+(x-w/2)*scale, dy+(y-h/2)*scale, w*scale, h*scale)
                p.drawRect(box)
                if pose:
                    from core.pose import decode, point
                    skeleton = decode(pose[0])
                    for name in skeleton.get('nodes', {}):
                        xy = point(skeleton, name)
                        if xy:
                            p.drawEllipse(QRectF(dx+xy[0]*scale-2,dy+xy[1]*scale-2,4,4))
                if changed:
                    text = str(tid)
                    fm = p.fontMetrics()
                    tag = QRectF(box.left()-1, box.top()-fm.height()-3,
                                 fm.horizontalAdvance(text)+8, fm.height()+3)
                    if tag.top() < 23:
                        tag.moveTop(box.top())
                    p.fillRect(tag, QColor(accent))
                    p.setPen(QColor('#17212b'))
                    p.drawText(tag, Qt.AlignCenter, text)
                elif len(rows) < 15:
                    p.drawText(box.toRect().bottomLeft(), str(tid))
        p.end()


class ReplayPanel(QWidget):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.model = None
        self.timer = QTimer(self, interval=450)
        self.timer.timeout.connect(self.advance)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.path = QLineEdit()
        self.path.setPlaceholderText(tr('ZIP or folder containing manifest.json'))
        row.addWidget(self.path)
        self.browse = QPushButton(tr('Browse'))
        self.browse.clicked.connect(self.choose)
        self.load = QPushButton(tr('Import'))
        self.load.clicked.connect(self.open_package)
        self.folder_btn = QPushButton(tr('Folder'))
        self.folder_btn.clicked.connect(self.choose_folder)
        self.video = QPushButton(tr('Export comparison'))
        self.video.setEnabled(False)
        self.video.clicked.connect(self.choose_video)
        for btn in (self.browse, self.folder_btn, self.load, self.video):
            row.addWidget(btn)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.baseline = QLineEdit()
        self.baseline.setPlaceholderText(tr('Optional starting SQLite for comparison'))
        self.baseline.setClearButtonEnabled(True)
        row.addWidget(self.baseline)
        self.choose_start = QPushButton(tr('Starting file'))
        self.choose_start.clicked.connect(self.choose_baseline)
        row.addWidget(self.choose_start)
        self.summary = QLabel(tr('Read-only preview. The current project stays open.'))
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.PlainText)
        layout.addWidget(self.summary)
        self.canvas = Comparison()
        layout.addWidget(self.canvas, 1)
        self.buttons = QWidget()
        layout.addWidget(self.buttons)
        row = QHBoxLayout(self.buttons)
        row.setContentsMargins(0, 0, 0, 0)
        self.previous = QPushButton(tr('Previous'))
        self.play = QPushButton(tr('Play'))
        self.next = QPushButton(tr('Next step'))
        self.previous.clicked.connect(lambda: self.advance(-1))
        self.next.clicked.connect(self.advance)
        self.play.clicked.connect(self.toggle)
        self.step = QSpinBox()
        self.step.setPrefix(tr('Step') + ' ')
        self.frame = QSpinBox()
        self.frame.setPrefix(tr('Frame no.') + ' ')
        self.focus_changes = QCheckBox(tr('Focus changes'))
        self.focus_changes.setChecked(True)
        self.focus_changes.toggled.connect(self.render)
        self.step.valueChanged.connect(self.jump)
        self.frame.valueChanged.connect(self.render)
        for obj in (self.previous, self.play, self.next, self.step, self.frame, self.focus_changes):
            row.addWidget(obj)
        self.buttons.setEnabled(False)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.PlainText)
        layout.addWidget(self.info)

    def choose_video(self):
        path, _ = QFileDialog.getSaveFileName(self, tr('Export comparison'), 'comparison.mp4', 'MP4 (*.mp4)')
        if path:
            self.export_comparison(Path(path))

    def export_comparison(self, path):
        from media.decoding import resolve_ffmpeg_executable
        ffmpeg = resolve_ffmpeg_executable(self.dialog.parent().settings.value('export/ffmpeg_path', 'ffmpeg'))
        if not ffmpeg or path.exists():
            self.dialog.status.setText(tr('Choose a new filename.') if path.exists() else tr('FFmpeg not found.'))
            return
        self.stop()
        original = self.step.value(), self.frame.value()
        size = self.canvas.size()
        encoder = self.dialog.worker = QProcess(self)
        self.dialog._busy(True)
        tick = QTimer(encoder, interval=25)
        index = 0

        def send():
            nonlocal index
            if encoder.bytesToWrite() > size.width()*size.height()*4:
                return
            self.step.setValue(index)
            image = self.canvas.grab().toImage().scaled(size).convertToFormat(QImage.Format_RGB32)
            encoder.write(bytes(image.constBits()))
            self.dialog.status.setText(f'{index} / {len(self.model.steps)}')
            index += 1
            if index > len(self.model.steps):
                tick.stop()
                encoder.closeWriteChannel()

        def done(code):
            tick.stop()
            self.dialog.worker = None
            self.dialog._busy(False)
            self.step.setValue(original[0])
            self.frame.setValue(original[1])
            message = bytes(encoder.readAllStandardError()).decode('utf8','replace')
            self.dialog.status.setText((message[-400:] or encoder.errorString()) if code else str(path))
            encoder.deleteLater()

        tick.timeout.connect(send)
        encoder.started.connect(lambda: tick.start())
        encoder.errorOccurred.connect(lambda e: done(1) if e==QProcess.FailedToStart else None)
        encoder.finished.connect(done)
        encoder.start(str(ffmpeg), ['-v','error','-n','-f','rawvideo','-pix_fmt','bgra','-s',
            f'{size.width()}x{size.height()}','-r','1','-i','pipe:0','-vf','pad=ceil(iw/2)*2:ceil(ih/2)*2',
            '-c:v','libx264','-pix_fmt','yuv420p','-r','25',str(path)])

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, tr('Import'), self.path.text(), 'ZIP (*.zip)')
        if path:
            self.path.setText(path)

    def choose_folder(self):
        value = QFileDialog.getExistingDirectory(self, tr('Import'), self.path.text())
        if value:
            self.path.setText(value)

    def choose_baseline(self):
        value, _ = QFileDialog.getOpenFileName(self, tr('Starting file'), self.baseline.text(), 'SQLite (*.sqlite *.db *.sqlite3)')
        if value:
            self.baseline.setText(value)

    def open_package(self, *, step=0, play=False):
        if self.dialog.worker or not self.path.text().strip():
            return
        self.stop()
        self.buttons.setEnabled(False)
        self.model = self.canvas.data = None
        self.canvas.update()
        self.summary.clear()
        self.info.clear()
        base = self.baseline.text().strip()
        job = LoadReplay(self, Path(self.path.text().strip()).expanduser(), Path(base) if base else None)
        job.step, job.play = step, play
        self.dialog.worker = job
        job.finished.connect(self.loaded)
        self.dialog._busy(True)
        self.dialog.status.setText(tr('Checking package files…'))
        from ui.reviewer_workflows import job_start
        job.task = job_start(self.dialog.parent(), 'replay', job.requestInterruption)
        job.start()

    def loaded(self):
        job, self.dialog.worker = self.dialog.worker, None
        self.dialog._busy(False)
        from ui.reviewer_workflows import job_end
        job_end(self.dialog.parent(), job.task, 'cancelled' if job.cancelled
                else 'failed' if job.error else 'completed', job.error)
        job.deleteLater()
        if job.cancelled or job.error or not job.result:
            self.dialog.status.setText(tr(job.error) if job.error else tr('Cancelled'))
            return
        m = self.model = job.result
        self.buttons.setEnabled(True)
        self.video.setEnabled(bool(m.steps))
        self.frame.setRange(min(m.frames), max(m.frames))
        self.step.setRange(0, len(m.steps))
        self.step.setValue(0)
        self.step.setEnabled(bool(m.steps))
        self.focus_changes.setEnabled(bool(m.steps))
        q = m.quality
        quality = (admission_text(q) + ' · ' +
                   (tr('Verified time') if q.get('time_verified') else tr('Time unverified'))) if q else tr('No reference results')
        matched = tr('Matches reviewed boxes') if m.matches else tr('{missing} missing, {extra} extra',
                                                                     missing=m.missing, extra=m.extra)
        coverage = {'unavailable': tr('Snapshot only'), 'partial': tr('Partial history'),
                    'recorded_steps_with_warnings': tr('Save counts differ from journal counts. See replay_report.json.'),
                    'recorded_steps': tr('Recorded steps')}[m.coverage]
        mode = self.dialog.mode
        details = [mode.displayText(mode.itemText(('reviewed', 'history', 'saves').index(m.mode))), quality, coverage]
        if m.steps:
            details.append(matched)
        if m.baseline_verified:
            details.append(tr('Starting boxes verified'))
        self.summary.setText(' · '.join(details))
        self.dialog.status.setText(tr('Checksums matched. Earlier state on the left, later state on the right.')
                                   if m.steps else tr('Checksums matched. Browse the saved frames.'))
        if job.step > len(m.steps):
            self.dialog.status.setText(tr('Replay step out of range.'))
            self.jump(0)
            return
        self.step.setValue(job.step)
        self.jump(job.step)
        if job.play and self.next.isEnabled():
            self.toggle()

    def jump(self, value):
        m = self.model
        if not m:
            return
        m.seek(value)
        changed = m.changes[value-1] if value else []
        if changed:
            self.frame.setValue(changed[0])
        self.render()

    def render(self):
        m = self.model
        if not m:
            return
        frame = self.frame.value()
        left, right = m.view(frame)
        size = (m.video.get('width'), m.video.get('height'))
        if not all(isinstance(v, (int, float)) and v > 0 for v in size):
            coords = [json.loads(k) for k in left.keys() | right.keys()]
            size = tuple(max([1] + [(r[i] or 0)+(r[i+2] or 0)/2 for r in coords]) for i in (3, 4))
        self.canvas.data = left, right, size, self.focus_changes.isChecked()
        self.canvas.update()
        n = m.position
        desc = [f'{n}/{len(m.steps)}', m.steps[n-1]['operation'] if n else tr('Starting state')]
        if n:
            desc.append('#' + str(n+m.prior))
            if n-1 in m.skips:
                desc.append(m.skips[n-1])
            if m.changes[n-1]:
                desc.append(tr('Changed frames') + f' {m.changes[n-1][0]}–{m.changes[n-1][-1]}')
        self.info.setText(' · '.join(desc))
        if n:
            self.info.setToolTip(str(m.steps[n-1].get('interpolation', '')))
        self.previous.setEnabled(n > 0 if m.steps else frame > self.frame.minimum())
        self.next.setEnabled(n < len(m.steps) if m.steps else frame < self.frame.maximum())
        if not self.next.isEnabled():
            self.stop()

    def advance(self, delta=1):
        # clicked(bool) also reaches this slot.
        delta = -1 if delta == -1 else 1
        if self.model.steps:
            self.step.setValue(self.step.value() + delta)
        else:
            import bisect
            frames = self.model.frames
            index = (bisect.bisect_right(frames, self.frame.value()) if delta > 0
                     else bisect.bisect_left(frames, self.frame.value())-1)
            if 0 <= index < len(frames):
                self.frame.setValue(frames[index])

    def toggle(self):
        if self.timer.isActive():
            self.stop()
        else:
            if not self.next.isEnabled():
                self.step.setValue(0)
                self.frame.setValue(self.frame.minimum())
            if self.next.isEnabled():
                self.timer.start()
                self.play.setText(tr('Pause'))

    def stop(self):
        self.timer.stop()
        self.play.setText(tr('Play'))
