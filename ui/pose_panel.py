"""Pose overlay and single-instance edits through the normal Reviewer command path."""
from pathlib import Path
from PySide6.QtCore import QEvent, Qt, QPointF, QProcess, QProcessEnvironment
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFileDialog, QGridLayout, QScrollArea, QWidget
from app.i18n import tr
from core.pose import decode, point
from ui.widgets import QCheckBox, QComboBox, QLabel, QLineEdit, CompactTextButton
from ui.region_panel import pixel
from ui.pose_styles import point_style, write_style
from rendering.marker_symbols import draw_coordinate_marker


class PosePanel(QScrollArea):
    def __init__(self, window):
        super().__init__()
        self.w = window
        self.drag = None
        self.styles = {}
        self.setWidgetResizable(True)
        panel = QWidget()
        self.setWidget(panel)
        layout = QGridLayout(panel)
        layout.setContentsMargins(4,4,4,4)
        layout.setSpacing(3)
        self.points = QCheckBox(tr('Keypoints'))
        self.edges = QCheckBox(tr('Skeleton'))
        self.arrow = QCheckBox(tr('Thorax to head'))
        self.names = QCheckBox(tr('Point names'))
        self.scores = QCheckBox(tr('Point scores'))
        for i, name in enumerate(('points','edges','arrow','names','scores')):
            check = getattr(self,name)
            key = 'pose_display/'+name
            check.setChecked(window.settings.value(key,i<3,type=bool))
            check.toggled.connect(lambda checked,k=key: self.set_display(k,checked))
            layout.addWidget(check,0,i)
        self.instance = QComboBox()
        self.node = QComboBox()
        self.edit = QCheckBox(tr('Edit points'))
        self.move = QCheckBox(tr('Move instance'))
        self.swap = CompactTextButton(tr('Swap head / abdomen'))
        self.remove = CompactTextButton(tr('Missing'))
        self.occlude = CompactTextButton(tr('Occluded'))
        self.lock = CompactTextButton(tr('Lock / unlock'))
        self.restore = CompactTextButton(tr('Visible'))
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.instance,1,0,1,2)
        layout.addWidget(self.node,1,2)
        layout.addWidget(self.edit,1,3)
        layout.addWidget(self.move,1,4)
        for i,button in enumerate((self.swap,self.remove,self.occlude,self.lock,self.restore)):
            layout.addWidget(button,2,i)
            button.clicked.connect(lambda checked=False,b=button:self.change(b))
        layout.addWidget(self.status,3,0,1,5)
        self.python = QLineEdit()
        self.python.setReadOnly(True)
        self.python.setPlaceholderText(tr('Use AR_SLEAP_PYTHON or current environment'))
        self.python.setText(str(window.settings.value('inference/sleap_python','')))
        self.browse = CompactTextButton(tr('SLEAP Python'))
        self.browse.clicked.connect(self.select_python)
        layout.addWidget(self.browse,4,0)
        layout.addWidget(self.python,4,1,1,4)
        self.arenas = QCheckBox(tr('Upper / lower IDs'))
        self.load = CompactTextButton(tr('Import poses'))
        self.load.clicked.connect(self.import_poses)
        self.report = QLabel()
        self.report.setWordWrap(True)
        layout.addWidget(self.load,5,0)
        layout.addWidget(self.arenas,5,1)
        layout.addWidget(self.report,5,2,1,3)
        self.issue = QComboBox()
        for key,label in [('','All pose flags'),('missing_point','Missing point'),('short_axis','Short axis'),
                          ('turn','Abrupt turn'),('multiple','Multiple candidates'),('reselected','Reselected'),
                          ('interpolated','Interpolated')]:
            self.issue.addItem(tr(label),key)
        self.previous = CompactTextButton(tr('Previous flag'))
        self.next = CompactTextButton(tr('Next flag'))
        self.previous.clicked.connect(lambda:self.jump(False))
        self.next.clicked.connect(lambda:self.jump(True))
        layout.addWidget(self.issue,6,0,1,2)
        layout.addWidget(self.previous,6,2)
        layout.addWidget(self.next,6,3)
        self.style_btn = CompactTextButton(tr('Style'))
        self.style_btn.setEnabled(False)
        self.style_btn.clicked.connect(self.edit_style)
        layout.addWidget(self.style_btn,6,4)
        layout.setRowStretch(7,1)
        self.instance.currentIndexChanged.connect(self.sync_nodes)
        self.node.currentIndexChanged.connect(self.describe)
        window.canvas.installEventFilter(self)

    def set_display(self, key, checked):
        self.w.settings.setValue(key,checked)
        self.w.canvas.update()

    def ensure_styles(self, names):
        for name in names:
            if name not in self.styles:
                self.styles[name] = point_style(self.w.settings,name)

    def show_style(self, name):
        self.style_btn.setEnabled(bool(name))
        icon = QPixmap(18,18)
        icon.fill(Qt.transparent)
        if name:
            self.ensure_styles([name])
            painter = QPainter(icon)
            painter.setRenderHint(QPainter.Antialiasing)
            draw_coordinate_marker(painter,QPointF(9,9),dict(self.styles[name],size=13))
            painter.end()
        self.style_btn.setIcon(QIcon(icon))

    def edit_style(self):
        from ui.marker_types import MarkerStyleDialog
        name = self.node.currentText()
        if not name:
            return
        dialog = self.style_dialog = MarkerStyleDialog('coordinate',self.styles[name],self)
        dialog.setWindowTitle(tr('Style')+' · '+name)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        def save():
            self.styles[name] = write_style(self.w.settings,name,dialog.style_values)
            self.w.settings.sync()
            self.show_style(self.node.currentText())
            self.w.canvas.update()
        dialog.accepted.connect(save)
        dialog.open()

    def jump(self, forward):
        rows = self.w.session.working_df
        issue = self.issue.currentData()
        if 'pose_review' in rows:
            status = rows['pose_review']
            mask = status.eq(issue) if issue else status.notna() & ~status.isin(['manual',''])
            frames = rows.loc[mask,'frame']
            current = self.w.current_frame
            candidates = frames[frames>current] if forward else frames[frames<current]
            if not candidates.empty:
                self.w.seek_frame(int(candidates.min() if forward else candidates.max()),preserve_playback=False)
                return
        self.status.setText(tr('No further pose flags.'))

    def previewing(self):
        lab = getattr(getattr(self.w, 'inference_ui', None), 'lab', None)
        return ((lab and lab.active()) or getattr(self.w,'_raw_preview_cache',None)
                or getattr(self.w,'temporary_inference_rows_by_frame', None))

    def import_poses(self):
        video = self.w.session.video_path
        if not video or not Path(video).is_file():
            self.report.setText(tr('Open a video first.'))
            return
        source,_ = QFileDialog.getOpenFileName(self,tr('Select 000000.npz, predictions.csv or SLP'),'',
                                               'Pose (*.npz *.csv *.slp)')
        if not source:
            return
        output,_ = QFileDialog.getSaveFileName(self,tr('Create a new result'),str(Path(source).with_suffix('.sqlite')),
                                               'SQLite (*.sqlite)')
        if not output:
            return
        if Path(output).exists():
            self.report.setText(tr('Choose a new filename.'))
            return
        try:
            program,args = self.w.inference_worker_command()
        except ValueError as exc:
            self.report.setText(str(exc))
            return
        env = QProcessEnvironment.systemEnvironment()
        if self.python.text():
            env.insert('AR_SLEAP_PYTHON',self.python.text())
        proc = QProcess(self)
        proc.setProcessEnvironment(env)
        self.load.setEnabled(False)
        self.report.setText(tr('Importing poses…'))
        from ui.reviewer_workflows import job_start, job_end
        job = job_start(self.w,'pose_import',proc.kill,output)
        def finish(code):
            if not code and Path(output).is_file():
                job_end(self.w,job,'completed')
                self.report.setText(tr('Open result')+' · '+output)
            else:
                message = bytes(proc.readAllStandardOutput() or proc.readAllStandardError())
                status = 'cancelled' if job.get('status')=='cancel_requested' else 'failed'
                job_end(self.w,job,status)
                self.report.setText(message.decode('utf8','replace')[-500:] or proc.errorString())
            self.load.setEnabled(True)
            proc.deleteLater()
        proc.errorOccurred.connect(lambda error: finish(1) if error==QProcess.FailedToStart else None)
        proc.finished.connect(finish)
        proc.start(program,[*args,'--video',str(video),'--import-pose',source,'--pose-output',output]
                   + (['--two-arenas'] if self.arenas.isChecked() else []))

    def select_python(self):
        path,_ = QFileDialog.getOpenFileName(self,tr('Select trusted SLEAP Python'),self.python.text(),
                                            'Python (python.exe python3 python)')
        if path:
            self.python.setText(path)
            self.w.settings.setValue('inference/sleap_python',path)

    def showEvent(self,event):
        super().showEvent(event)
        self.refresh()

    def hideEvent(self,event):
        self.drag = None
        super().hideEvent(event)

    def current(self):
        uid = self.instance.currentData()
        if uid is not None:
            row = self.w.session.row_by_uid(str(uid))
            if row is not None and int(row['frame'])==self.w.current_frame:
                return row
        return None

    def refresh(self):
        if not self.isVisible():
            return
        self.drag = None
        old = self.instance.currentData()
        self.instance.blockSignals(True)
        self.instance.clear()
        if 'pose_json' in self.w.session.working_df:
            for row in self.w.session.frame_rows(self.w.current_frame).to_dict('records'):
                if decode(row.get('pose_json')):
                    self.instance.addItem(f"{row['class']}  #{row['track_id']}", str(row['_review_uid']))
        self.instance.setCurrentIndex(max(0,self.instance.findData(old)))
        self.instance.blockSignals(False)
        self.sync_nodes()

    def sync_nodes(self,*_):
        row = self.current()
        old = self.node.currentText()
        self.node.clear()
        if row is not None:
            nodes = decode(row['pose_json'])['nodes']
            self.ensure_styles(nodes)
            self.node.addItems(list(nodes))
            self.node.setCurrentIndex(max(0,self.node.findText(old)))
        self.describe()

    def describe(self,*_):
        row = self.current()
        node = self.node.currentText()
        self.show_style(node)
        text = tr('Open a pose result. Select a point or drag it on the paused image.')
        if row is not None and node:
            data = decode(row['pose_json'])['nodes'][node]
            text = f"{node}   {data['origin']} · {data['state']}    {data['x']}, {data['y']}"
            flag = row.get('pose_review')
            if isinstance(flag,str) and flag:
                text += ' · '+flag
            if data.get('locked'):
                text += '   '+tr('Locked')
        self.status.setText(text)

    def change(self, action, target=None):
        row = self.current()
        key = self.node.currentText()
        if self.previewing():
            self.status.setText(tr('Load the result before editing points.'))
            return
        if row is None or not key or self.w.playback_is_running():
            return
        actions = {self.edit:'place',self.move:'move',self.lock:'lock',self.swap:'swap',
                   self.remove:'remove',self.occlude:'occlude',self.restore:'restore'}
        args = dict(uid=str(row['_review_uid']),node=key,action=actions[action])
        if target is not None:
            args.update(x=target[0],y=target[1])
        api = self.w.reviewer_api
        try:
            api.call('edit',kind='pose',revision=api.revision(),allow_actions=True,**args)
        except (ValueError,RuntimeError) as exc:
            self.status.setText(tr(str(exc)))
            return
        self.refresh()
        self.w.canvas.update()

    def eventFilter(self,obj,event):
        if obj is not self.w.canvas or not self.isVisible() or not self.edit.isChecked():
            return False
        if event.type() not in (QEvent.MouseButtonPress,QEvent.MouseButtonRelease,QEvent.MouseMove):
            return False
        if event.type()==QEvent.MouseMove:
            return self.drag is not None
        if event.button()!=Qt.LeftButton or self.w.playback_is_running():
            return False
        try:
            target = obj.widget_to_source_float(event.position())
        except ValueError:
            self.drag = None
            return True
        if event.type()==QEvent.MouseButtonPress:
            hits = []
            for row in self.w.session.frame_rows(self.w.current_frame).to_dict('records'):
                pose = decode(row.get('pose_json'))
                for name in pose.get('nodes',{}):
                    pt = point(pose,name)
                    if pt:
                        hits.append(((pixel(obj,*pt)-event.position()).manhattanLength(), str(row['_review_uid']), name))
            if hits and min(hits)[0]<16:
                _,uid,name = min(hits)
                self.instance.setCurrentIndex(self.instance.findData(uid))
                self.node.setCurrentText(name)
            self.drag = (self.w.session,self.w.current_frame,self.instance.currentData(),self.node.currentText())
        else:
            if self.drag == (self.w.session,self.w.current_frame,self.instance.currentData(),self.node.currentText()):
                self.change(self.move if self.move.isChecked() else self.edit, target)
            self.drag = None
        return True

    def paint(self,painter):
        w = self.w
        if self.previewing():
            rows = w.inference_preview_rows(w.current_frame)
        elif 'pose_json' in w.session.working_df:
            rows = w.session.frame_rows(w.current_frame,drawable_only=True).to_dict('records')
        else:
            return
        for row in rows:
            pose = decode(row.get('pose_json'))
            if not pose:
                continue
            points = {k:pixel(w.canvas,*xy) for k in pose['nodes'] if (xy:=point(pose,k))}
            if self.edges.isChecked():
                painter.setPen(QPen(QColor('#ecf1f8'),2))
                for a,b in pose['edges']:
                    if a in points and b in points:
                        painter.drawLine(points[a],points[b])
            if self.arrow.isChecked() and {'head','thorax'} <= points.keys() and str(row.get('pose_review'))!='short_axis':
                start,tip = points['thorax'],points['head']
                v = tip-start
                length = (v.x()**2+v.y()**2)**.5
                if length>1:
                    unit = v/length
                    normal = QPointF(-unit.y(),unit.x())
                    end = tip+unit*10
                    painter.setPen(QPen(QColor('#ffdc45'),2))
                    painter.drawLine(start,end)
                    for sign in (-1,1):
                        painter.drawLine(end,end-unit*7+normal*(sign*4))
            self.ensure_styles(pose['nodes'])
            for name,pos in points.items():
                data = pose['nodes'][name]
                style = self.styles[name]
                if self.points.isChecked():
                    draw_coordinate_marker(painter,pos,style)
                    if data['origin'] in ('manual','interpolated'):
                        line = Qt.SolidLine if data['origin']=='manual' else Qt.DashLine
                        painter.setPen(QPen(Qt.white,1,line))
                        painter.setBrush(Qt.NoBrush)
                        radius = (style['size']+style['outline'])/2+2
                        painter.drawEllipse(pos,radius,radius)
                label = name if self.names.isChecked() else ''
                if self.scores.isChecked() and data['score'] is not None:
                    label += f" {data['score']:.2f}"
                if label:
                    painter.setPen(QColor(style['fill']))
                    painter.drawText(pos+QPointF(style['size']/2+3,-5),label)
