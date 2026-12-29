"""Read-only, source-pixel comparison of successive recorded annotation states."""
import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QEvent, Signal, QPointF, QProcess, QThread, QTimer, Qt, QRectF
from PySide6.QtGui import QKeySequence, QImage, QColor, QPainter, QPen
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from app.i18n import tr
from core.script_replay import Replay
from ui.path_links import FilePath
from ui.widgets import QCheckBox, QComboBox, QLabel, QLineEdit, QPushButton, PlaybackButton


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


class ReplaySource:
    """Separate reader so a replay seek never moves the editor's video."""
    def __init__(self, path):
        self.path = path
        self.capture = None

    def read(self, frame):
        import cv2
        from media.decoding import open_video_capture
        if self.capture is None:
            self.capture = open_video_capture(self.path, preview=False)
        cap = self.capture
        if hasattr(cap, 'read_frame'):
            image = cap.read_frame(frame)
        else:
            if cap.get(cv2.CAP_PROP_POS_FRAMES)!=frame-1:
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame-1)
            image = cap.read()[1]
        if image is None:
            raise ValueError('Source frame unavailable.')
        h,w = image.shape[:2]
        return QImage(image.data,w,h,image.strides[0],QImage.Format_BGR888).copy()

    def close(self):
        if self.capture is not None:
            self.capture.release()
            self.capture = None


class ReplayTimeline(QWidget):
    seek = Signal(int)
    select = Signal(int)

    def __init__(self):
        super().__init__()
        self.setFixedHeight(41)
        self._layout_key = None
        self.start = self.end = self.frame = 1
        self.marks = []
        self.step = 0
        self.setEnabled(False)

    def x_at(self,f):
        return 8+(self.width()-16)*(f-self.start)/max(1,self.end-self.start)

    def clusters(self):
        key = (id(self.marks),self.start,self.end,self.width(),self.font().key())
        if self._layout_key == key:
            return self._groups
        fm = self.fontMetrics()
        groups = []
        for i,f in sorted(enumerate(self.marks,1),key=lambda v:v[1]):
            x = self.x_at(f)
            if groups and x <= groups[-1][0].right()+14:
                old,ids,_,start,lo,hi = groups.pop()
                ids.append(i)
                lo,hi = min(lo,i),max(hi,i)
            else:
                ids,start,lo,hi = [i],x,i,i
            label = str(lo) if lo==hi else f'{lo}–{hi}'
            w = max(20,fm.horizontalAdvance(label)+9,x-start+16)
            left = max(0,min(self.width()-w,(start+x-w)/2))
            groups.append((QRectF(left,1,w,21),ids,label,start,lo,hi))
        self._layout_key,self._groups = key,groups
        return groups

    def paintEvent(self,event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(self.palette().mid().color(),4))
        p.drawLine(8,32,self.width()-8,32)
        p.setPen(QPen(QColor('#389add'),4))
        p.drawLine(8,32,round(self.x_at(self.frame)),32)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor('#389add'))
        p.drawEllipse(QPointF(self.x_at(self.frame),32),6,6)
        for rect,ids,label,*_ in self.clusters():
            p.setBrush(QColor('#ad152b' if self.step in ids else '#da3340'))
            p.setPen(Qt.NoPen)
            p.drawRoundedRect(rect,10,10)
            p.setPen(Qt.white)
            p.drawText(rect,Qt.AlignCenter,label)
        p.end()

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            for rect,ids,*_ in self.clusters():
                if rect.contains(event.position()):
                    self.select.emit(ids[(ids.index(self.step)+1)%len(ids)] if self.step in ids else ids[0])
                    return
        self.mouseMoveEvent(event)

    def mouseMoveEvent(self,event):
        if event.buttons() & Qt.LeftButton:
            frac = (event.position().x()-8)/max(1,self.width()-16)
            self.seek.emit(round(self.start+(self.end-self.start)*frac))


class Comparison(QWidget):
    wheelFrame = Signal(int)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(480, 190)
        self.data = None
        self.image = None
        self.pictures = None
        self.captions = None
        self.single = False
        self.image_rects = [QRectF(),QRectF()]
        self.wipe = False
        self.linked = True
        self.drag = None
        self.setMouseTracking(True)
        self.reset_alignment()

    def reset_alignment(self):
        self.ratio = .5
        self.zoom = [1.,1.]
        self.pan = [QPointF(),QPointF()]
        self.update()

    def viewport(self, side):
        split = self.width() if self.single else self.width()*self.ratio
        return QRectF(split if side else 0, 23, self.width()-split if side else split, self.height()-26)

    def center(self, side):
        rect = self.viewport(side)
        return QPointF(self.width()/2 if self.wipe else rect.center().x(), rect.center().y())

    def targets(self, side):
        return (0,1) if self.linked else (side,)

    def mousePressEvent(self, event):
        pos = event.position()
        if not self.single and event.button()==Qt.LeftButton and abs(pos.x()-self.width()*self.ratio)<=8:
            self.drag = 'split'
        elif event.button()==Qt.MiddleButton:
            self.drag = int(not self.single and pos.x()>=self.width()*self.ratio)
            self.setCursor(Qt.ClosedHandCursor)
        else:
            return super().mousePressEvent(event)
        self.last = pos

    def mouseMoveEvent(self, event):
        pos = event.position()
        if self.drag == 'split':
            self.ratio = max(.05,min(.95,pos.x()/self.width()))
        elif self.drag is not None:
            for i in self.targets(self.drag):
                self.pan[i] += pos-self.last
        else:
            self.setCursor(Qt.SplitHCursor if not self.single and abs(pos.x()-self.width()*self.ratio)<=8 else Qt.ArrowCursor)
            return
        self.last = pos
        self.update()

    def mouseReleaseEvent(self, event):
        self.drag = None
        self.unsetCursor()

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.angleDelta().x() or event.pixelDelta().y() or event.pixelDelta().x()
        if not delta or event.buttons() & Qt.MiddleButton:
            return
        if not event.modifiers() & Qt.ControlModifier:
            self.wheelFrame.emit((-1 if delta>0 else 1)*(10 if event.modifiers() & Qt.ShiftModifier else 1))
            event.accept()
            return
        pos = event.position()
        side = int(not self.single and pos.x()>=self.width()*self.ratio)
        anchor = pos-self.center(side)
        for i in self.targets(side):
            z = max(.1, min(50., self.zoom[i]*(1.18 if delta>0 else 1/1.18)))
            self.pan[i] = anchor+(self.pan[i]-anchor)*(z/self.zoom[i])
            self.zoom[i] = z
        event.accept()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor('#17212b'))
        if not self.data:
            p.end()
            return
        first, second, size, focus = self.data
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
        for col, (label, rows, other, accent) in enumerate([
                (tr('Before step'), first, second, '#ffb665'), (tr('After step'), second, first, '#4ee1ce')]):
            if self.single and col:
                p.end()
                return
            picture = self.pictures[col] if self.pictures is not None else self.image
            if self.pictures is not None and picture is not None:
                width,height = picture.width(),picture.height()
                view = QRectF(0,0,width,height)
            rect = self.viewport(col)
            center = self.center(col)+self.pan[col]
            slot = self.width() if self.wipe else rect.width()
            scale = min((slot-16)/view.width(), (self.height()-38)/view.height()) * self.zoom[col]
            dx = center.x()-view.center().x()*scale
            dy = center.y()-view.center().y()*scale
            p.setClipRect(QRectF(rect.x(), 0, rect.width(), self.height()))
            p.setPen(QColor(accent))
            p.drawText(int(rect.x()+8), 17, self.captions[col] if self.captions else f'{label} · {sum(rows.values())}')
            p.setClipRect(rect)
            bounds = QRectF(dx,dy,width*scale,height*scale)
            self.image_rects[col] = bounds
            p.fillRect(bounds,Qt.black)
            if picture is not None:
                p.drawImage(bounds,picture)
            p.setPen(QPen(QColor('#abb4bd'),1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(bounds)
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
        p.setClipping(False)
        p.setPen(QPen(QColor('#f2f6fa'),2))
        x = round(self.width()*self.ratio)
        p.drawLine(x,0,x,self.height())
        p.drawRoundedRect(QRectF(x-3,self.height()/2-12,6,24),3,3)
        p.end()


def centered_controls(layout, left, middle, right):
    """Keep the central control on the window axis regardless of label widths."""
    grid = QGridLayout()
    for column,widgets in enumerate((left,middle,right)):
        line = QHBoxLayout()
        for widget in widgets:
            line.addWidget(widget)
        grid.addLayout(line,0,column, (Qt.AlignLeft,Qt.AlignCenter,Qt.AlignRight)[column])
        grid.setColumnStretch(column,int(column!=1))
    layout.addLayout(grid)


class ReplayPanel(QWidget):
    def __init__(self, dialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.model = None
        self.timer = QTimer(self, interval=450)
        self.timer.timeout.connect(self.tick)
        self.play_frames = False
        layout = QVBoxLayout(self)
        layout.setSpacing(4)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.path = FilePath()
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
        self.baseline = FilePath()
        self.baseline.setPlaceholderText(tr('Optional starting SQLite for comparison'))
        self.baseline.setClearButtonEnabled(True)
        row.addWidget(self.baseline,1)
        self.choose_start = QPushButton(tr('Starting file'))
        self.choose_start.clicked.connect(self.choose_baseline)
        row.addWidget(self.choose_start)
        self.summary = QLabel(tr('Read-only preview. The current project stays open.'))
        self.summary.setWordWrap(True)
        self.summary.setTextFormat(Qt.PlainText)
        self.source_path = FilePath()
        self.source_path.setPlaceholderText(tr('Optional source video'))
        self.source_path.setClearButtonEnabled(True)
        self.source_path.setEnabled(False)
        self.source_path.editingFinished.connect(self.apply_source_path)
        row.addWidget(self.source_path,1)
        self.source_btn = QPushButton(tr('Source video'))
        self.source_btn.clicked.connect(self.pick_source)
        self.source_btn.setEnabled(False)
        self.show_source = QCheckBox(tr('Video'))
        self.show_source.setEnabled(False)
        self.show_source.toggled.connect(self.render)
        self.layout_mode = QComboBox()
        self.layout_mode.add_translated_item(tr('Side by side'),'side')
        self.layout_mode.add_translated_item(tr('Split overlay'),'wipe')
        self.link = QCheckBox(tr('Link'))
        self.link.setChecked(True)
        self.reset_btn = QPushButton(tr('Reset alignment'))
        row.addWidget(self.source_btn)
        row.addWidget(self.show_source)
        self.focus_changes = QCheckBox(tr('Focus changes'))
        self.focus_changes.setChecked(True)
        centered_controls(layout,(self.focus_changes,),(self.layout_mode,),(self.link,self.reset_btn))
        self.picture_status = QLabel()
        self.picture_status.setWordWrap(True)
        self.picture_status.hide()
        self.reader = None
        self.pending = None
        self.picture_key = None
        self.decoder = ThreadPoolExecutor(max_workers=1, thread_name_prefix='replay-video')
        self.poll = QTimer(self,interval=20)
        self.poll.timeout.connect(self.finish_picture)
        dialog.finished.connect(self.close_source)
        self.canvas = Comparison()
        self.canvas.setToolTip(tr('Drag the divider. Middle-drag to pan. Wheel: frames. Ctrl+wheel: zoom.'))
        self.layout_mode.currentIndexChanged.connect(self.update_view)
        self.link.toggled.connect(self.update_view)
        self.reset_btn.clicked.connect(self.canvas.reset_alignment)
        layout.addWidget(self.canvas, 1)
        self.timeline = ReplayTimeline()
        layout.addWidget(self.timeline)
        self.buttons = QWidget()
        layout.addWidget(self.buttons)
        row = QVBoxLayout(self.buttons)
        row.setContentsMargins(0, 0, 0, 0)
        self.previous = QPushButton(tr('Previous'))
        self.play = PlaybackButton(tr('▷'))
        self.play.setToolTip(tr('Play steps. Space plays video frames.'))
        self.next = QPushButton(tr('Next step'))
        self.previous.clicked.connect(lambda: self.advance(-1))
        self.next.clicked.connect(self.advance)
        self.play.clicked.connect(self.toggle)
        self.step = QSpinBox()
        self.step.setPrefix(tr('Step') + ' ')
        self.frame = QSpinBox()
        self.frame.setMinimum(1)
        self.frame.setPrefix(tr('Frame no.') + ' ')
        self.focus_changes.toggled.connect(self.render)
        self.step.valueChanged.connect(self.jump)
        self.frame.valueChanged.connect(self.render)
        self.reverse = QCheckBox(tr('Reverse'))
        self.speed = QComboBox()
        self.speed.addItems(['0.1','0.25','0.5','0.75','1','2','3','4'])
        self.speed.setCurrentText('1')
        self.speed.currentIndexChanged.connect(self.set_interval)
        self.last_speed = 4
        self.timeline.select.connect(self.step.setValue)
        self.timeline.seek.connect(self.frame.setValue)
        self.canvas.wheelFrame.connect(self.move_frame)
        self.shortcuts = {}
        for seq,handler in [('Space',lambda:self.toggle(frames=True)),('R',self.reverse.toggle),
                            ('X',lambda:self.speed.setCurrentIndex(max(0,self.speed.currentIndex()-1))),
                            ('C',lambda:self.speed.setCurrentIndex(min(self.speed.count()-1,self.speed.currentIndex()+1))),
                            ('Z',self.toggle_speed)]:
            self.shortcut(seq,handler,seq in ('X','C'))
        for key,step in [('Left',-1),('D',-1),('Right',1),('F',1)]:
            self.shortcut(key,lambda d=step:self.move_frame(d))
            self.shortcut('Shift+'+key,lambda d=step:self.move_frame(d*round(5*self.fps())))
        centered_controls(row,(self.frame,self.step),(self.previous,self.play,self.next),
                          (self.reverse,QLabel(tr('Speed:')),self.speed))
        layout.addWidget(self.summary)
        layout.addWidget(self.picture_status)
        self.buttons.setEnabled(False)
        self.focus_changes.setEnabled(False)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.PlainText)
        layout.addWidget(self.info)
        self.canvas.setFocusPolicy(Qt.StrongFocus)
        for widget in self.findChildren(QWidget):
            if not isinstance(widget,QLineEdit):
                widget.installEventFilter(self)

    def shortcut(self,key,handler,repeat=True):
        self.shortcuts[QKeySequence(key)[0].toCombined()] = handler,repeat

    def eventFilter(self,obj,event):
        if event.type()==QEvent.KeyPress and self.model:
            item = self.shortcuts.get(event.keyCombination().toCombined())
            if item:
                handler,repeat = item
                if repeat or not event.isAutoRepeat():
                    handler()
                return True
        return super().eventFilter(obj,event)

    def fps(self):
        return float(self.model.video.get('fps') or 25) if self.model else 25.

    def move_frame(self,delta):
        self.stop()
        self.frame.setValue(self.frame.value()+delta)

    def set_interval(self):
        self.timer.setInterval(max(1,round((1000/self.fps() if self.play_frames else 450)/float(self.speed.currentText()))))

    def toggle_speed(self):
        if self.speed.currentIndex()==4:
            self.speed.setCurrentIndex(self.last_speed)
        else:
            self.last_speed = self.speed.currentIndex()
            self.speed.setCurrentIndex(4)

    def tick(self):
        if self.pending is not None:
            return
        delta = -1 if self.reverse.isChecked() else 1
        if self.play_frames:
            self.frame.setValue(self.frame.value()+delta)
        else:
            self.advance(delta)
        if self.at_end():
            self.stop()

    def at_end(self):
        field = self.frame if self.play_frames or not self.model.steps else self.step
        return field.value()==(field.minimum() if self.reverse.isChecked() else field.maximum())

    def update_view(self):
        self.canvas.linked = self.link.isChecked()
        self.canvas.wipe = self.layout_mode.currentData() == 'wipe'
        self.canvas.update()

    def close_source(self):
        self.stop()
        self.poll.stop()
        if self.reader:
            self.decoder.submit(self.reader.close)
            self.reader = None
        self.decoder.shutdown(wait=False)

    def apply_source_path(self):
        path = self.source_path.text().strip()
        if self.model and path!=str(self.reader.path if self.reader else ''):
            self.set_source(Path(path) if path else None)

    def pick_source(self):
        from app.config import video_file_filter
        path,_ = QFileDialog.getOpenFileName(self,tr('Source video'),'',video_file_filter(images=True))
        if path:
            self.set_source(Path(path))

    def set_source(self, path=None, automatic=False):
        from media.analysis_clock import source_video_fingerprint
        if self.reader:
            self.decoder.submit(self.reader.close)
            self.reader = None
        self.source_path.clear()
        self.show_source.setChecked(False)
        self.show_source.setEnabled(False)
        self.show_source.setToolTip('')
        self.picture_status.clear()
        self.picture_status.hide()
        self.refresh_picture()
        if not path or (automatic and not self.model.fingerprint):
            return
        if not automatic:
            self.source_path.setText(str(path))
        if not Path(path).is_file():
            self.picture_status.setText(tr('Source video unavailable.'))
            self.picture_status.show()
            return
        if self.model.fingerprint:
            try:
                matches = source_video_fingerprint(path) == self.model.fingerprint
            except OSError:
                matches = False
            if not matches:
                self.picture_status.setText(tr('Source video mismatch. Showing overlays only.'))
                self.picture_status.show()
                return
        self.source_path.setText(str(path))
        self.reader = ReplaySource(path)
        self.show_source.setToolTip(str(path))
        self.show_source.setEnabled(True)
        self.focus_changes.setChecked(False)
        self.show_source.setChecked(True)

    def refresh_picture(self):
        key = (self.reader,self.frame.value()) if self.show_source.isChecked() and self.reader else None
        if key != self.picture_key:
            if not key or not self.picture_key or self.picture_key[0]!=key[0]:
                self.canvas.image = None
                self.canvas.update()
            self.picture_key = key
            self.picture_status.hide()
        if key and self.pending is None and getattr(self,'displayed_key',None)!=key:
            self.pending = (key,self.decoder.submit(key[0].read,key[1]))
            self.poll.start()
        if not key:
            self.displayed_key = None

    def finish_picture(self):
        key, future = self.pending
        if not future.done():
            return
        self.pending = None
        self.poll.stop()
        if key != self.picture_key:
            self.refresh_picture()
            return
        try:
            image = future.result()
            size = self.model.video
            if ((size.get('width') and size['width'] != image.width()) or
                    (size.get('height') and size['height'] != image.height())):
                raise ValueError('Video dimensions do not match this replay.')
        except Exception as exc:
            self.stop()
            self.show_source.setChecked(False)
            self.picture_status.setText(tr(str(exc)))
            self.picture_status.show()
            return
        self.displayed_key = key
        self.canvas.image = image
        if not self.model.fingerprint:
            self.picture_status.setText(tr('No video fingerprint in this package. Verify the selected source.'))
            self.picture_status.show()
        self.render()

    def choose_video(self):
        path, _ = QFileDialog.getSaveFileName(self, tr('Export comparison'), 'comparison.mp4', 'MP4 (*.mp4)')
        if path:
            self.export_comparison(Path(path))

    def export_comparison(self, path):
        from media.decoding import resolve_ffmpeg_executable
        ffmpeg = resolve_ffmpeg_executable(self.dialog.main.settings.value('export/ffmpeg_path', 'ffmpeg'))
        if not ffmpeg or path.exists():
            self.dialog.status.setText(tr('Choose a new filename.') if path.exists() else tr('FFmpeg not found.'))
            return
        self.stop()
        original = self.step.value(), self.frame.value()
        size = self.canvas.size()
        from ui.reviewer_workflows import job_start, job_end
        try:
            staging = tempfile.TemporaryDirectory(dir=path.parent)
        except OSError as exc:
            self.dialog.status.setText(str(exc))
            return
        movie = Path(staging.name)/path.name
        encoder = self.dialog.worker = QProcess(self)
        task = job_start(self.dialog.main,'comparison',encoder.kill,path)
        self.dialog._busy(True)
        tick = QTimer(encoder, interval=25)
        index = 0

        def send():
            nonlocal index
            if encoder.bytesToWrite() > size.width()*size.height()*4:
                return
            self.step.setValue(index)
            if self.show_source.isChecked() and self.pending is not None:
                return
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
            cancelled = task.get('status')=='cancel_requested' or encoder.exitStatus()==QProcess.CrashExit
            if not code and not cancelled:
                try:
                    if os.name=='nt':
                        movie.rename(path)
                    else:
                        os.link(movie,path)
                except OSError as exc:
                    code,message = 1,str(exc)
            staging.cleanup()
            if code or cancelled:
                self.dialog.status.setText(tr('Cancelled') if cancelled else (message[-400:] or encoder.errorString()))
            else:
                self.dialog.status.show_paths(str(path),path)
            job_end(self.dialog.main,task,'cancelled' if cancelled else 'failed' if code else 'completed')
            encoder.deleteLater()

        tick.timeout.connect(send)
        encoder.started.connect(lambda: tick.start())
        encoder.errorOccurred.connect(lambda e: done(1) if e==QProcess.FailedToStart else None)
        encoder.finished.connect(done)
        encoder.start(str(ffmpeg), ['-v','error','-n','-f','rawvideo','-pix_fmt','bgra','-s',
            f'{size.width()}x{size.height()}','-r','1','-i','pipe:0','-vf','pad=ceil(iw/2)*2:ceil(ih/2)*2',
            '-c:v','libx264','-pix_fmt','yuv420p','-r','25',str(movie)])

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
        self.focus_changes.setEnabled(False)
        self.set_source()
        self.source_btn.setEnabled(False)
        self.source_path.setEnabled(False)
        self.video.setEnabled(False)
        self.model = self.canvas.data = None
        self.timeline.setEnabled(False)
        self.timeline.marks = []
        self.timeline.update()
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
        job.task = job_start(self.dialog.main, 'replay', job.requestInterruption)
        job.start()

    def loaded(self):
        job, self.dialog.worker = self.dialog.worker, None
        self.dialog._busy(False)
        from ui.reviewer_workflows import job_end
        job_end(self.dialog.main, job.task, 'cancelled' if job.cancelled
                else 'failed' if job.error else 'completed', job.error)
        job.deleteLater()
        if job.cancelled or job.error or not job.result:
            self.dialog.status.setText(tr(job.error) if job.error else tr('Cancelled'))
            return
        m = self.model = job.result
        self.source_btn.setEnabled(True)
        self.source_path.setEnabled(True)
        self.canvas.reset_alignment()
        self.buttons.setEnabled(True)
        self.video.setEnabled(bool(m.steps))
        self.timeline.start,self.timeline.end = min(m.frames),max(m.frames)
        self.timeline.marks = [c[0] if c else min(m.frames) for c in m.changes]
        self.timeline.setEnabled(True)
        self.canvas.setFocus()
        self.frame.setRange(self.timeline.start,self.timeline.end)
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
        self.set_source(self.dialog.main.session.video_path, automatic=True)
        self.render()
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
        self.refresh_picture()
        if self.picture_key and self.picture_key!=getattr(self,'displayed_key',None):
            return
        left, right = m.view(frame)
        size = (m.video.get('width'), m.video.get('height'))
        if not all(size) and self.canvas.image is not None:
            size = self.canvas.image.width(), self.canvas.image.height()
        if not all(isinstance(v, (int, float)) and v > 0 for v in size):
            coords = [json.loads(k) for k in left.keys() | right.keys()]
            size = tuple(max([1] + [(r[i] or 0)+(r[i+2] or 0)/2 for r in coords]) for i in (3, 4))
        self.canvas.data = left, right, size, self.focus_changes.isChecked()
        self.canvas.update()
        n = m.position
        self.timeline.frame,self.timeline.step = frame,n
        self.timeline.update()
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
        if self.timer.isActive() and self.at_end():
            self.stop()

    def advance(self, delta=1):
        if self.timer.isActive() and self.show_source.isChecked() and self.pending is not None:
            return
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

    def toggle(self,checked=False,*,frames=False):
        if self.timer.isActive():
            self.stop()
            return
        self.play_frames = frames
        self.set_interval()
        if self.at_end():
            field = self.frame if frames or not self.model.steps else self.step
            field.setValue(field.maximum() if self.reverse.isChecked() else field.minimum())
        if not self.at_end():
            self.timer.start()
            self.play.setText(tr('||'))

    def stop(self):
        self.timer.stop()
        self.play.setText(tr('▷'))
