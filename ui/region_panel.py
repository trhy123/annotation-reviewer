"""Calibrate > ROI. Only automatic candidates use this region."""
from threading import Event
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import math
import sqlite3
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QSettings, QSignalBlocker, QTimer
from PySide6.QtGui import QColor, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QSizePolicy, QSpinBox, QWidget

from app.i18n import bind_text, tr
from ui.roi_search import MaskDialog, SearchDialog, search_preferences
from ui.roi_shape import ShapeDialog, shape_summary
from core.inference_roi import Region, find_shapes, load_roi, outline, scaled_shape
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
        self.enabled = QCheckBox(tr('Enable'))
        self.display = QCheckBox(tr('Show'))
        self.display.setTristate(True)
        self.display.setToolTip(tr('Off: ROI tab only. Partial: outlines. Checked: outlines and shading.'))
        self.display.setCheckState(Qt.CheckState(window.settings.value('roi/display', 2, type=int)))
        self.display.stateChanged.connect(self.display_changed)
        self.mask = QCheckBox(tr('Mask input'))
        self.mask.setToolTip(tr('Mask model input outside the ROI. Changing this requires new inference.'))
        self.enabled.setToolTip(tr('Filter automatic inference and tracking. Manual edits are unrestricted.'))
        self.anchor = QComboBox()
        self.anchor.add_translated_item(tr('Box center'),'candidate_center')
        self.anchor.add_translated_item(tr('Fit box'), 'fit_box')
        self.anchor.setToolTip(tr('Fit box: keep centers inside and shrink crossing boxes. Missing, occluded or low-confidence points (<0.5) use the box center.'))
        self.maximum = QSpinBox()
        self.maximum.setRange(1,10000)
        self.legacy_limit = None
        self.maximum.setToolTip(tr('Total detections per frame. Give each included region priority for one detection.'))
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
        self.inner.setValue(window.settings.value('roi/inner', 65, type=int))
        self.inner.valueChanged.connect(lambda n: window.settings.setValue('roi/inner', n))
        self.inner.setPrefix(tr('Inner '))
        bind_text(self.maximum, 'prefix', tr('Max '), 'setPrefix', 'prefix')
        bind_text(self.inner, 'prefix', tr('Inner '), 'setPrefix', 'prefix')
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
        self.fit = CompactTextButton(tr('Find'))
        self.count = QSpinBox()
        self.count.setRange(1, 999)
        self.scale_percent = QSpinBox()
        self.scale_percent.setRange(1, 500)
        self.scale_percent.setSuffix('%')
        self.scale_percent.setValue(window.settings.value('roi/scale_percent', 100, type=int))
        self.scale_percent.valueChanged.connect(lambda n: window.settings.setValue('roi/scale_percent', n))
        self.scale_percent.setToolTip(tr('Scale new search results about their centers. 100% keeps the detected size.'))
        self.count.setValue(window.settings.value('roi/count', 1, type=int))
        self.maximum.setMinimum(self.count.value())
        self.count.valueChanged.connect(self.count_changed)
        self.kind.setCurrentIndex(max(0, self.kind.findData(window.settings.value('roi/kind', 'rectangle'))))
        self.kind.currentIndexChanged.connect(lambda: window.settings.setValue('roi/kind', self.kind.currentData()))
        self.hint = QLabel(tr('Circle: drag from center. Polygon: click vertices, right-click to finish.'))
        self.hint.setWordWrap(True)
        self.hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.settings_btn = CompactTextButton(tr('Search settings'))
        self.settings_btn.clicked.connect(self.open_search)
        def group(row, column, *widgets, span=1):
            layout = QHBoxLayout()
            for i,widget in enumerate(widgets):
                if isinstance(widget,QLabel) and i:
                    widget.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                layout.addWidget(widget, int(isinstance(widget,(QComboBox,QSpinBox)) and
                                              widget not in (self.rotation,self.inner)))
            grid.addLayout(layout, row, column, 1, span)

        self.mask_btn = CompactTextButton(tr('Mask settings'))
        self.mask_btn.clicked.connect(self.open_mask)
        self.mask_options = self.default_mask()
        group(0, 0, self.enabled, self.display, QLabel(tr('Filter:')), span=2)
        grid.addWidget(self.anchor, 0, 2)
        grid.addWidget(self.maximum, 0, 3)
        group(1, 0, QLabel(tr('Shape:')), self.kind, self.rotation, span=2)
        group(1, 2, self.snap, self.exclude)
        grid.addWidget(self.draw, 1, 3)
        group(2, 0, QLabel(tr('Count:')), self.count, QLabel(tr('Scale:')), self.scale_percent, span=2)
        grid.addWidget(self.fit, 2, 2)
        grid.addWidget(self.settings_btn, 2, 3)
        group(3, 0, QLabel(tr('Region:')), self.shapes, self.inner, span=2)
        grid.addWidget(self.copy_shape, 3, 2)
        grid.addWidget(self.remove, 3, 3)
        grid.addWidget(self.geometry, 4, 0, 1, 2)
        grid.addWidget(self.apply, 4, 2)
        grid.addWidget(self.clear, 4, 3)
        grid.addWidget(self.mask, 5, 0)
        grid.addWidget(self.mask_btn, 5, 1)
        self.hint.setWordWrap(False)
        grid.addWidget(self.hint, 6, 0, 1, 4)
        grid.addWidget(self.load, 5, 2)
        grid.addWidget(self.save, 5, 3)
        self.slot = QComboBox()
        self.slot.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.slot.setToolTip(tr('Choose the numbered shape to replace, then cycle candidates.'))
        self.slot.currentIndexChanged.connect(lambda: self.w.canvas.update())
        grid.addWidget(self.slot, 5, 0)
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
        self.fit.clicked.connect(self.find_regions)
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.finish_regions)
        self.enabled.toggled.connect(self.options)
        self.mask.toggled.connect(self.options)
        self.maximum.valueChanged.connect(self.limit_changed)
        self.anchor.currentIndexChanged.connect(self.options)
        self.draw.toggled.connect(self.reset_path)
        self.kind.currentIndexChanged.connect(self.reset_path)
        self.exclude.toggled.connect(self.reset_path)
        self.rotation.valueChanged.connect(self.reset_path)
        self.count.valueChanged.connect(self.reset_path)
        self.scale_percent.valueChanged.connect(self.rescale)
        self.inner.valueChanged.connect(self.reset_path)
        self.rotation.setToolTip(tr('Rotation in degrees'))
        self.inner.setToolTip(tr('Inner radius as a percentage of the outer radius'))
        self.reset_path()
        self.apply.clicked.connect(self.edit_shape)
        self.remove.clicked.connect(lambda: self.modify('remove'))
        self.clear.clicked.connect(lambda: self.modify('clear'))
        self.load.clicked.connect(self.import_file)
        self.save.clicked.connect(self.export_file)
        self.describe()
        window.canvas.installEventFilter(self)

    def display_changed(self, state):
        self.w.settings.setValue('roi/display', state)
        self.refresh()
        self.w.canvas.update()

    def active(self):
        return self.isVisible() and self.w.calibrate_tab_widget.currentWidget() is self

    def rescale(self):
        if self.selected_candidates:
            self.drafts = [scaled_shape(s,self.scale_percent.value()) for s in self.originals]
            self.w.canvas.update()

    def reset_path(self,*_):
        self.mask.show()
        self.mask_btn.show()
        self.path = []
        self.drafts = []
        self.selected_candidates = []
        self.slot.hide()
        self.load.show()
        self.save.show()
        self.hint.show()
        for control in (self.candidate, self.cycle, self.use, self.discard):
            control.hide()
        kind = self.kind.currentData()
        self.rotation.setEnabled(kind in ('rotated_rectangle', 'ellipse'))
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
        self.preview_region = region
        self._mask_cache = None
        self.region = region if value and value.get('enabled') else None
        opts = (value or {}).get('apply',{})
        self.loading = True
        try:
            self.enabled.setChecked(bool(self.region))
            self.mask_options = dict(fill=region.fill,feather=region.feather) if region and region.mask_input else self.default_mask()
            self.mask.setChecked(opts.get('input')=='mask')
            self.legacy_limit = opts.get('max_per_include') if 'max_total' not in opts else None
            n = sum(s.get('enabled',True) and s['op']=='include' for s in (value or {}).get('shapes',[]))
            self.maximum.setValue(int(opts.get('max_total') or (self.legacy_limit or 0)*n or self.count.value()))
            self.refresh_anchors()
            self.shapes.clear()
            for item in (value or {}).get('shapes',[]):
                idx = self.shapes.count()
                title = tr('{number} · {kind}', number=idx+1, kind=tr(item['type'].replace('_', ' ').title()))
                self.shapes.add_translated_item(title, idx+1)
                self.shapes.setItemData(idx, item.get('name') or item.get('id', ''), Qt.ToolTipRole)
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
            while self.anchor.count() > 2:
                self.anchor.removeItem(2)
            index = 1 if opts.get('filter') == 'fit_box' else 0
            for key, label in choices.items():
                if role == key:
                    index = self.anchor.count()
                title = tr('{point} or center', point=label)
                self.anchor.add_translated_item(title, key)
            self.anchor.setCurrentIndex(index)

    def describe(self,*_):
        i = self.shapes.currentIndex()
        shapes = (self.config or {}).get('shapes',[])
        shape = shapes[i] if 0 <= i < len(shapes) else None
        if shape:
            with QSignalBlocker(self.kind):
                self.kind.setCurrentIndex(self.kind.findData(shape['type']))
            with QSignalBlocker(self.rotation):
                self.rotation.setValue(round(shape.get('angle',0)))
            if shape['type']=='ring':
                with QSignalBlocker(self.inner):
                    self.inner.setValue(round(100*shape['inner_radius']/shape['radius']))
            self.reset_path()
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

    def count_changed(self,n):
        self.w.settings.setValue('roi/count',n)
        with QSignalBlocker(self.maximum):
            self.maximum.setMinimum(n)
            self.maximum.setValue(n)
        self.limit_changed()

    def limit_changed(self,*_):
        if getattr(self,'loading',False):
            return
        self.legacy_limit = None
        if self.config:
            self.options()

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
            opts = self.apply_options()
            if self.legacy_limit is not None and op=='options':
                opts.pop('max_total')
                opts['max_per_include'] = self.legacy_limit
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

    def allows(self,x,y,frame=None):
        self.refresh()
        return not getattr(self, 'load_error', '') and (not self.region or bool(self.region.at(frame or self.w.current_frame).group((x,y))))

    def showEvent(self,event):
        super().showEvent(event)
        self.refresh()
        self.refresh_anchors()

    def hideEvent(self,event):
        super().hideEvent(event)
        self.reset_path()

    def default_mask(self):
        return dict(fill=self.w.settings.value('roi/mask_fill','black'),
                    feather=self.w.settings.value('roi/mask_feather',0,type=int))

    def open_mask(self):
        self.mask_dialog = MaskDialog(self)
        self.mask_dialog.open()

    def apply_options(self):
        opts = dict(input='mask' if self.mask.isChecked() else 'original',
                    filter=self.anchor.currentData(), max_total=self.maximum.value())
        if self.mask.isChecked():
            opts['mask'] = dict(self.mask_options)
        if self.anchor.currentIndex() >= 2:
            opts.update(filter='keypoint', keypoint=self.anchor.currentData())
        return opts

    def open_search(self):
        self.search_dialog = SearchDialog(self)
        self.search_dialog.open()

    def search_options(self):
        options = search_preferences(self.w.settings)
        if options['priority']=='nearest' and self.config:
            size = self.config['video']
            options['references'] = [(outline(s).mean(axis=0)/[size['width'],size['height']]).tolist()
                                     for s in self.config['shapes'] if s['type']==self.kind.currentData()
                                     and s.get('enabled',True) and s['op']=='include']
        return dict(kind=self.kind.currentData(), count=self.count.value(), inner=self.inner.value(),
                    scale_percent=self.scale_percent.value(), **options)

    def find_regions(self):
        self.refresh()
        video = self.w.session.video_path
        if not video or not Path(video).is_file():
            self.hint.setText(tr('Open a video first.'))
            return
        self.draw.setChecked(False)
        self.reset_path()
        self.fit.setEnabled(False)
        self.hint.setText(tr('Finding shapes…'))
        pool = ThreadPoolExecutor(max_workers=1,thread_name_prefix='roi-fit')
        from ui.reviewer_workflows import job_start
        self.search_count = self.count.value()
        options = dict(self.search_options(),scale_percent=100)
        self.motion_interval = None
        if options['motion'] and (self.w.session.total_frames or 0)>1:
            self.motion_interval = options['interval']
        self.following = False
        self.stop_search = Event()
        future = pool.submit(find_shapes, video, candidates=True, cancel=self.stop_search.is_set, **options)
        self.search_op = 'exclude' if self.exclude.isChecked() else 'include'
        self.pending = self.key,future,job_start(self.w,'roi_fit',self.stop_search.set,video)
        pool.shutdown(wait=False)
        self.poll.start(100)

    def finish_regions(self):
        from ui.reviewer_workflows import job_end
        key, future, job = self.pending
        if not future.done():
            return
        self.poll.stop()
        self.fit.setEnabled(True)
        self.refresh()
        if self.key!=key or self.w._closing or self.stop_search.is_set() or job.get('status')=='cancel_requested':
            job_end(self.w,job,'cancelled')
            self.hint.setText(tr('Cancelled'))
            return
        try:
            shapes = future.result()
        except Exception as exc:
            job_end(self.w,job,'failed',exc)
            self.hint.setText(tr(str(exc)))
            return
        if self.following:
            self.modify('draw',shapes)
            job_end(self.w,job,'completed')
            return
        for shape in shapes:
            shape.update(id=uuid4().hex[:8], op=self.search_op)
        self.originals = shapes
        self.selected_candidates = list(range(self.search_count))
        self.rescale()
        self.slot.clear()
        for i in self.selected_candidates:
            self.slot.addItem(f'{i+1} · {i+1}/{len(shapes)}')
        self.slot.show()
        self.cycle.setEnabled(len(shapes)>1)
        self.show_drafts()
        job_end(self.w,job,'completed')

    def show_drafts(self):
        self.hint.setText(tr('Circle: drag from center. Polygon: click vertices, right-click to finish.'))
        self.mask.hide()
        self.mask_btn.hide()
        self.hint.hide()
        self.load.hide()
        self.save.hide()
        self.candidate.setVisible(not self.selected_candidates)
        for control in (self.cycle, self.use, self.discard):
            control.show()
        self.w.canvas.setFocus()
        self.w.canvas.update()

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
                self.cycle.setEnabled(True)
                self.show_drafts()
                return
            self.modify('draw', [shape])
            self.hint.setText(tr('No nearby edge found. Kept your drawing.'))
            return
        self.modify('draw', [shape])

    def cycle_shape(self):
        if not self.drafts:
            return
        if self.selected_candidates:
            slot = self.slot.currentIndex()
            i = (self.selected_candidates[slot]+1)%len(self.drafts)
            if i in self.selected_candidates:
                other = self.selected_candidates.index(i)
                self.selected_candidates[other] = self.selected_candidates[slot]
                self.slot.setItemText(other, f'{other+1} · {self.selected_candidates[other]+1}/{len(self.drafts)}')
            self.selected_candidates[slot] = i
            self.slot.setItemText(slot, f'{slot+1} · {i+1}/{len(self.drafts)}')
            self.w.canvas.update()
            return
        self.draft_index = (self.draft_index + 1) % len(self.drafts)
        self.candidate.setText(tr('Hand-drawn') if self.draft_index == len(self.drafts)-1 else
                               tr('Edge {n}', n=self.draft_index+1))
        self.w.canvas.update()

    def use_shape(self):
        self.refresh()
        if self.drafts:
            indices = self.selected_candidates or [self.draft_index]
            shapes = [self.drafts[i] for i in indices]
            if not self.selected_candidates or self.motion_interval is None:
                self.modify('draw', shapes)
                return
            from core.roi_motion import follow
            from ui.reviewer_workflows import job_start
            video = self.w.session.video_path
            raw = [self.originals[i] for i in indices]
            interval,scale = self.motion_interval,self.scale_percent.value()
            self.stop_search = Event()
            def track():
                follow(video,raw,interval,cancel=self.stop_search.is_set)
                return [scaled_shape(s,scale) for s in raw]
            self.reset_path()
            self.following = True
            self.fit.setEnabled(False)
            self.hint.setText(tr('Following ROI boundaries…'))
            pool = ThreadPoolExecutor(max_workers=1,thread_name_prefix='roi-track')
            future = pool.submit(track)
            self.pending = self.key,future,job_start(self.w,'roi_fit',self.stop_search.set,video)
            pool.shutdown(wait=False)
            self.poll.start(100)

    def eventFilter(self,obj,event):
        if obj is not self.w.canvas or not (self.draw.isChecked() or self.drafts) or not self.active():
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

    def export_options(self):
        from copy import deepcopy
        state = self.display.checkState()
        if state==Qt.Unchecked or not (self.config or {}).get('shapes'):
            return None
        return dict(config=deepcopy(self.config), shade=state==Qt.Checked,
                    mask=self.mask.isChecked(), opacity=self.opacity)

    def paint_mask(self,painter):
        """Draw the model's input fill before any annotation overlays."""
        if not self.mask.isChecked() or not (self.active() or self.display.checkState()==Qt.Checked):
            return
        region = getattr(self,'preview_region',None)
        if not region or not self.config['shapes']:
            return
        from PySide6.QtGui import QImage,QTransform
        import numpy as np
        canvas = self.w.canvas
        frame = self.w.current_frame
        source = self.w.frame_cache.get(frame) if region.fill=='mean' else None
        key = (frame if region.dynamic or region.fill=='mean' else 0,id(source))
        h,w = region.height,region.width
        if not self._mask_cache or self._mask_cache[0]!=key:
            r = region.at(frame)
            if r.fill=='mean' and (source is None or source.shape[:2]!=(h,w)):
                # The native player may not expose decoded pixels during playback.
                return
            mask = r.allowed.view(np.uint8)
            color,alpha = r.mask_layer(source,mask)
            overlay = np.empty((h,w,4),np.uint8)
            overlay[:,:,:3] = np.broadcast_to(color,(3,))[::-1]
            overlay[:,:,3] = 255*(1-mask) if alpha is None else np.rint(255*alpha[:,:,0])
            self._mask_cache = key,QImage(overlay.data,w,h,overlay.strides[0],QImage.Format_RGBA8888).copy()
        origin = pixel(canvas,0,0)
        u,v = (pixel(canvas,w,0)-origin)/w,(pixel(canvas,0,h)-origin)/h
        painter.save()
        painter.setTransform(QTransform(u.x(),u.y(),v.x(),v.y(),origin.x(),origin.y()),True)
        painter.drawImage(QPointF(),self._mask_cache[1])
        painter.restore()

    def paint(self,painter):
        state = self.display.checkState()
        editing = self.active()
        if not editing and state == Qt.Unchecked:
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
        outlines = []
        for number, shape in enumerate((self.config or {}).get('shapes',[]), 1):
            if not shape.get('enabled',True):
                continue
            if shape.get('motion'):
                from core.roi_motion import shape_at
                shape = shape_at(shape,self.w.current_frame)
            area = polygon(outline(shape))
            if shape['type']=='ring':
                area = area.subtracted(polygon(outline(dict(shape,type='circle',radius=shape['inner_radius']))))
            outlines.append((number, area, shape['op']))
            if shape['op']=='exclude':
                exclude = exclude.united(area)
            else:
                include = include.united(area)
        if outlines and not self.mask.isChecked() and state == Qt.Checked:
            shade = full.subtracted((full if include.isEmpty() else include).subtracted(exclude))
            painter.fillPath(shade,QColor(55,55,55,round(255 * self.opacity / 100)))
        for number, area, op in outlines:
            color = QColor('#ff5656' if op=='exclude' else '#13e2ac')
            painter.setPen(QPen(color,2))
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(area)
            pt = area.pointAtPercent(0)
            size = painter.fontMetrics().horizontalAdvance(str(number)) + 8
            badge = QRectF(pt.x()-size/2, pt.y()-10, size, 20)
            badge.moveLeft(max(0, min(canvas.width()-size, badge.left())))
            badge.moveTop(max(0, min(canvas.height()-20, badge.top())))
            painter.fillRect(badge, QColor(0,0,0,190))
            painter.drawText(badge, Qt.AlignCenter, str(number))
        if not editing:
            return
        if self.drafts:
            for slot, index in enumerate(self.selected_candidates or [self.draft_index]):
                shape = self.drafts[index]
                active = not self.selected_candidates or slot == self.slot.currentIndex()
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(QColor('#ffe056' if active else '#6bdcff'), 2, Qt.DashLine))
                path = polygon(outline(shape))
                painter.drawPath(path)
                if self.selected_candidates:
                    painter.drawText(path.boundingRect(), Qt.AlignCenter, str(slot+1))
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
