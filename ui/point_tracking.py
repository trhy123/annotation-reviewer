"""Point modes share the Tracking ID, worker, preview and edit transaction."""
from copy import deepcopy
import math
import time

from PySide6.QtCore import Qt, QEvent
from PySide6.QtWidgets import (QHeaderView, QHBoxLayout, QSizePolicy,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from app.i18n import tr
from core.pose import decode, make_pose, point
from core.reviewer_core import safe_int
from rendering.pose_overlay import draw_pose
from tracking.pose_tracking import apply_points, stored_pose, stored_row, moved_pose
from tracking.tracking_models import centered_box
from ui.region_panel import pixel
from ui.widgets import CompactTextButton, QCheckBox, QComboBox, QLabel, QLineEdit, SimpleIntEdit


class PointTracking:
    def __init__(self, ctrl):
        self.point_layout = False
        self.c, self.w, self.p = ctrl, ctrl.window, ctrl.panel
        p = self.p
        common = p.layout().itemAt(0).layout()
        self.box_controls = [common.itemAtPosition(1,i).widget() for i in (2,3,4)]
        p.box_mode.addItems(['One point', 'Multiple points', 'Pts + auto box', 'Reuse pts + box'])
        p.point_name, p.point_method = QComboBox(), QComboBox()
        self.assist_label = common.itemAtPosition(0,6).widget()
        p.point_method.addItems(['Linked','Separate','Model'])
        p.point_name.setProperty('translateChoices',False)
        p.point_set = CompactTextButton(tr('Nodes'))
        p.point_set.setCheckable(True)
        p.point_set.setToolTip(tr('Choose points to track and points for the automatic box separately.'))
        for widget in (p.point_name, p.point_method, p.point_set):
            widget.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
            widget.setMinimumWidth(0)
            widget.hide()
        p.point_method.setMinimumWidth(76)
        common.addWidget(p.point_method,0,7)
        common.addWidget(p.point_name,1,2,1,2)
        common.addWidget(p.point_set,1,4)
        self.drawer = QWidget()
        column = QVBoxLayout(self.drawer)
        column.setContentsMargins(0,0,0,0)
        column.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(3)
        p.point_names = QLineEdit()
        p.point_names.setPlaceholderText(tr('Names separated by commas'))
        p.point_names.setToolTip(tr('Enter stable names in marking order, separated by commas.'))
        p.set_names = CompactTextButton(tr('Apply'))
        p.point_pad = SimpleIntEdit()
        p.point_pad.setRange(0,200)
        p.point_pad.setFixedWidth(38)
        p.point_pad.setValue(25)
        p.point_pad.setToolTip(tr('Add this fraction of the longest span on each side. Select box points below.'))
        p.point_strict = QCheckBox(tr('Pause on loss'))
        padding_label = QLabel(tr('Padding %:'))
        padding_label.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        for widget in (QLabel(tr('Nodes:')),p.point_names,p.set_names,padding_label,p.point_pad,p.point_strict):
            top.addWidget(widget)
        column.addLayout(top)
        table = p.point_table = QTableWidget(0,5)
        table.verticalHeader().hide()
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        for i,width in enumerate((58,140,98,111,55)):
            table.setColumnWidth(i,width)
        table.horizontalHeader().setSectionResizeMode(1,QHeaderView.Stretch)
        table.cellClicked.connect(self.select_cell)
        column.addWidget(table)
        footer = QHBoxLayout()
        footer.setSpacing(3)
        column.addLayout(footer)
        for key,text,callback in [('copy_before','Copy previous',lambda:self.copy(-1)),
                                  ('copy_after','Copy next',lambda:self.copy(1)),
                                  ('point_missing','Missing',lambda:self.mark(state='missing')),
                                  ('point_occluded','Occluded',lambda:self.mark(state='occluded')),
                                  ('point_lock','Lock / unlock',self.lock)]:
            button = CompactTextButton(tr(text))
            button.clicked.connect(callback)
            setattr(p,key,button)
            footer.addWidget(button)
        self.drawer.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Ignored)
        p.layout().addWidget(self.drawer)
        self.drawer.hide()
        self.schema = {}
        self.drag = None
        self.clicked_point = None
        self.engines = {}
        self.context = None
        self.pending = {}
        p.track_id.textChanged.connect(self.id_changed)
        p.point_set.toggled.connect(self.toggle)
        p.set_names.clicked.connect(self.set_names)
        p.point_names.returnPressed.connect(self.set_names)
        p.box_mode.currentIndexChanged.connect(self.mode_changed)
        p.point_name.currentIndexChanged.connect(self.selected)
        p.point_method.currentIndexChanged.connect(self.method_changed)
        self.w.command_mode_tabs.currentChanged.connect(self.leave)

    @property
    def mode(self):
        return self.p.box_mode.currentIndex() if self.c.camera_anchor is None else 0

    @property
    def active(self):
        return self.mode >= 2 and self.c.curve_preview is None and (
            self.c.buffer is not None and self.c.buffer.mode in ('Manual','Auto')
            or self.w.command_mode_tabs.currentWidget() is self.p)

    @property
    def key(self):
        return self.p.point_name.currentData()

    def id_changed(self):
        if self.mode>=2 and not self.c.buffer and self.p.isVisible():
            self.refresh_schema()
            if self.drawer.isVisible():
                self.refresh_table()

    def leave(self,*_):
        self.p.point_set.setChecked(False)
        self.drag = self.clicked_point = None
        if self.w.command_mode_tabs.currentWidget() is self.p and self.mode>=2:
            self.refresh_schema()

    def mode_changed(self,*_):
        self.point_layout = enabled = self.mode>=2
        self.p.point_set.setChecked(False)
        for widget in self.box_controls+[self.p.assist]:
            widget.setVisible(not enabled)
        for widget in (self.p.point_name,self.p.point_set,self.p.point_method):
            widget.setVisible(enabled)
        self.assist_label.setText(tr('Method:' if enabled else 'Assist:'))
        if enabled:
            self.p.box_mode.setToolTip(tr('Auto box uses at least two visible checked points. Reuse moves the previous points and box by the selected point.'))
        else:
            from ui.help_text import TRACKING_HELP
            self.p.box_mode.setToolTip(tr(TRACKING_HELP['box_mode']))
        self.p.box_mode.setMinimumWidth(126 if enabled else 0)
        self.p.class_name.setMinimumWidth(97 if enabled else 0)
        self.p.point_pad.setEnabled(self.mode==4)
        self.engines.clear()
        if enabled:
            self.refresh_schema()
            self.c.status(tr('Alt+click to mark. Nodes selects tracked points and automatic box points.'))
        else:
            self.c.status(tr('Select a box to reuse its ID/size, or enter an ID. Alt+click adds points.'))
        self.update_controls()

    def update_controls(self):
        p,c = self.p,self.c
        p.box_mode.setEnabled(c.camera_anchor is None and not c.running and not c.busy
                              and not (c.buffer and c.buffer.mode=='Curve'))
        # Allow changes within a session without mixing the box engine with the point engines.
        model=p.box_mode.model()
        for i in range(p.box_mode.count()):
            item=model.item(i)
            enabled=not c.buffer or (i>=2)==(self.mode>=2)
            if item.isEnabled()!=enabled:
                item.setEnabled(enabled)
        if self.point_layout != (self.mode>=2):
            self.mode_changed()
            return
        p.point_method.setEnabled(not (c.busy or c.running))
        p.point_name.setEnabled(not (c.busy or c.running))
        p.point_set.setEnabled(not c.busy or c.running)
        if self.mode>=2:
            p.auto_start.setChecked(c.running)
            p.auto_start.setText(tr('Pause' if c.running else 'Resume' if c.auto_paused else 'Start'))
        p.keyframe.setEnabled(self.mode<2 or (not c.running and not c.busy and p.point_method.currentIndex()!=2))

    def method_changed(self):
        self.engines.clear()
        if self.mode>=2 and self.p.point_method.currentIndex()!=2:
            self.c.yolo.stop_then()
        self.update_controls()

    def selected(self):
        for button in (self.p.point_lock,self.p.point_missing,self.p.point_occluded):
            button.setEnabled(bool(self.key))
        if not self.key:
            self.p.point_table.clearSelection()
            self.clicked_point = None
        elif self.drawer.isVisible():
            self.p.point_table.selectRow(self.p.point_name.currentIndex())
        self.w.canvas.update()

    def select_cell(self,row,col):
        self.p.point_name.setCurrentIndex(row)

    def toggle(self,show):
        if show:
            if self.c.running:
                self.c.pause()
            self.refresh_schema()
            self.refresh_table()
        self.p.point_set.setText(tr('Back') if show else tr('Nodes'))
        self.p.subtabs.setVisible(not show)
        self.drawer.setVisible(show)

    def refresh_schema(self):
        session=self.w.session
        ctx=(id(session),str(session.video_path),str(session.annotation_path),self.p.track_id.text())
        if self.context==ctx and self.schema:
            return
        if self.c.buffer:
            return
        changed_video=self.context and self.context[1]!=ctx[1]
        self.context=ctx
        rows=session.frame_rows(self.w.current_frame,drawable_only=True) if 'pose_json' in session.working_df else ()
        for row in (rows.to_dict('records') if len(rows) else ()):
            if row['track_id']==safe_int(self.p.track_id.text(),None) and (pose:=decode(row.get('pose_json'))):
                self.define(list(pose['nodes']),pose['edges'])
                return
        names=self.w.pose_panel.project_names()
        if not names:
            names=(getattr(self.w.inference_ui,'model_info',None) or {}).get('pose_names',{})
        if names:
            self.define(next(iter(names.values())))
        elif changed_video or not self.schema:
            self.define(['point'])

    def model_ready(self,names):
        if (self.mode>=2 and not self.c.buffer and list(self.schema.get('nodes',{}))==['point']
                and self.p.point_names.text()=='point' and not self.w.pose_panel.project_names()):
            self.define(next(iter(names.values())))
            if self.drawer.isVisible():
                self.refresh_table()

    def set_names(self):
        names=[k.strip() for k in self.p.point_names.text().replace('，',',').split(',')]
        if not all(names) or len(names)!=len(set(names)):
            self.c.status(tr('Enter unique, non-empty point names.'))
            return
        self.define(names)
        self.refresh_table()

    def define(self,names,edges=None):
        self.schema=make_pose([[math.nan,math.nan]]*len(names),names,'unset',edges)
        self.schema['edges']=self.w.pose_panel.links_for(self.schema)[0]
        p=self.p
        p.point_names.setText(', '.join(names))
        p.point_table.setRowCount(len(names))
        p.point_name.clear()
        labels=self.w.pose_panel.labels(self.schema)
        for i,k in enumerate(names):
            p.point_name.addItem(labels[k],k)
            p.point_table.setRowHeight(i,22)
            for j in (0,2):
                item=QTableWidgetItem()
                item.setFlags(Qt.ItemIsUserCheckable|Qt.ItemIsSelectable|Qt.ItemIsEnabled)
                item.setCheckState(Qt.Checked)
                p.point_table.setItem(i,j,item)
            p.point_table.setItem(i,1,QTableWidgetItem(labels[k]))
        self.engines.clear()

    def current(self):
        if self.c.buffer:
            return stored_pose(self.c.buffer,self.w.current_frame) or deepcopy(self.pending.get(self.w.current_frame,self.schema))
        rows=self.w.session.frame_rows(self.w.current_frame,drawable_only=True)
        if 'pose_json' in rows:
            for row in rows.to_dict('records'):
                if row['track_id']==safe_int(self.p.track_id.text(),None):
                    return decode(row.get('pose_json')) or deepcopy(self.schema)
        return deepcopy(self.schema)

    def refresh_table(self):
        p=self.p
        table=p.point_table
        table.setHorizontalHeaderLabels([tr('Track'),tr('Point name'),tr('Use for box'),tr('State'),tr('Locked')])
        table.horizontalHeaderItem(2).setToolTip(tr('The box fits the checked visible points. At least two points are required.'))
        table.setColumnHidden(2,self.mode!=4)
        p.set_names.setEnabled(not self.c.buffer)
        p.point_names.setEnabled(not self.c.buffer)
        pose=self.current()
        for i,k in enumerate(self.schema['nodes']):
            node=pose['nodes'].get(k,{})
            table.setItem(i,3,QTableWidgetItem(tr(node.get('state','missing'))))
            table.setItem(i,4,QTableWidgetItem('✓' if node.get('locked') else ''))
        self.selected()

    def keys(self,column=0):
        if self.mode==2:
            return [self.key] if self.key else []
        return [k for i,k in enumerate(self.schema['nodes'])
                if self.p.point_table.item(i,column).checkState()==Qt.Checked]

    def begin(self):
        c=self.c
        if c.busy and not c.running:
            return False
        if c.running:
            c.pause()
        if not c.buffer:
            self.refresh_schema()
        if not c.buffer and not c.begin('Manual'):
            return False
        if not self.schema:
            return False
        if set(self.current()['nodes'])!=set(self.schema['nodes']):
            c.status(tr('Point names differ. Select the matching ID and skeleton.'))
            return False
        c.manual_active=True
        self.update_controls()
        return True

    def put(self,pose,origin,previous_box=None):
        c,w=self.c,self.w
        try:
            row=apply_points(c.buffer,w.current_frame,pose,origin,w.session.width,w.session.height,
                             box_nodes=self.keys(2) if self.mode==4 else (),
                             padding=self.p.point_pad.value()/100,previous_box=previous_box,
                             region=w.region_panel.region)
        except ValueError as exc:
            c.status(str(exc))
            return False
        self.pending.pop(w.current_frame,None)
        w.schedule_recovery_snapshot('tracking-pending')
        w.schedule_tracking_overlay_refresh()
        if self.drawer.isVisible():
            self.refresh_table()
        if not c.running:
            n=sum(bool(point(pose,k)) for k in pose['nodes'])
            info=tr('Box pending') if self.mode==4 and not row['w'] else ''
            c.status(tr('Frame {v0} · {v1} points',v0=w.current_frame,v1=n)+'  '+info)
        return True

    def lock(self):
        if self.key and self.begin():
            pose=self.current()
            node=pose['nodes'][self.key]
            node['locked']=not node.get('locked')
            self.put(pose,'manual')

    def copy(self,direction):
        if not self.begin():
            return
        c=self.c
        frame=self.w.current_frame+direction
        src=stored_pose(c.buffer,frame)
        dst=self.current()
        changed=False
        for key in self.keys():
            node=dst['nodes'][key]
            if node.get('locked') or (point(dst,key) and not self.p.overwrite.isChecked()):
                continue
            if point(src,key):
                dst['nodes'][key]=dict(src['nodes'][key],origin='copied',score=None,locked=False,copied_from=frame)
                changed=True
        if changed:
            self.put(dst,'copied')
        else:
            c.status(tr('No matching points available to copy.'))

    def mark(self,xy=None,*,state='visible',drag=False):
        c,w=self.c,self.w
        if not self.key or not self.begin():
            return
        pose=self.current()
        key=self.key
        node=pose['nodes'][key]
        if node.get('locked'):
            c.status(tr('Unlock this point first.'))
            return
        if xy and not all(map(math.isfinite,xy)):
            return
        previous_box=None
        copied=bool(xy and self.mode==5 and not drag)
        if copied:
            frame=w.current_frame-c.direction
            old=stored_row(c.buffer,frame)
            prev=stored_pose(c.buffer,frame)
            anchor=point(prev,key)
            if not anchor or set(prev['nodes'])!=set(pose['nodes']):
                c.status(tr('Select a visible point from the previous frame.'))
                return
            try:
                for node in prev['nodes'].values():
                    node['locked']=False  # Locks apply to the original frame only.
                moved=moved_pose(prev,key,*xy,w.session.width,w.session.height)
            except ValueError as exc:
                c.status(str(exc))
                return
            for name in self.keys():
                target=pose['nodes'][name]
                if not target.get('locked') and (self.p.overwrite.isChecked() or not point(pose,name)):
                    pose['nodes'][name]=dict(moved['nodes'][name],locked=False,score=None,origin='copied',copied_from=frame)
            previous_box=self.translated_box(old,xy[0]-anchor[0],xy[1]-anchor[1])
        else:
            if xy and not drag and point(pose,key) and not self.p.overwrite.isChecked():
                c.status(tr('Drag the point to correct it, or enable Overwrite.'))
                return
            x,y=xy or (None,None)
            pose['nodes'][key]=dict(x=x,y=y,state=state,origin='manual',score=None)
        if (not xy and self.mode in (3,4) and not stored_row(c.buffer,w.current_frame)
                and not any(point(pose,k) for k in pose['nodes'])):
            # Hold leading missing nodes until there is a real position for the row.
            self.pending[w.current_frame]=pose
            if self.drawer.isVisible():
                self.refresh_table()
        elif not self.put(pose,'copied' if copied else 'manual',previous_box) or drag:
            return
        if self.mode in (3,4):
            keys=self.keys()
            for name in keys:
                n=pose['nodes'][name]
                if not n.get('locked') and not point(pose,name) and n.get('origin')!='manual':
                    self.p.point_name.setCurrentIndex(self.p.point_name.findData(name))
                    return
            if keys:
                self.p.point_name.setCurrentIndex(self.p.point_name.findData(keys[0]))
            if w.current_frame in self.pending:
                c.status(tr('Mark at least one visible point.'))
                return
        target=w.current_frame+c.direction
        if self.p.auto_next.isChecked() and 1<=target<=w.session.total_frames:
            c.request('decode',target)

    def translated_box(self,row,dx,dy):
        if row.get('w',0)>0 and row.get('h',0)>0:
            return centered_box(row['x']+dx,row['y']+dy,row['w'],row['h'],
                                self.w.session.width,self.w.session.height,allow_outside=True)

    def click(self, event, pos, xy):
        c,w=self.c,self.w
        if event.button()!=Qt.LeftButton:
            return False
        if event.type()==QEvent.MouseButtonRelease:
            drag,self.drag=self.drag,None
            if drag and drag[1]==w.current_frame:
                if (pos-drag[0]).manhattanLength()>3:
                    xy = xy or w.tracking_input.source_point(pos,allow_outside=True)
                    if xy:
                        self.mark(xy,drag=True)
                elif drag[2]:
                    self.p.point_name.setCurrentIndex(-1)
                    if not c.buffer:
                        row=w.current_active_row()
                        if row is not None:
                            w.pose_panel.pick_reference(row)
            return bool(drag)
        if not xy or c.busy and not c.running:
            return True
        if event.modifiers() & Qt.AltModifier:
            self.mark(xy)
            return True
        if c.running:
            c.pause()
        rows=w.pose_panel.display_rows()
        hits=[]
        for row in rows:
            if 'track_id' not in row or c.buffer and row['track_id']!=c.buffer.track_id:
                continue
            pose=decode(row.get('pose_json'))
            if not pose:
                continue
            for key in pose['nodes']:
                pt=point(pose,key)
                if pt:
                    distance=(pixel(w.canvas,*pt)-pos).manhattanLength()
                    if distance<=13:
                        hits.append((distance,row,pose,key))
            if abs(xy[0]-row['x'])<=row['w']/2 and abs(xy[1]-row['y'])<=row['h']/2:
                hits.append((20,row,pose,None))
        if hits:
            _,row,pose,key=min(hits,key=lambda h:h[0])
            repeat = (w.active_track_id==row['track_id'] and self.key==key
                      and self.clicked_point==(w.current_frame,row['track_id'],key))
            if not c.buffer:
                self.p.track_id.setText(str(int(row['track_id'])))
                self.p.class_name.setCurrentText(str(row['class']))
                w.pose_panel.pick_reference(row,key)
                self.refresh_schema()
            if key:
                self.p.point_name.setCurrentIndex(self.p.point_name.findData(key))
                self.clicked_point = (w.current_frame,row['track_id'],key)
                self.drag=(pos,w.current_frame,repeat)
                w.canvas.update()
            else:
                self.p.point_name.setCurrentIndex(-1)
            return True
        if c.manual_active:
            self.mark(xy)
            return True
        return False

    def paint(self,painter):
        c,w=self.c,self.w
        if not self.schema or not self.key or c.running or not c.cursor or not self.p.isVisible():
            return
        if not (0<=c.cursor[0]<w.session.width and 0<=c.cursor[1]<w.session.height):
            return
        pose=deepcopy(self.schema)
        pose['nodes'][self.key].update(x=c.cursor[0],y=c.cursor[1],state='visible')
        pp=w.pose_panel
        opts=pp.display_options(pp.profiles())
        opts.update(points=True,names=False,edges=False,scores=False,arrow=False)
        pp.ensure_styles(pp.labels(pose,'roles').values())
        painter.save()
        painter.setOpacity(.72)
        draw_pose(painter,pose,'',lambda x,y:pixel(w.canvas,x,y),opts)
        painter.restore()

    def start(self,*,seed_only=False):
        c,w,p=self.c,self.w,self.p
        if c.busy:
            return
        if not self.begin():
            return
        p.point_set.setChecked(False)
        current=self.current()
        self.run_keys=self.keys()
        if not any((xy:=point(current,k)) and 0<=xy[0]<w.session.width and 0<=xy[1]<w.session.height
                   for k in self.run_keys):
            c.status(tr('Mark the starting points, then press Start.'))
            return
        self.previous=current
        self.vector=(0.,0.)
        model=p.point_method.currentIndex()==2
        if model:
            names=(w.inference_ui.model_info or {}).get('pose_names')
            if names and not any(set(self.run_keys) <= set(group) for group in names.values()):
                c.status(tr('Point names differ. Select the matching ID and skeleton.'))
                return
            if not c.prepare_yolo():
                return
        c.manual_active=False
        c.running=not seed_only
        c.auto_paused=False
        c.last_display_time=0
        if not model:
            self.request('pose_seed',w.current_frame)
        if c.running:
            c.timer.start()
        c.status(tr('Tracking points…'))

    def request(self,action,frame):
        c=self.c
        c.request(action,frame,pose=self.previous,keys=self.run_keys,point_engines=self.engines,
                  size=c.template_size,linked=self.p.point_method.currentIndex()==0)

    def tick(self):
        c,w=self.c,self.w
        if time.perf_counter()<c.last_display_time+c.match_interval():
            return
        f=w.current_frame+c.direction
        if not 1<=f<=c.session.total_frames:
            c.pause()
            c.status(tr('End of range. Finish to commit.'))
            return
        if self.p.point_method.currentIndex()==2:
            c.request('pose_model',f)
        else:
            self.request('pose_step',f)

    def accept(self,result):
        c,w,p=self.c,self.w,self.p
        f=result['frame']
        if result['action']=='pose_seed':
            self.engines=result['point_engines']
            c.status(tr('Point templates ready.'))
            return
        if result['action']=='pose_model':
            if not c.running:
                return
            coords=[point(self.previous,k) for k in self.run_keys if point(self.previous,k)]
            xs,ys=zip(*coords)
            radius=max(c.search_size)
            x=(max(xs)+min(xs))/2+self.vector[0]
            y=(max(ys)+min(ys))/2+self.vector[1]
            span=max(2*radius,max(xs)-min(xs),max(ys)-min(ys))
            region,profiles=c.assist_region()
            c.busy=True
            from media.video_timeline import get_video_timeline
            book=get_video_timeline(c.path)
            ref=book.reference(f) if book is not None and not book.active else {}
            c.yolo.submit(dict(action='refine',path=c.path,generation=c.generation,frame=f,
                origin=w.current_frame,image=result['image'],class_name=c.buffer.class_name,
                box=dict(x=x,y=y,w=span,h=span),pose_target=dict(previous=self.previous,radius=radius,
                    motion=self.vector, keys=self.run_keys,
                    previous_box={k:stored_row(c.buffer,w.current_frame).get(k,0.) for k in ('x','y','w','h')},
                    imgsz=int(w.inference_yolo_imgsz.value())),
                inference_roi=region,pose_profiles=profiles,
                **({'picture_seconds':ref['seconds']} if 'seconds' in ref else {})))
            return
        if result['action']=='refine':
            if not c.running or result['origin']!=w.current_frame:
                c.pause()
                return
            c.busy=False
            if result.get('error'):
                c.pause()
                c.status(result['error'])
                return
            pose=decode((result.get('box') or {}).get('pose_json'))
            observations={k:v for k,v in pose.get('nodes',{}).items() if point(pose,k,.25)}
        else:
            self.engines=result['point_engines']
            observations=result['observations']
        old=stored_pose(c.buffer,f)
        if old and set(old['nodes'])!=set(self.schema['nodes']):
            c.pause()
            c.status(tr('Point names differ. Select the matching ID and skeleton.'))
            return
        pose=old or deepcopy(self.schema)
        found=[]
        shifts=[]
        for key in self.run_keys:
            n=pose['nodes'][key]
            if n.get('locked') or (not p.overwrite.isChecked() and (point(pose,key) or n.get('origin')=='manual')):
                continue
            v=observations.get(key)
            if (v and 0 <= v['x'] < w.session.width and 0 <= v['y'] < w.session.height
                    and (result['action']=='refine' or c.inside_region(v,f))):
                pose['nodes'][key]=dict(v,locked=False)
                found.append(key)
                prev=point(self.previous,key)
                if prev:
                    shifts.append((v['x']-prev[0],v['y']-prev[1]))
        c.display(f,result['image'])
        c.last_display_time=time.perf_counter()
        if not found or p.point_strict.isChecked() and not all(point(pose,k) for k in self.run_keys):
            c.pause()
            c.manual_active=True
            c.status(tr('Paused. Check identity, missing points or protected data.'))
            return
        previous_box=None
        if shifts:
            from statistics import median
            self.vector=tuple(map(median,zip(*shifts)))
            if self.mode==5:
                previous_box=self.translated_box(stored_row(c.buffer,f-c.direction),*self.vector)
        if not self.put(pose,'model' if result['action']=='refine' else 'template',previous_box):
            c.pause()
            return
        self.previous=pose
        c.status(tr('Frame {v0} · {v1} points',v0=f,v1=len(found)),frame_only=True)
