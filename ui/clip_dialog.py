"""File > Clip. Non-destructive source edits with an independent replay canvas."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, CancelledError
from threading import Event
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QRectF, Signal, QSignalBlocker, QPointF
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF, QPainterPath, QShortcut
from PySide6.QtWidgets import QProgressBar, QFileDialog, QHBoxLayout, QVBoxLayout, QGridLayout, QWidget, QSpinBox, QTabWidget

from app.i18n import tr
from media.decoding import resolve_ffmpeg_executable
from media.source_edit import align_annotations, edit_source, match_picture, area_plan, time_plan
from ui.reviewer_workflows import job_start, job_end
from ui.script_replay import Comparison, ReplaySource, centered_controls
from ui.export_crop import begin_crop, drag_crop, crop_handles
from ui.path_links import FilePath, FileReceipt
from ui.widgets import QCheckBox, QComboBox, QDialog, QLabel, QPushButton, PlaybackButton


def show_clip(window):
    dialog = getattr(window,'clip_dialog',None)
    if dialog is None:
        dialog = window.clip_dialog = ClipDialog(window)
        dialog.finished.connect(lambda _: setattr(window,'clip_dialog',None))
    dialog.show()
    dialog.raise_()
    return dialog


class ClipTimeline(QWidget):
    """One frame ruler. A replacement frame r is drawn at source frame r - offset."""
    moved = Signal(int,int,int)

    def __init__(self):
        super().__init__()
        self.tracks = []
        self.intervals = []
        self.drag = None
        self.setMouseTracking(True)

    def set_tracks(self,tracks):
        self.tracks = tracks
        self.first = min(1-offset for _,offset,*_ in tracks)
        last = max(n-offset for n,offset,*_ in tracks)
        self.span = max(1,last-self.first)
        self.setFixedHeight(38)
        self.update()

    def x(self,i,f):
        return 10+(self.width()-20)*(f-self.tracks[i][1]-self.first)/self.span

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            if len(self.tracks)==2:
                # A shared frame axis keeps unequal videos and signed offsets to scale.
                p.setPen(Qt.NoPen)
                p.setBrush(self.palette().mid())
                p.drawRoundedRect(QRectF(10,12,self.width()-20,14),3,3)
                heads = []
                for i,(n,_,frame,*_) in enumerate(self.tracks):
                    y = 12+7*i
                    x0,x1 = self.x(i,1),self.x(i,n)
                    color = QColor('#e9a548' if i==0 else '#32b49b')
                    p.fillRect(QRectF(x0,y,max(1.,x1-x0),7),color)
                    heads.append(self.x(i,frame))
                p.setBrush(QColor('#ed4747'))
                for i,x in enumerate(heads):
                    y,d = (11,-1) if i==0 else (27,1)
                    p.drawPolygon(QPolygonF([QPointF(x-5,y+8*d),QPointF(x+5,y+8*d),QPointF(x,y)]))
                    p.fillRect(QRectF(x-1,11+8*i,2,8),QColor('#ed4747'))
                return
            for i,(n,offset,frame,start,end) in enumerate(self.tracks):
                y = 19
                x0,x1 = self.x(i,1),self.x(i,n)
                p.setPen(QPen(QColor('#778491'),4))
                p.drawLine(QPointF(x0,y),QPointF(x1,y))
                if start is not None:
                    for kind,left,right in sorted(self.intervals,key=lambda item:item[0]=='remove'):
                        shade = QColor('#39ce92' if kind=='keep' else '#fa5d56')
                        p.setPen(QPen(shade,5))
                        p.drawLine(QPointF(self.x(0,left),y),QPointF(self.x(0,right),y))
                    color = QColor('#39ce92' if self.active_kind=='keep' else '#fa5d56')
                    a,b = self.x(i,start),self.x(i,end)
                    p.setPen(QPen(color,2))
                    p.setBrush(color)
                    for x,d in ((a,1),(b,-1)):
                        p.drawLine(QPointF(x,y-4),QPointF(x,y+15))
                        p.drawPolygon(QPolygonF([QPointF(x,y+6),QPointF(x+7*d,y+14),QPointF(x,y+14)]))
                x = self.x(i,frame)
                p.setPen(QPen(QColor('#ed4747'),1.5))
                p.setBrush(QColor('#ed4747'))
                p.drawPolygon(QPolygonF([QPointF(x-4,y-15),QPointF(x+4,y-15),QPointF(x,y-9)]))
                p.drawLine(QPointF(x,y-9),QPointF(x,y+6))

    def mousePressEvent(self,event):
        if event.button()!=Qt.LeftButton or not self.tracks:
            return
        pos = event.position()
        i = int(len(self.tracks)==2 and pos.y()>=19)
        slot = 2
        if self.tracks[i][3] is not None and pos.y()>=19:
            distance,k = min((abs(pos.x()-self.x(i,k)),j) for j,k in enumerate(self.tracks[i][3:5],3))
            if distance<9:
                start,end = self.tracks[i][3:5]
                slot = 4 if start==end and pos.x()>=self.x(i,end) else k
        self.drag = i,slot
        self.mouseMoveEvent(event)

    def mouseMoveEvent(self,event):
        if self.drag is None:
            return
        i,slot = self.drag
        n,offset = self.tracks[i][:2]
        frame = self.first+offset+round((event.position().x()-10)*self.span/max(1,self.width()-20))
        self.moved.emit(i,slot,max(1,min(n,frame)))

    def mouseReleaseEvent(self,event):
        self.drag = None


class ClipCanvas(Comparison):
    cropped = Signal(int,int,int,int)

    def __init__(self):
        super().__init__()
        self.annotations = []
        self.crop = self.origin = None
        self.side = 0

    def mousePressEvent(self,event):
        pos = event.position()
        self.side = int(not self.single and pos.x()>=self.width()*self.ratio)
        if self.crop and self.data and event.button()==Qt.LeftButton:
            image = self.image_rects[0]
            if not image.isEmpty():
                w,h = self.data[2]
                scale = image.width()/w
                point = (pos-image.topLeft())/scale
                bounds = QRectF(0,0,w,h)
                if image.adjusted(-8,-8,8,8).contains(pos):
                    self.origin = begin_crop(point,QRectF(*self.crop),bounds,scale)
                    return
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self.origin is None:
            return super().mouseMoveEvent(event)
        image = self.image_rects[0]
        w,h = self.data[2]
        scale = image.width()/w
        result = drag_crop(self.origin,(event.position()-image.topLeft())/scale,
                           QRectF(0,0,w,h),scale,not event.modifiers() & Qt.AltModifier)
        if result:
            self.cropped.emit(*result)

    def mouseReleaseEvent(self,event):
        if self.origin is not None:
            self.mouseMoveEvent(event)
            self.origin = None
        super().mouseReleaseEvent(event)

    def wheelEvent(self,event):
        self.side = int(event.position().x()>=self.width()*self.ratio)
        super().wheelEvent(event)

    def paintEvent(self,event):
        super().paintEvent(event)
        if not self.data:
            return
        from core.pose import decode
        from rendering import pose_overlay
        from rendering.overlay_data_store import corner_segments,is_interpolated
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            w,h = self.data[2]
            for i,rows in enumerate(self.annotations):
                r = self.image_rects[i]
                if not rows or r.isEmpty():
                    continue
                p.setClipRect(self.viewport(i).intersected(r))
                def project(x,y):
                    return QPointF(r.left()+x*r.width()/w,r.top()+y*r.height()/h)
                for item in rows:
                    x,y,bw,bh = (item[k] for k in ('x','y','w','h'))
                    rect = QRectF(project(x-bw/2,y-bh/2),project(x+bw/2,y+bh/2))
                    color = self.palette_rgb.get(str(item['class']).casefold(),(255,255,255))
                    p.setPen(QPen(QColor(*color),1.5))
                    p.setBrush(Qt.NoBrush)
                    if bw>0 and bh>0:
                        p.drawRect(rect)
                        if self.highlight and is_interpolated(item):
                            p.setPen(QPen(QColor(70,130,255),1.5))
                            for a,b in corner_segments((rect.topLeft(),rect.topRight(),rect.bottomRight(),rect.bottomLeft())):
                                p.drawLine(a,b)
                    p.drawText(rect.bottomLeft(),str(item['track_id']))
                    pose = decode(item.get('pose_json'))
                    if pose:
                        pose_overlay.draw_pose(p,pose,item.get('pose_review'),project,self.pose_options)
            if self.crop:
                r = self.image_rects[0]
                def screen(rect):
                    x,y,cw,ch = rect
                    return QRectF(r.x()+x*r.width()/w,r.y()+y*r.height()/h,cw*r.width()/w,ch*r.height()/h)
                p.setClipRect(self.viewport(0))
                shade = QPainterPath()
                shade.addRect(r)
                for rect in self.visible_tiles:
                    shade.addRect(screen(rect))
                p.fillPath(shade,QColor(0,0,0,145))
                for i,(op,*rect) in enumerate(self.areas):
                    color = QColor('#39e0a0' if op=='keep' else '#ff5858')
                    active = i==self.active_area
                    p.setPen(QPen(color,2 if active else 1,Qt.SolidLine if active else Qt.DashLine))
                    p.setBrush(Qt.NoBrush)
                    area = screen(rect)
                    p.drawRect(area)
                    if len(self.areas)>1:
                        p.drawText(area.topLeft()+QPointF(6,16),str(i+1))
                    if active:
                        p.setBrush(color)
                        for x,y in crop_handles(area).values():
                            p.drawRect(QRectF(x-3,y-3,6,6))


def row(layout,*widgets):
    line = QHBoxLayout()
    for obj in widgets:
        if isinstance(obj,str):
            obj = QLabel(tr(obj))
            obj.setAlignment((Qt.AlignRight if line.count() else Qt.AlignLeft) | Qt.AlignVCenter)
        if obj is None:
            line.addStretch()
        else:
            line.addWidget(obj)
    layout.addLayout(line)


def number(value,maximum,minimum=1):
    box = QSpinBox()
    box.setRange(minimum,maximum)
    box.setValue(value)
    return box


class ClipDialog(QDialog):
    def __init__(self,window):
        super().__init__(None, Qt.Window | Qt.WindowTitleHint | Qt.WindowSystemMenuHint |
                         Qt.WindowMinMaxButtonsHint | Qt.WindowCloseButtonHint)
        if hasattr(window,'windowIcon'):
            self.setWindowIcon(window.windowIcon())
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle(tr('Edit source video'))
        self.resize(900,740)
        self.main = window
        session = window.session
        self.source = Path(session.video_path)
        self.n = max(1,int(session.total_frames))
        self.dimensions = (int(session.width),int(session.height))
        self.source_pts = getattr(getattr(window,'video_pts_index',None),'pts',())
        self.fps = session.fps or 1.
        self.db = session.last_saved_path or session.annotation_path
        self.other = self.busy = self.reading = None
        self.readers = [ReplaySource(self.source),None]
        self.decoder = ThreadPoolExecutor(max_workers=1,thread_name_prefix='clip-preview')
        self.worker = ThreadPoolExecutor(max_workers=1,thread_name_prefix='clip-export')
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.poll_jobs)
        self.delay = QTimer(self,singleShot=True,interval=18)
        self.delay.timeout.connect(self.read)
        outer = QVBoxLayout(self)
        outer.setSpacing(4)
        self.source_label = FilePath()
        self.source_label.setReadOnly(True)
        self.source_label.setText(str(self.source))
        self.source_label.setToolTip(str(self.source))
        self.source_label.setMinimumWidth(220)
        self.layout_mode = QComboBox()
        self.layout_mode.add_translated_item(tr('Side by side'),'side')
        self.layout_mode.add_translated_item(tr('Split overlay'),'wipe')
        self.link = QCheckBox(tr('Link views'))
        self.link.setChecked(True)
        self.reset = QPushButton(tr('Reset alignment'))
        row(outer,'Source:',self.source_label,self.layout_mode,self.link,self.reset)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        pages = []
        for label in ('Trim / Crop','Replace'):
            page = QWidget()
            pages.append(QVBoxLayout(page))
            pages[-1].setContentsMargins(7,5,7,5)
            pages[-1].setSpacing(4)
            self.tabs.addTab(page,tr(label))
        self.crop_x,self.crop_y = [number(0,v-1,0) for v in self.dimensions]
        self.w,self.h = [number(v,v) for v in self.dimensions]
        self.crop_fields = (self.crop_x,self.crop_y,self.w,self.h)
        self.full = QPushButton(tr('Full frame'))
        self.action = QComboBox()
        self.action.add_translated_item(tr('Keep range'),'keep')
        self.action.add_translated_item(tr('Remove range'),'remove')
        self.area_action = QComboBox()
        self.area_action.add_translated_item(tr('Keep area'),'keep')
        self.area_action.add_translated_item(tr('Exclude area'),'exclude')
        self.areas = [('keep',0,0,*self.dimensions)]
        self.intervals = [('keep',1,self.n)]
        self.area_list,self.time_list = QComboBox(),QComboBox()
        self.add_area,self.drop_area,self.add_time,self.drop_time = [QPushButton(s) for s in ('+','−','+','−')]
        for area,combo,add,drop in [(True,self.area_list,self.add_area,self.drop_area),
                                    (False,self.time_list,self.add_time,self.drop_time)]:
            combo.setFixedWidth(68)
            combo.view().setMinimumWidth(220)
            combo.addItem('1')
            combo.currentIndexChanged.connect(lambda i,a=area:self.select_rule(a,i))
            add.setToolTip(tr('Add area') if area else tr('Add time range'))
            drop.setToolTip(tr('Remove area') if area else tr('Remove time range'))
            for button in (add,drop):
                button.setFixedWidth(28)
                button.clicked.connect(lambda _,a=area,adding=button is add:self.change_rules(a,adding))
        row(pages[0],'Area:',self.area_list,self.add_area,self.drop_area,self.area_action,
            'X:',self.crop_x,'Y:',self.crop_y,'W:',self.w,'H:',self.h,self.full)
        self.path = FilePath()
        self.path.setReadOnly(True)
        self.browse = QPushButton(tr('Select'))
        self.match = QPushButton(tr('Find match'))
        self.match.setToolTip(tr('Frames to search before and after the target frame. Zero searches the entire video.'))
        self.radius = number(0,99999999,0)
        self.radius.setSpecialValueText(tr('0 · All'))
        self.radius.setToolTip(self.match.toolTip())
        self.shift = number(0,self.n,1-self.n)
        self.shift.setToolTip(tr('Replacement frame = source frame + offset.'))
        self.sync = QCheckBox(tr('Link frames'))
        self.sync.setChecked(True)
        row(pages[1],'Replacement:',self.path,self.browse)
        self.ranges = []
        self.timeline = ClipTimeline()
        self.timeline.moved.connect(self.scrub)
        aligned = QGridLayout()
        pages[1].addLayout(aligned)
        for side in range(2):
            frame = number(window.current_frame if not side else 1,self.n)
            stamp = QLabel()
            stamp.setMinimumWidth(85)
            title = QLabel(tr('Target frame:') if side else tr('Source frame:'))
            start,end = (None,None) if side else (number(1,self.n),number(self.n,self.n))
            self.ranges.append((title,self.timeline,frame,start,end,stamp))
            group = QHBoxLayout()
            for widget in (title,frame,stamp):
                group.addWidget(widget)
            aligned.addLayout(group,0,side,Qt.AlignCenter)
            aligned.setColumnStretch(side,1)
            frame.valueChanged.connect(lambda _,i=side:self.seek(i))
        row(pages[1],'Frame offset:',self.shift,self.sync,None,'Frames before/after:',self.radius,self.match)
        self.mapping = QLabel()
        self.canvas = ClipCanvas()
        self.canvas.palette_rgb = window.class_colors
        self.canvas.highlight = window.track_ends_check.isChecked()
        outer.addWidget(self.canvas,1)
        outer.addWidget(self.timeline)
        self.time_controls = QWidget()
        controls = QVBoxLayout(self.time_controls)
        controls.setContentsMargins(0,0,0,0)
        start,end = self.ranges[0][3:5]
        self.set_start,self.set_end = QPushButton(tr('Set start')),QPushButton(tr('Set end'))
        self.set_start.clicked.connect(lambda:start.setValue(self.ranges[0][2].value()))
        self.set_end.clicked.connect(lambda:end.setValue(self.ranges[0][2].value()))
        for field in (start,end):
            field.valueChanged.connect(self.range_changed)
        row(controls,'Time:',self.time_list,self.add_time,self.drop_time,self.action,None,
            'Start:',start,self.set_start,'End:',end,self.set_end)
        outer.addWidget(self.time_controls)
        self.trim_frame = number(window.current_frame,self.n)
        self.trim_stamp = QLabel()
        self.trim_frame.valueChanged.connect(self.ranges[0][2].setValue)
        self.copy = QCheckBox(tr('Keyframe copy'))
        self.copy.setToolTip(tr('Copy needs a keyframe at the first frame and immediately after the last, or EOF.'))
        self.previous,self.play,self.next = QPushButton('<'),PlaybackButton(tr('▷')),QPushButton('>')
        for button in (self.previous,self.play,self.next):
            button.setFixedWidth(48)
        self.reverse = QCheckBox(tr('Reverse'))
        self.speed = QComboBox()
        self.speed.addItems(['0.25','0.5','1','2','4'])
        self.speed.setCurrentText('1')
        self.play_side = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.play.clicked.connect(self.toggle)
        self.previous.clicked.connect(lambda:self.wheel(-1))
        self.next.clicked.connect(lambda:self.wheel(1))
        self.speed.currentIndexChanged.connect(self.set_interval)
        self.space = QShortcut(Qt.Key_Space,self,activated=self.toggle)
        self.space.setAutoRepeat(False)
        self.reverse_key = QShortcut(Qt.Key_R,self,activated=self.reverse.toggle)
        centered_controls(outer,(self.trim_frame,self.trim_stamp,self.mapping),
                          (self.previous,self.play,self.next),(self.copy,self.reverse,QLabel(tr('Speed:')),self.speed))
        self.save_annotations = QCheckBox(tr('Include saved annotations'))
        self.save_annotations.setToolTip(tr('Write a new SQLite from the saved project. Save pending changes first.'))
        self.save_annotations.setChecked(self.saved())
        self.output = FilePath()
        self.choose = QPushButton(tr('Browse'))
        row(outer,'Output:',self.output,self.choose,self.save_annotations)
        self.status = FileReceipt()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.summary = QLabel()
        self.run = QPushButton(tr('Save as'))
        self.cancel = QPushButton(tr('Close'))
        footer = QHBoxLayout()
        footer.addWidget(self.summary)
        self.progress = QProgressBar()
        self.progress.hide()
        footer.addWidget(self.status,1)
        footer.addWidget(self.progress,1)
        footer.addWidget(self.run)
        footer.addWidget(self.cancel)
        outer.addLayout(footer)
        self.tabs.currentChanged.connect(self.mode)
        self.action.currentIndexChanged.connect(self.range_changed)
        self.area_action.currentIndexChanged.connect(self.crop_changed)
        self.shift.valueChanged.connect(self.offset_changed)
        self.copy.toggled.connect(self.suggest)
        self.browse.clicked.connect(self.pick)
        self.choose.clicked.connect(self.pick_output)
        self.match.clicked.connect(self.find)
        self.reset.clicked.connect(self.canvas.reset_alignment)
        self.sync.toggled.connect(self.link_frames)
        self.link.toggled.connect(self.view)
        self.layout_mode.currentIndexChanged.connect(self.view)
        self.canvas.wheelFrame.connect(self.wheel)
        self.canvas.cropped.connect(self.set_crop)
        self.full.clicked.connect(self.full_area)
        for field in self.crop_fields:
            field.valueChanged.connect(self.crop_changed)
        self.save_annotations.toggled.connect(self.update_form)
        self.run.clicked.connect(self.export)
        self.cancel.clicked.connect(self.reject)
        self.finished.connect(self.close_readers)
        self.mode()

    def saved(self):
        s = self.main.session
        return bool(self.db and Path(self.db).suffix.lower()=='.sqlite' and Path(self.db).is_file()
                    and not s.dirty and self.db==(s.last_saved_path or s.annotation_path))

    def operation(self):
        return self.action.currentData() if self.tabs.currentIndex()==0 else 'replace'

    def rule_fields(self,area):
        if area:
            return self.areas,self.area_list,self.area_action,self.crop_fields
        return self.intervals,self.time_list,self.action,self.ranges[0][3:5]

    def select_rule(self,area,i):
        if i<0:
            return
        rules,combo,action,fields = self.rule_fields(area)
        kind,*values = rules[i]
        with QSignalBlocker(action):
            action.setCurrentIndex(action.findData(kind))
        if area:
            self.set_crop(*values)
        else:
            for field,val in zip(fields,values):
                with QSignalBlocker(field):
                    field.setValue(val)
            self.range_changed()

    def change_rules(self,area,adding):
        rules,combo,action,fields = self.rule_fields(area)
        i = combo.currentIndex()
        if adding:
            if area:
                w,h = self.dimensions
                rules.append(('keep',w//4,h//4,max(1,w//2),max(1,h//2)))
            else:
                f = self.ranges[0][2].value()
                rules.append(('keep',f,f))
            i = len(rules)-1
        else:
            del rules[i]
            if not rules:
                rules.append(('keep',0,0,*self.dimensions) if area else ('keep',1,self.n))
            i = min(i,len(rules)-1)
        with QSignalBlocker(combo):
            combo.clear()
            combo.addItems([str(j+1) for j in range(len(rules))])
            combo.setCurrentIndex(i)
        self.select_rule(area,i)

    def update_rule(self,area):
        rules,combo,action,fields = self.rule_fields(area)
        i = combo.currentIndex()
        rules[i] = (action.currentData(),*(field.value() for field in fields))
        for j,(kind,*values) in enumerate(rules):
            label = ('+ ' if kind=='keep' else '− ')+str(j+1)
            combo.setItemText(j,label)
            combo.setItemData(j,action.itemText(action.findData(kind))+' · '+', '.join(map(str,values)),Qt.ToolTipRole)
            combo.setItemData(j,QColor('#23aa78' if kind=='keep' else '#fa5d56'),Qt.ForegroundRole)
        combo.setToolTip(combo.itemData(i,Qt.ToolTipRole))

    def full_area(self):
        self.area_action.setCurrentIndex(0)
        self.set_crop(0,0,*self.dimensions)

    def cropped(self):
        return self.operation()!='replace' and self.areas!=[('keep',0,0,*self.dimensions)]

    def update_copy(self):
        allowed = self.operation()=='keep' and len(self.intervals)==1 and not self.cropped()
        if not allowed:
            self.copy.setChecked(False)
        self.copy.setEnabled(allowed)
        self.suggest()

    def mode(self):
        self.stop()
        self.output.setModified(False)
        paired = self.operation()=='replace'
        self.tabs.setFixedHeight(self.tabs.tabBar().sizeHint().height()+
                                 self.tabs.currentWidget().layout().sizeHint().height()+6)
        self.canvas.single = not paired
        self.canvas.side = 0
        self.layout_mode.setVisible(paired)
        self.link.setVisible(paired)
        self.reset.setText(tr('Reset alignment') if paired else tr('Reset view'))
        for widget in (self.time_controls,self.copy,self.trim_frame,self.trim_stamp):
            widget.setVisible(not paired)
        self.mapping.setVisible(paired)
        self.save_annotations.setVisible(not paired)
        self.update_rule(True)
        self.update_rule(False)
        self.update_copy()
        self.view()
        self.status.setText(tr('Save pending changes to include annotations.') if self.main.session.dirty
                            else tr('Drag handles to resize. Hold Alt to disable edge snapping.') if not paired else '')
        self.canvas.reset_alignment()
        self.update_form()

    def suggest(self):
        if not self.output.isModified():
            if self.operation()=='replace':
                self.output.setText(str(self.other.with_name(self.other.stem+'_aligned.sqlite')) if self.other else '')
                return
            ext = self.source.suffix if self.copy.isEnabled() and self.copy.isChecked() else '.mp4'
            suffix = ('trim' if len(self.intervals)>1 and self.operation()!='replace' else self.operation())+('_crop' if self.cropped() else '')
            self.output.setText(str(self.source.with_name(self.source.stem+'_'+suffix+ext)))

    def include_annotations(self):
        return self.operation()=='replace' or self.save_annotations.isChecked()

    def update_form(self):
        self.save_annotations.setEnabled(self.saved())
        self.ranges[1][2].setEnabled(bool(self.other))
        self.radius.setEnabled(bool(self.other))
        self.match.setEnabled(bool(self.other))
        self.shift.setEnabled(bool(self.other))
        self.sync.setEnabled(bool(self.other))
        self.seek(0)

    def pick_output(self):
        path,_ = QFileDialog.getSaveFileName(self,tr('Save as'),self.output.text(),
                                             'SQLite (*.sqlite)' if self.operation()=='replace' else '')
        if path:
            self.output.setText(path)
            self.output.setModified(True)

    def pick(self):
        path,_ = QFileDialog.getOpenFileName(self,tr('Replacement video'),str(self.source.parent))
        if path:
            self.set_other(Path(path))

    def set_other(self,path):
        import cv2
        cap = cv2.VideoCapture(str(path))
        try:
            n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
            if n<1 or tuple(int(cap.get(i)) for i in (3,4))!=self.dimensions:
                self.status.setText(tr('Replacement needs a valid range and matching dimensions.'))
                return
            self.other_fps = cap.get(cv2.CAP_PROP_FPS) or 1.
        finally:
            cap.release()
        if self.readers[1]:
            self.decoder.submit(self.readers[1].close)
        self.other = Path(path)
        self.output.setModified(False)
        self.suggest()
        self.readers[1] = ReplaySource(path)
        self.path.setText(str(path))
        self.stop()
        with QSignalBlocker(self.sync):
            self.sync.setChecked(True)
        frame = self.ranges[1][2]
        with QSignalBlocker(self.shift):
            self.shift.setRange(1-self.n,n-1)
            self.shift.setValue(0)
        with QSignalBlocker(frame):
            frame.setRange(1,n)
        self.update_form()

    def view(self):
        self.canvas.linked = self.link.isChecked()
        self.canvas.wipe = not self.canvas.single and self.layout_mode.currentData()=='wipe'
        self.canvas.update()

    def set_crop(self,*rect):
        for field,val in zip(self.crop_fields,rect):
            with QSignalBlocker(field):
                field.setMaximum(max(field.maximum(),val))
                field.setValue(val)
        self.crop_changed()

    def crop_changed(self):
        for size,offset,total in zip((self.w,self.h),(self.crop_x,self.crop_y),self.dimensions):
            with QSignalBlocker(size):
                size.setMaximum(total-offset.value())
        self.update_rule(True)
        self.update_copy()
        self.seek(0)

    def stop(self):
        self.timer.stop()
        self.play.setText(tr('▷'))

    def set_interval(self):
        fps = self.other_fps if self.play_side else self.fps
        self.timer.setInterval(max(1,round(1000/fps/float(self.speed.currentText()))))

    def toggle(self):
        if self.busy or self.timer.isActive():
            self.stop()
            return
        self.play_side = self.active_side()
        self.set_interval()
        field = self.ranges[self.play_side][2]
        if field.value()==(field.minimum() if self.reverse.isChecked() else field.maximum()):
            field.setValue(field.maximum() if self.reverse.isChecked() else field.minimum())
        self.play.setText(tr('||'))
        self.timer.start()

    def tick(self):
        if self.reading or self.delay.isActive():
            return
        field = self.ranges[self.play_side][2]
        previous = field.value()
        field.setValue(previous+(-1 if self.reverse.isChecked() else 1))
        if previous==field.value():
            self.stop()

    def active_side(self):
        return self.canvas.side if self.operation()=='replace' and self.other else 0

    def scrub(self,i,k,f):
        self.stop()
        self.canvas.side = i
        if k==3:
            f = min(f,self.ranges[i][4].value())
        elif k==4:
            f = max(f,self.ranges[i][3].value())
        self.ranges[i][k].setValue(f)

    def wheel(self,delta):
        self.stop()
        f = self.ranges[self.active_side()][2]
        f.setValue(f.value()+delta)

    def link_frames(self,on):
        if on:
            self.shift.setValue(self.ranges[1][2].value()-self.ranges[0][2].value())
        self.update_form()

    def offset_changed(self):
        with QSignalBlocker(self.sync):
            self.sync.setChecked(True)
        self.update_form()

    def range_changed(self):
        self.update_rule(False)
        self.update_copy()
        self.seek(0)

    def span(self,i):
        if self.operation()=='replace':
            return (1,self.ranges[i][2].maximum())
        return tuple(field.value() for field in self.ranges[i][3:5])

    def seek(self,side):
        paired = self.operation()=='replace'
        offset = self.shift.value()
        if paired and self.sync.isChecked() and self.other:
            target = self.ranges[1-side][2]
            with QSignalBlocker(target):
                target.setValue(self.ranges[side][2].value()+(-offset if side else offset))
        tracks = []
        self.timeline.intervals = self.intervals
        self.timeline.active_kind = self.action.currentData()
        for i,(_,_,field,start,end,stamp) in enumerate(self.ranges):
            if i and (not paired or not self.other):
                continue
            f = field.value()
            bounds = (None,None) if paired else self.span(0)
            tracks.append((field.maximum(),offset if i else 0,f,*bounds))
            fps = self.other_fps if i else self.fps
            if not i and self.source_pts is not None and len(self.source_pts)>=field.maximum():
                stamp.setText(f'{self.source_pts[f-1]:.2f} / {self.source_pts[field.maximum()-1]+1/fps:.2f} s')
            else:
                stamp.setText(f'≈{(f-1)/fps:.2f} / {field.maximum()/fps:.2f} s')
        self.timeline.set_tracks(tracks)
        f = self.ranges[0][2].value()
        with QSignalBlocker(self.trim_frame):
            self.trim_frame.setValue(f)
        self.trim_stamp.setText(self.ranges[0][5].text())
        right = (self.readers[1],self.ranges[1][2].value()) if len(tracks)==2 else (None,0)
        self.canvas.crop = None if paired else tuple(field.value() for field in self.crop_fields)
        self.canvas.areas = self.areas
        self.canvas.active_area = self.area_list.currentIndex()
        self.canvas.visible_tiles = []
        valid = True
        if paired:
            self.mapping.clear()
            valid = bool(self.other)
            summary = tr('Select a replacement video.')
            if valid:
                count = self.ranges[1][2].maximum()
                first,last = max(1,1-offset),min(self.n,count-offset)
                self.mapping.setText(tr('Source {a}–{b} = Target {c}–{d}',a=first,b=last,c=first+offset,d=last+offset))
                valid = first<=last and self.saved() and self.sync.isChecked()
                summary = (tr('Save the source annotations first.') if not self.saved() else
                           tr('Link frames to confirm the alignment.') if not self.sync.isChecked() else
                           tr('Mapped replacement frames: {n}',n=last-first+1))
        else:
            try:
                crop,visible,hidden = area_plan(self.dimensions,self.areas)
                self.canvas.visible_tiles = visible
                count = sum(b-a+1 for a,b in time_plan(self.n,self.intervals))
                w,h = crop[2:] if crop else self.dimensions
                summary = tr('Output frames: {n}',n=count)+f' · {w} × {h}'
                if hidden:
                    summary += ' · '+tr('Black mask')
            except ValueError as exc:
                valid = False
                summary = tr(str(exc))
        self.run.setEnabled(valid and not self.busy)
        self.summary.setText(summary)
        self.requested = ((self.readers[0],f),right)
        if self.requested==getattr(self,'decoded',None):
            self.delay.stop()
            self.present()
        elif not self.reading:
            self.delay.start(0 if self.timer.isActive() else 18)

    def present(self):
        from core.pose import decode
        from rendering import pose_overlay
        f = self.decoded[0][1]
        self.canvas.captions = [tr('Source')+f' · {f}',tr('Replacement')]
        if self.decoded[1][0]:
            current = self.decoded[1][1]
            mapped = current-self.shift.value()
            label = str(mapped) if 1<=mapped<=self.n else '—'
            self.canvas.captions[1] += f' · {current}  =  '+tr('Source')+f' {label}'
        self.canvas.pictures = self.images
        self.canvas.data = Counter(),Counter(),self.dimensions,False
        self.canvas.annotations = []
        session = self.main.session
        if session.video_path and Path(session.video_path)==self.source:
            panel = self.main.pose_panel
            profiles = panel.profiles()
            for side,(reader,f) in enumerate(self.decoded):
                if reader is None:
                    break
                frame = f-self.shift.value() if side else f
                rows = session.frame_rows(frame,drawable_only=True).to_dict('records') if 1<=frame<=self.n else []
                self.canvas.annotations.append(rows)
                for item in rows:
                    pose = decode(item.get('pose_json'))
                    if pose:
                        panel.ensure_styles(pose_overlay.labels(pose,profiles,'roles').values())
            self.canvas.pose_options = panel.display_options(profiles)
        self.canvas.update()

    def read(self):
        if self.reading:
            return
        keys = self.requested
        def decode():
            return tuple(reader.read(f) if reader else None for reader,f in keys)
        self.reading = keys,self.decoder.submit(decode)
        self.poll.start(8)

    def find(self):
        a,b = self.span(1)
        focus = self.ranges[1][2].value()
        if radius:=self.radius.value():
            a,b = max(a,focus-radius),min(b,focus+radius)
        self.submit('match',match_picture,self.source,self.ranges[0][2].value(),self.other,a,b)

    def export(self):
        try:
            op = self.operation()
            session = self.main.session
            if not session.video_path or Path(session.video_path)!=self.source:
                raise ValueError(tr('Source changed. Reopen Clip.'))
            if self.include_annotations() and (not self.saved() or self.main.annotation_commit_busy()):
                raise ValueError(tr('Save the source annotations first.') if op=='replace' else
                                 tr('Save the annotation project first or turn off annotation export.'))
            annotation = self.db if self.include_annotations() else None
            exe = resolve_ffmpeg_executable(self.main.settings.value('export/ffmpeg_path','ffmpeg'))
            if not exe:
                raise ValueError(tr('FFmpeg not found.'))
            opts = dict(ffmpeg=exe,annotation=annotation)
            a,b = self.span(0)
            if self.cropped():
                opts['areas'] = list(self.areas)
            if op!='replace' and len(self.intervals)>1:
                opts['intervals'] = list(self.intervals)
                op = 'keep'
            if op=='replace':
                if not self.sync.isChecked() or not self.other:
                    raise ValueError(tr('Link frames to confirm the alignment.'))
                target = Path(self.output.text().strip())
                if not target.is_absolute() or target.suffix.lower()!='.sqlite' or target.exists():
                    raise ValueError(tr('Choose a new SQLite file.'))
                self.submit('align',align_annotations,self.source,self.other,annotation,target,
                            self.shift.value(),ffmpeg=exe)
                return
            elif op=='keep':
                opts['copy'] = self.copy.isEnabled() and self.copy.isChecked()
            opts['operation'] = op
            target = Path(self.output.text().strip())
            if not target.is_absolute() or not target.suffix:
                raise ValueError(tr('Choose a new output video path.'))
            self.submit('clip',edit_source,self.source,target,a,b,**opts)
        except (ValueError,OSError) as exc:
            self.status.setText(tr(str(exc)))

    def submit(self,kind,fn,*args,**kwargs):
        self.stop()
        self.stop_event = Event()
        self.counts = (0,0)
        if kind=='match':
            kwargs['progress'] = lambda i,n:setattr(self,'counts',(i,n))
        task = self.worker.submit(fn,*args,cancel=self.stop_event.is_set,**kwargs)
        self.busy = kind,task,job_start(self.main,kind,self.stop_event.set,self.source)
        self.frozen = [w for w in self.findChildren(QWidget) if w.parentWidget()==self
                       and w not in (self.cancel,self.status,self.progress) and w.isEnabled()]
        for w in self.frozen:
            w.setEnabled(False)
        self.space.setEnabled(False)
        self.reverse_key.setEnabled(False)
        self.cancel.setText(tr('Stop'))
        self.progress.reset()
        self.progress.setRange(0,0)
        self.progress.show()
        self.status.setText(tr('Processing…'))
        self.poll.start(40)

    def poll_jobs(self):
        if self.reading and self.reading[1].done():
            keys,task = self.reading
            self.reading = None
            if keys!=self.requested:
                if self.requested!=getattr(self,'decoded',None):
                    self.read()
            else:
                try:
                    self.images = task.result()
                    self.decoded = keys
                    self.present()
                except Exception as exc:
                    self.stop()
                    self.status.setText(tr(str(exc)))
        if self.busy and self.counts[1]:
            i,n = self.counts
            self.progress.setRange(0,n)
            self.progress.setValue(i)
            self.progress.setFormat('%v / %m · %p%')
            if self.busy[2]:
                self.busy[2].update(progress=i,total=n)
        if self.busy and self.busy[1].done():
            kind,task,job = self.busy
            self.busy = None
            for widget in self.frozen:
                widget.setEnabled(True)
            self.space.setEnabled(True)
            self.reverse_key.setEnabled(True)
            self.cancel.setText(tr('Close'))
            self.progress.hide()
            try:
                result = task.result()
                if kind=='match':
                    job.update(target_frame=result['frame'],offset=result['frame']-self.ranges[0][2].value())
                    self.sync.setChecked(False)
                    self.ranges[1][2].setValue(result['frame'])
                    self.sync.setChecked(True)
                    message = tr('Candidate frame {n}. Check both endpoints before transferring annotations.',n=result['frame'])
                else:
                    files = [Path(self.output.text().strip())]
                    message = tr('Saved: {path}',path=str(files[0]))
                    if kind=='clip':
                        files.append(files[0].with_name(files[0].name+'.frames.json'))
                        if self.include_annotations():
                            files.append(files[0].with_suffix('.sqlite'))
                        message += ''.join('\n'+str(path) for path in files[1:])
                    if result.get('removed_instances'):
                        message += ' · '+tr('Outside crop: {n}',n=result['removed_instances'])
                    message += ''.join('\n'+tr(note) for note in result['warnings'])
                if kind=='match':
                    self.status.setText(message)
                else:
                    self.status.show_paths(message,*files)
                job_end(self.main,job,'completed')
            except CancelledError:
                self.status.setText(tr('Cancelled'))
                job_end(self.main,job,'cancelled')
            except Exception as exc:
                self.status.setText(tr(str(exc)) or tr('Cancelled'))
                job_end(self.main,job,'cancelled' if task.cancelled() else 'failed',exc)
        if not self.reading and not self.busy:
            self.poll.stop()

    def reject(self):
        if self.busy:
            self.stop_event.set()
            self.status.setText(tr('Cancelling…'))
            return
        super().reject()

    def close_readers(self):
        self.stop()
        self.delay.stop()
        self.poll.stop()
        for reader in self.readers:
            if reader:
                self.decoder.submit(reader.close)
        self.decoder.shutdown(wait=False)
        self.worker.shutdown(wait=False)
