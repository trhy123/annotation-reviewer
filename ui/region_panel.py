"""Calibrate > ROI. Only automatic candidates use this region."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import math
import sqlite3
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QEvent, QPointF, Qt, QSettings, QSignalBlocker, QTimer
from PySide6.QtGui import QColor, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QSizePolicy, QSpinBox, QWidget

from app.i18n import bind_text, tr
from ui.roi_shape import ShapeDialog, shape_summary
from core.inference_roi import Region, fit_arenas, load_roi, outline
from core.pose import encode
from ui.pose_profiles import profiles_for
from media.analysis_clock import source_video_fingerprint
from ui.widgets import QCheckBox, QComboBox, QLabel, QLineEdit, CompactTextButton


def pixel(canvas, x, y):
    return QPointF(canvas.video_to_widget_float(*canvas.source_to_display_float(x,y)))


def draw_shape(kind, path, angle, inner):
    import cv2
    import numpy as np
    (x,y),(u,v) = path[0],path[-1]
    center = [(x+u)/2,(y+v)/2]
    sizes = [abs(u-x),abs(v-y)]
    if kind in ('circle','ring'):
        r = math.dist(path[0],path[-1])
        shape = dict(center=[x,y],radius=r)
        if kind=='ring':
            shape.update(inner_radius=r*inner/100)
    elif kind=='ellipse':
        shape = dict(center=center,radii=[s/2 for s in sizes],angle=angle)
    elif kind in ('rectangle','rotated_rectangle'):
        shape = dict(center=center,size=sizes,angle=angle if kind=='rotated_rectangle' else 0)
    else:
        pts = cv2.approxPolyDP(np.asarray(path,np.float32),1.5,True).reshape(-1,2)
        shape = dict(points=pts.tolist())
    return dict(type=kind,**shape)


class RegionPanel(QWidget):
    def __init__(self, window):
        super().__init__()
        self.w = window
        self.key = None
        self.region = None
        self.config = None
        self.opacity = window.settings.value('roi/opacity', 45, type=int)
        self.path = []
        grid = QGridLayout(self)
        grid.setContentsMargins(4, 3, 4, 3)
        grid.setSpacing(3)
        grid.setAlignment(Qt.AlignTop)
        self.enabled = QCheckBox(tr('Enable ROI'))
        self.mask = QCheckBox(tr('Mask input'))
        self.mask.setToolTip(tr('Mask model input outside the ROI. Changing this requires new inference.'))
        self.enabled.setToolTip(tr('Filter automatic inference and tracking. Manual edits are unrestricted.'))
        self.anchor = QComboBox()
        self.anchor.add_translated_item(tr('Box center'),'candidate_center')
        self.anchor.setToolTip(tr('Use the chosen keypoint for automatic results. Use box center when missing, occluded or below 0.5 confidence.'))
        self.maximum = QSpinBox()
        self.maximum.setRange(0,10000)
        self.maximum.setSpecialValueText(tr('Unlimited'))
        self.maximum.setToolTip(tr('Maximum detections per included shape. Zero means unlimited.'))
        self.maximum.setPrefix(tr('Max '))
        self.maximum.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.kind = QComboBox()
        for name in ('rectangle','rotated_rectangle','circle','ellipse','ring','polygon','freehand'):
            self.kind.add_translated_item(tr(name.replace('_',' ').title()),name)
        self.exclude = QCheckBox(tr('Exclude'))
        self.rotation = QSpinBox()
        self.rotation.setRange(-180,180)
        self.rotation.setSuffix('°')
        self.inner = QSpinBox()
        self.inner.setRange(1,99)
        self.inner.setValue(65)
        self.inner.setPrefix(tr('Inner '))
        bind_text(self.maximum, 'prefix', tr('Max '), 'setPrefix', 'prefix')
        bind_text(self.inner, 'prefix', tr('Inner '), 'setPrefix', 'prefix')
        bind_text(self.maximum, 'special', tr('Unlimited'), 'setSpecialValueText', 'specialValueText')
        self.inner.setSuffix('%')
        self.snap = QCheckBox(tr('Snap'))
        self.snap.setToolTip(tr('Preview nearby edges when you finish drawing. Hold Alt to keep your drawing.'))
        self.snap.setChecked(window.settings.value('roi/snap', False, type=bool))
        self.snap.toggled.connect(lambda on: window.settings.setValue('roi/snap', on))
        self.snap.toggled.connect(self.reset_path)
        self.draw = CompactTextButton(tr('Draw ROI'))
        self.draw.setCheckable(True)
        self.shapes = QComboBox()
        for combo in (self.shapes,self.kind,self.anchor):
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(6)
            combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.geometry = QLineEdit()
        self.geometry.setPlaceholderText(tr('Selected shape in source pixels'))
        self.shapes.currentIndexChanged.connect(self.describe)
        self.apply = CompactTextButton(tr('Edit shape…'))
        self.copy_shape = CompactTextButton(tr('Duplicate'))
        self.copy_shape.clicked.connect(self.duplicate)
        self.geometry.textChanged.connect(self.sync_apply)
        self.geometry.returnPressed.connect(self.apply.click)
        self.geometry.setToolTip(tr('Original pixel coordinates. Use Edit shape to change them, or paste ROI JSON here.'))
        self.remove = CompactTextButton(tr('Remove shape'))
        self.clear = CompactTextButton(tr('Clear ROI'))
        self.load = CompactTextButton(tr('Import ROI'))
        self.save = CompactTextButton(tr('Export ROI'))
        self.fit = CompactTextButton(tr('Find circles'))
        self.hint = QLabel(tr('Circle: drag from center. Polygon: click vertices, right-click to finish.'))
        self.hint.setWordWrap(True)
        self.hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.dual = CompactTextButton(tr('Fit two arenas'))
        options = QHBoxLayout()
        options.addWidget(self.enabled)
        options.addWidget(self.mask)
        options.addWidget(self.anchor, 3)
        options.addWidget(self.maximum, 2)
        grid.addLayout(options, 0, 0, 1, 4)
        draw = QHBoxLayout()
        draw.addWidget(self.kind, 1)
        draw.addWidget(self.rotation)
        draw.addWidget(self.inner)
        draw.addWidget(self.snap)
        draw.addWidget(self.exclude)
        draw.addWidget(self.draw)
        grid.addLayout(draw, 1, 0, 1, 4)
        for i, button in enumerate((self.fit, self.dual, self.load, self.save)):
            grid.addWidget(button, 2, i)
        actions = QHBoxLayout()
        actions.addWidget(self.shapes, 1)
        actions.addWidget(self.copy_shape)
        actions.addWidget(self.remove)
        actions.addWidget(self.clear)
        grid.addLayout(actions, 3, 0, 1, 4)
        grid.addWidget(self.geometry, 4, 0, 1, 3)
        grid.addWidget(self.apply, 4, 3)
        grid.addWidget(self.hint, 5, 0, 1, 4)
        self.candidate = QLabel()
        self.cycle = CompactTextButton(tr('Next (Tab)'))
        self.use = CompactTextButton(tr('Use (Enter)'))
        self.discard = CompactTextButton(tr('Cancel (Esc)'))
        self.cycle.clicked.connect(self.cycle_shape)
        self.use.clicked.connect(self.use_shape)
        self.discard.clicked.connect(self.reset_path)
        for i, control in enumerate((self.candidate, self.cycle, self.use, self.discard)):
            grid.addWidget(control, 5, i)
        for i in range(4):
            grid.setColumnStretch(i, 1)
        self.dual.clicked.connect(self.find_arenas)
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.finish_arenas)
        self.enabled.toggled.connect(self.options)
        self.mask.toggled.connect(self.options)
        self.maximum.valueChanged.connect(self.options)
        self.anchor.currentIndexChanged.connect(self.options)
        self.draw.toggled.connect(self.reset_path)
        self.kind.currentIndexChanged.connect(self.reset_path)
        self.exclude.toggled.connect(self.reset_path)
        self.rotation.valueChanged.connect(self.reset_path)
        self.inner.valueChanged.connect(self.reset_path)
        self.rotation.setToolTip(tr('Rotation in degrees'))
        self.inner.setToolTip(tr('Inner radius as a percentage of the outer radius'))
        self.reset_path()
        self.apply.clicked.connect(self.edit_shape)
        self.remove.clicked.connect(lambda: self.modify('remove'))
        self.clear.clicked.connect(lambda: self.modify('clear'))
        self.load.clicked.connect(self.import_file)
        self.save.clicked.connect(self.export_file)
        self.fit.clicked.connect(self.find_circles)
        self.describe()
        window.canvas.installEventFilter(self)

    def active(self):
        return self.isVisible() and self.w.calibrate_tab_widget.currentWidget() is self

    def reset_path(self,*_):
        self.path = []
        self.drafts = []
        self.hint.show()
        for control in (self.candidate, self.cycle, self.use, self.discard):
            control.hide()
        kind = self.kind.currentData()
        self.rotation.setVisible(kind in ('rotated_rectangle', 'ellipse'))
        self.inner.setVisible(kind == 'ring')
        self.w.canvas.update()

    def history(self):
        return QSettings(str(Path(self.w.settings.fileName()).with_name('roi-history.ini')), QSettings.IniFormat)

    def lookup(self,video):
        if not video or not Path(video).is_file():
            return None
        sidecar = Path(video).with_suffix('.roi.json')
        if sidecar.is_file():
            return load_roi(sidecar, video, automatic=True)
        digest = source_video_fingerprint(video)
        value = json.loads(self.history().value(digest,'null'))
        if value is not None and (not isinstance(value,dict) or not isinstance(value.get('video'),dict)):
            raise ValueError('Invalid ROI file.')
        if value is not None and value['video'].get('video_sample_sha256') not in (None,digest):
            raise ValueError('ROI video fingerprint mismatch.')
        return value

    def refresh(self):
        s = self.w.session
        key = (id(s),str(s.video_path),s.width,s.height,id(s.metadata.get('inference_roi')))
        if self.key==key:
            return
        self.key = key
        self.reset_path()
        self.draw.setChecked(False)
        self.config = self.region = None
        self.load_error = ''
        try:
            value = s.metadata.get('inference_roi')
            if value is None:
                value = self.lookup(s.video_path)
            self.restore(value)
        except (ValueError,TypeError,OSError,KeyError,IndexError) as exc:
            self.restore(None)
            self.load_error = str(exc)
            self.hint.setText(tr(self.load_error))
            self.clear.setEnabled(True)

    def restore(self,value):
        s = self.w.session
        region = None
        if value is not None:
            if not isinstance(value,dict) or not isinstance(value.get('video'),dict):
                raise ValueError('Invalid ROI file.')
            video = value['video']
            fp = video.get('video_sample_sha256')
            if fp and s.video_path and Path(s.video_path).is_file() and fp!=source_video_fingerprint(s.video_path):
                raise ValueError('ROI video fingerprint mismatch.')
            region = Region(value,s.width,s.height,profiles_for(self.w, s.metadata))
        self.config = copy.deepcopy(value)
        self.region = region if value and value.get('enabled') else None
        opts = (value or {}).get('apply',{})
        self.loading = True
        try:
            self.enabled.setChecked(bool(self.region))
            self.mask.setChecked(opts.get('input')=='mask')
            self.maximum.setValue(int(opts.get('max_per_include') or 0))
            self.refresh_anchors()
            self.shapes.clear()
            for item in (value or {}).get('shapes',[]):
                idx = self.shapes.count()
                title = tr('{sign} {kind} · {name}', sign='−' if item['op']=='exclude' else '+',
                           kind=tr(item['type'].replace('_', ' ').title()), name=item.get('name') or item.get('id', idx+1))
                self.shapes.add_translated_item(title, None)
        finally:
            self.loading = False
        self.describe()
        self.w.canvas.update()

    def refresh_anchors(self):
        # Store the role, never the translated display name or a dropdown index.
        opts = (self.config or {}).get('apply', {})
        role = {'thorax': 'thorax', 'keypoint': opts.get('keypoint')}.get(opts.get('filter'))
        choices = {}
        if self.region:
            self.region.profiles = profiles_for(self.w, self.w.session.metadata)
        model = self.w.inference_ui.model_info
        for groups, metadata in ((model.get('pose_names') or {}, model),
                                 (self.w.pose_panel.project_names(), self.w.session.metadata)):
            profiles = profiles_for(self.w, metadata)
            for names in groups.values():
                spec = profiles.get(encode(list(names)))
                if spec:
                    choices.update(zip(spec['roles'], spec['labels']))
                else:
                    choices.update((name, name) for name in names)
        if role:
            choices.setdefault(role, role)
        with QSignalBlocker(self.anchor):
            while self.anchor.count() > 1:
                self.anchor.removeItem(1)
            index = 0
            if 'thorax' in choices:
                choices = {'thorax': choices['thorax'], **choices}
            for key, label in choices.items():
                if role == key:
                    index = self.anchor.count()
                title = tr('Thorax or center') if key == label == 'thorax' else tr('{point} or center', point=label)
                self.anchor.add_translated_item(title, key)
            self.anchor.setCurrentIndex(index)

    def describe(self,*_):
        i = self.shapes.currentIndex()
        shapes = (self.config or {}).get('shapes',[])
        shape = shapes[i] if 0 <= i < len(shapes) else None
        self.geometry.clear()
        self.geometry.setPlaceholderText(shape_summary(shape) if shape else tr('Draw a region or paste ROI JSON'))
        self.remove.setEnabled(bool(shape) and not shape.get('locked'))
        self.clear.setEnabled(bool(shapes) and not any(s.get('locked') for s in shapes))
        self.copy_shape.setEnabled(bool(shape))
        self.sync_apply()

    def sync_apply(self, *_):
        supplied = bool(self.geometry.text().strip())
        self.apply.setText(tr('Apply') if supplied else tr('Edit shape…'))
        self.apply.setEnabled(supplied or self.shapes.currentIndex() >= 0)

    def edit_shape(self):
        if self.geometry.text().strip():
            self.modify('apply')
        elif self.shapes.currentIndex() >= 0:
            shape = self.config['shapes'][self.shapes.currentIndex()]
            self.shape_dialog = ShapeDialog(self, shape)
            self.shape_dialog.open()

    def duplicate(self):
        item = copy.deepcopy(self.config['shapes'][self.shapes.currentIndex()])
        item.update(id=uuid4().hex[:8], locked=False)
        if 'points' in item:
            item['points'] = [[x + 10, y + 10] for x, y in item['points']]
        else:
            item['center'] = [v + 10 for v in item['center']]
        self.modify('draw', [item])

    def commit(self,value):
        if self.w.annotation_commit_busy():
            raise ValueError('Wait for the active edit or save to finish.')
        s = self.w.session
        if s.width<=0 or s.height<=0:
            raise ValueError('Open a video first.')
        if not isinstance(value,dict):
            raise ValueError('Invalid ROI file.')
        self.restore(value)
        self.reset_path()
        self.load_error = ''
        if s.video_path and Path(s.video_path).is_file():
            digest = source_video_fingerprint(s.video_path)
            value['video']['video_sample_sha256'] = digest
            self.config = copy.deepcopy(value)
            self.history().setValue(digest,json.dumps(value))
        s.metadata['inference_roi'] = value
        s.mark_metadata_dirty()
        self.key = (id(s),str(s.video_path),s.width,s.height,id(value))
        lab = self.w.inference_ui.lab
        if lab.active():
            lab.cancel()
            lab.config_changed()
        self.w.update_window_title()
        self.hint.setText(tr('ROI applies to automatic results. Existing annotations are unchanged.'))

    def options(self,*_):
        if not getattr(self,'loading',False):
            self.modify('options')

    def modify(self,op,extra=(), *, unlock=False):
        s = self.w.session
        shapes = list((self.config or {}).get('shapes',[]))
        i = self.shapes.currentIndex()
        try:
            obj = extra
            if op=='apply' and self.geometry.text().strip():
                obj = json.loads(self.geometry.text())
                if isinstance(obj,dict) and obj.get('schema')=='annotation-reviewer.roi':
                    self.commit(obj)
                    return
            if op=='clear':
                shapes = []
            elif op in ('remove','apply'):
                if i<0:
                    return
                if shapes[i].get('locked') and not unlock:
                    raise ValueError('Unlock the shape first.')
                if op=='remove':
                    shapes.pop(i)
                else:
                    shapes[i] = obj
            elif op=='draw':
                shapes.extend(extra)
                i = len(shapes)-1
            opts = dict(input='mask' if self.mask.isChecked() else 'original',
                        filter=self.anchor.currentData(), max_per_include=self.maximum.value())
            if self.anchor.currentIndex() > 0 and self.anchor.currentData() != 'thorax':
                opts.update(filter='keypoint', keypoint=self.anchor.currentData())
            self.commit(dict(schema='annotation-reviewer.roi',version=1,
                video=dict(width=s.width,height=s.height),enabled=op=='draw' or (self.enabled.isChecked() and op!='clear'),
                shapes=shapes, apply=opts))
            self.shapes.setCurrentIndex(min(i,len(shapes)-1) if i>=0 else 0)
        except (KeyError,TypeError,ValueError,IndexError,OSError) as exc:
            self.hint.setText(str(exc))

    def import_file(self):
        video = self.w.session.video_path
        if not video or not Path(video).is_file():
            self.hint.setText(tr('Open a video first.'))
            return
        path,_ = QFileDialog.getOpenFileName(self,tr('Import ROI'),'','ROI (*.json *.sqlite)')
        if path:
            try:
                self.commit(load_roi(path, video))
            except (KeyError,TypeError,ValueError,IndexError,OSError,sqlite3.Error) as exc:
                self.hint.setText(tr(str(exc)))

    def export_file(self):
        self.refresh()
        if not self.config:
            return
        video = self.w.session.video_path
        path,_ = QFileDialog.getSaveFileName(self,tr('Export ROI'),str(Path(video).with_suffix('.roi.json')) if video else 'video.roi.json','ROI (*.roi.json)')
        if path:
            try:
                Path(path).write_text(json.dumps(self.config,ensure_ascii=False,indent=2),encoding='utf8')
            except OSError as exc:
                self.hint.setText(str(exc))

    def for_video(self,video):
        s = self.w.session
        if video and s.video_path and Path(s.video_path).resolve()==Path(video).resolve():
            self.refresh()
            if getattr(self, 'load_error', ''):
                raise ValueError(self.load_error)
            return copy.deepcopy(self.config)
        return self.lookup(video)

    def allows(self,x,y):
        self.refresh()
        return not getattr(self, 'load_error', '') and (not self.region or bool(self.region.group((x,y))))

    def showEvent(self,event):
        super().showEvent(event)
        self.refresh()
        self.refresh_anchors()

    def hideEvent(self,event):
        super().hideEvent(event)
        self.reset_path()

    def find_arenas(self):
        self.refresh()
        video = self.w.session.video_path
        if not video or not Path(video).is_file():
            self.hint.setText(tr('Open a video first.'))
            return
        self.dual.setEnabled(False)
        self.hint.setText(tr('Fitting upper and lower arenas from seven frames…'))
        pool = ThreadPoolExecutor(max_workers=1,thread_name_prefix='roi-fit')
        from ui.reviewer_workflows import job_start
        future = pool.submit(fit_arenas,video)
        self.pending = self.key,future,job_start(self.w,'roi_fit',future.cancel,video)
        pool.shutdown(wait=False)
        self.poll.start(100)

    def finish_arenas(self):
        from ui.reviewer_workflows import job_end
        key, future, job = self.pending
        if not future.done():
            return
        self.poll.stop()
        self.dual.setEnabled(True)
        self.refresh()
        if self.key!=key or self.w._closing or job.get('status')=='cancel_requested':
            job_end(self.w,job,'cancelled')
            self.hint.setText(tr('Cancelled'))
            return
        try:
            shapes = future.result()
        except Exception as exc:
            job_end(self.w,job,'failed',exc)
            self.hint.setText(tr(str(exc)))
            return
        for shape in shapes:
            shape.update(id=uuid4().hex[:8])
        self.modify('draw',shapes)
        job_end(self.w,job,'completed' if self.key!=key else 'failed')

    def find_circles(self):
        import cv2
        image = self.w.frame_cache.get(self.w.current_frame)
        if image is None:
            self.hint.setText(tr('Pause on a decoded frame first.'))
            return
        if image.shape[:2] != (self.w.session.height,self.w.session.width):
            self.hint.setText(tr('Circle fitting requires a full-resolution frame.'))
            return
        gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
        side = min(gray.shape)
        circles = cv2.HoughCircles(cv2.medianBlur(gray,5),cv2.HOUGH_GRADIENT,1.5,max(8,side*.6),
                                   param1=100,param2=65,minRadius=max(2,int(side*.22)),maxRadius=int(side*.49))
        if circles is None:
            self.hint.setText(tr('No circle found. Draw a region manually.'))
            return
        self.modify('draw',[dict(type='circle',center=[float(x),float(y)],radius=float(r),
                            op='exclude' if self.exclude.isChecked() else 'include',id=uuid4().hex[:8])
                            for x,y,r in circles[0,:2]])

    def finish_drawing(self, shape, modifiers):
        self.reset_path()
        if self.snap.isChecked() and not modifiers & Qt.AltModifier:
            from core.roi_snap import snap_candidates
            image = self.w.frame_cache.get(self.w.current_frame)
            if image is None or image.shape[:2] != (self.w.session.height, self.w.session.width):
                self.hint.setText(tr('Pause on a full-resolution frame, or hold Alt when drawing.'))
                return
            try:
                fits = snap_candidates(image, shape)
            except ValueError as exc:
                self.hint.setText(tr(str(exc)))
                return
            if fits:
                self.drafts = [*fits, shape]
                self.draft_index = -1
                self.cycle_shape()
                self.hint.hide()
                for control in (self.candidate, self.cycle, self.use, self.discard):
                    control.show()
                self.w.canvas.setFocus()
                return
            self.modify('draw', [shape])
            self.hint.setText(tr('No nearby edge found. Kept your drawing.'))
            return
        self.modify('draw', [shape])

    def cycle_shape(self):
        if not self.drafts:
            return
        self.draft_index = (self.draft_index + 1) % len(self.drafts)
        self.candidate.setText(tr('Hand-drawn') if self.draft_index == len(self.drafts)-1 else
                               tr('Edge {n}', n=self.draft_index+1))
        self.w.canvas.update()

    def use_shape(self):
        self.refresh()
        if self.drafts:
            self.modify('draw', [self.drafts[self.draft_index]])

    def eventFilter(self,obj,event):
        if obj is not self.w.canvas or not self.draw.isChecked() or not self.active():
            return False
        t = event.type()
        if self.drafts:
            if t in (QEvent.KeyPress, QEvent.ShortcutOverride):
                action = {Qt.Key_Escape: self.reset_path, Qt.Key_Tab: self.cycle_shape,
                          Qt.Key_Enter: self.use_shape, Qt.Key_Return: self.use_shape}.get(event.key())
                if action:
                    event.accept()
                    if t == QEvent.KeyPress:
                        action()
                    return True
            return t in (QEvent.MouseButtonPress, QEvent.MouseMove, QEvent.MouseButtonRelease)
        if t==QEvent.KeyPress and event.key()==Qt.Key_Escape:
            self.draw.setChecked(False)
            return True
        if t not in (QEvent.MouseButtonPress,QEvent.MouseMove,QEvent.MouseButtonRelease):
            return False
        try:
            pt = obj.widget_to_source_float(event.position())
        except ValueError:
            if t==QEvent.MouseButtonRelease:
                self.reset_path()
            return True
        kind = self.kind.currentData()
        if t==QEvent.MouseButtonPress and event.button()==Qt.LeftButton:
            if kind!='polygon':
                self.path = []
            self.path.append(pt)
        elif self.path and kind!='polygon' and t==QEvent.MouseMove:
            self.path.append(pt)
        elif self.path and ((kind=='polygon' and t==QEvent.MouseButtonPress and event.button()==Qt.RightButton)
                            or (kind!='polygon' and t==QEvent.MouseButtonRelease and event.button()==Qt.LeftButton)):
            if kind!='polygon':
                self.path.append(pt)
            shape = draw_shape(kind,self.path,self.rotation.value(),self.inner.value())
            shape.update(op='exclude' if self.exclude.isChecked() else 'include',id=uuid4().hex[:8])
            self.finish_drawing(shape, event.modifiers())
        obj.update()
        return True

    def paint(self,painter):
        if not self.active():
            return
        canvas = self.w.canvas
        def polygon(pts):
            line = QPolygonF([pixel(canvas,x,y) for x,y in pts])
            path = QPainterPath()
            path.addPolygon(line)
            path.closeSubpath()
            return path
        s = self.w.session
        full = polygon([(0,0),(s.width,0),(s.width,s.height),(0,s.height)])
        include,exclude = QPainterPath(),QPainterPath()
        for shape in (self.config or {}).get('shapes',[]):
            if not shape.get('enabled',True):
                continue
            area = polygon(outline(shape))
            if shape['type']=='ring':
                area = area.subtracted(polygon(outline(dict(shape,type='circle',radius=shape['inner_radius']))))
            if shape['op']=='exclude':
                exclude = exclude.united(area)
            else:
                include = include.united(area)
        if self.region:
            shade = full.subtracted((full if include.isEmpty() else include).subtracted(exclude))
            painter.fillPath(shade,QColor(55,55,55,round(255 * self.opacity / 100)))
        for area,color in [(include,'#13e2ac'),(exclude,'#ff5656')]:
            painter.setPen(QPen(QColor(color),2))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(area)
        if self.drafts:
            shape = self.drafts[self.draft_index]
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor('#ffe056'), 2, Qt.DashLine))
            painter.drawPath(polygon(outline(shape)))
            if shape['type'] == 'ring':
                painter.drawPath(polygon(outline(dict(shape, type='circle', radius=shape['inner_radius']))))
        if self.path:
            painter.setPen(QPen(QColor('#ffe056'),2,Qt.DashLine))
            kind = self.kind.currentData()
            if kind in ('freehand','polygon') or len(self.path)<2:
                painter.drawPolyline(QPolygonF([pixel(canvas,*p) for p in self.path]))
            else:
                shape = draw_shape(kind,self.path,self.rotation.value(),self.inner.value())
                try:
                    painter.drawPath(polygon(outline(shape)))
                    if kind=='ring':
                        painter.drawPath(polygon(outline(dict(shape,type='circle',radius=shape['inner_radius']))))
                except ValueError:
                    pass  # Zero area until the pointer moves.
