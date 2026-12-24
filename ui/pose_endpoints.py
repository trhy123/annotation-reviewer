"""Inline, temporary Pose endpoints for the A/B interpolation controls."""
from copy import deepcopy

from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import QHeaderView, QTableWidgetItem

from app.i18n import tr
from core.pose import decode
from core.pose_edit import inside
from core.reviewer_core import safe_int
from ui.widgets import QComboBox, QTableWidget


class PoseEndpoints(QTableWidget):
    def __init__(self, window):
        super().__init__(0, 7)
        self.w = window
        font = window.font()
        font.setPointSizeF(max(8.,font.pointSizeF()-1))
        self.setFont(font)
        self.setHorizontalHeaderLabels([tr('Keypoint'),'A · X','A · Y',tr('A state'),
                                        'B · X','B · Y',tr('B state')])
        self.verticalHeader().hide()
        self.setAlternatingRowColors(False)
        self.setVerticalScrollMode(self.ScrollMode.ScrollPerPixel)
        self.setTabKeyNavigation(True)
        self.horizontalHeader().setMinimumSectionSize(36)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        for col,width in ((0,88),(3,90),(6,90)):
            header.setSectionResizeMode(col,QHeaderView.Fixed)
            self.setColumnWidth(col,width)
        self.setToolTip(tr('Temporary coordinates for interpolation. A and B are not overwritten.'))
        self.itemChanged.connect(self.changed)
        self.clear_drafts()
        window.interp_scope.currentIndexChanged.connect(self.mode_changed)
        window.interp_replace.toggled.connect(self.mode_changed)
        for side,button in window.interp_expand.items():
            button.clicked.connect(lambda checked,s=side:self.expand(s,checked))
            for key in ('id','frame'):
                window.anchor_field_edits[side][key].textChanged.connect(self.refresh_later)

    def clear_drafts(self):
        self.hide()
        self.signature = None
        self.drafts = {}
        self.names = []
        self.setRowCount(0)
        self.open_side = None
        self.w.pose_panel.interp_keys = None

    def restore(self, values):
        self.names = []
        self.drafts = deepcopy(values.get('endpoints',{}))
        self.w.pose_panel.interp_keys = values.get('interp_keys')
        self.refresh(force=True)

    def mode_changed(self):
        panel = self.w.pose_panel
        panel.interp_mode = self.w.interp_scope.currentData()
        panel.replace = self.w.interp_replace.isChecked()
        self.refresh(force=True)

    def refresh_later(self):
        QTimer.singleShot(0,self,self.refresh)

    def expand(self, side, checked):
        self.open_side = side if checked else None
        self.refresh(force=True)
        if checked and self.names:
            self.setCurrentCell(0,1 if side=='a' else 4)
            self.setFocus()

    def targets(self):
        fields = self.w.anchor_field_edits
        result = {}
        for side,other in (('a','b'),('b','a')):
            tid = fields[side]['id'].text().strip() or fields[other]['id'].text()
            f = safe_int(fields[side]['frame'].text(),None)
            result[side] = safe_int(tid,None),f
        return result

    def refresh(self, force=False):
        w = self.w
        if (w.command_mode_tabs.currentWidget()!=w.edit_tab_widget or
                w.edit_tabs.currentWidget()!=w.interpolate_tab_widget):
            self.hide()
            self.signature = None
            return
        targets = self.targets()
        stamp = (w.session, w._annotation_revision, targets)
        if not force and stamp==self.signature:
            return
        self.signature = stamp
        panel = w.pose_panel
        poses,labels = {},{}
        enabled = 'pose_json' in w.session.working_df
        self.keys = {}
        for side,(tid,f) in targets.items():
            self.keys[side] = f'{tid}/{f}'
            pose = {}
            if enabled and tid is not None and f is not None:
                rows = w.session.frame_rows(f)
                if not rows.empty:
                    rows = rows.loc[rows.track_id.eq(tid)]
                    if len(rows)==1:
                        pose = decode(rows.iloc[0].get('pose_json'))
                if pose:
                    labels.update(panel.labels(pose))
            poses[side] = pose.get('nodes',{})
        if enabled and not labels:
            tid = next((tid for tid,_ in targets.values() if tid is not None),None)
            if tid is not None:
                rows = w.session.track_rows(tid,kept_only=True)
                pose = next((p for s in rows.get('pose_json',()) if (p:=decode(s))),None)
                if pose:
                    labels.update(panel.labels(pose))
        if self.names and set(self.names)!=set(labels):
            panel.interp_keys = None
        self.names = list(labels)
        self.nodes = poses
        for widget in (w.interp_scope,w.interp_replace,w.interp_pose_label,*w.interp_expand.values()):
            widget.setVisible(enabled)
        editable = enabled and bool(labels) and panel.interp_mode!='box'
        for side,button in w.interp_expand.items():
            button.setEnabled(editable)
            button.setChecked(editable and side==self.open_side)
        self.setVisible(bool(editable and self.open_side))
        self.counts()
        if self.isHidden():
            return
        with QSignalBlocker(self):
            self.clearContents()
            self.setRowCount(len(labels))
            for i,(name,label) in enumerate(labels.items()):
                item = QTableWidgetItem(label)
                item.setToolTip(f'{label} ({name})')
                item.setFlags(Qt.ItemIsEnabled|Qt.ItemIsSelectable|Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if panel.interp_keys is None or name in panel.interp_keys else Qt.Unchecked)
                self.setItem(i,0,item)
                for side,col in (('a',1),('b',4)):
                    node = poses[side].get(name,{})
                    draft = self.drafts.get(self.keys[side],{}).get(name)
                    available = None not in targets[side] and not node.get('locked')
                    state = QComboBox()
                    for key,text in [('visible','Visible'),('missing','Missing'),('occluded','Occluded')]:
                        state.add_translated_item(tr(text),key)
                    state.setCurrentIndex(state.findData(draft['state'] if draft else node.get('state','missing')))
                    if node.get('locked'):
                        state.add_translated_item(tr('Locked'),'locked')
                        state.setCurrentIndex(3)
                    state.setEnabled(available)
                    self.setCellWidget(i,col+2,state)
                    for j,axis in enumerate('xy'):
                        value = node.get(axis)
                        text = draft[axis] if draft else ('' if value is None else f'{value:.3f}'.rstrip('0').rstrip('.'))
                        cell = QTableWidgetItem(text)
                        cell.setToolTip(text)
                        if not available:
                            cell.setFlags(cell.flags() & ~Qt.ItemIsEditable)
                        self.setItem(i,col+j,cell)
                    state.currentIndexChanged.connect(lambda _,r=i,c=col:self.record(r,c,True))
        height = max(25,state.sizeHint().height()+2)
        self.verticalHeader().setDefaultSectionSize(height)
        self.setFixedHeight(self.horizontalHeader().sizeHint().height()+min(len(labels),5)*height+4)

    def changed(self,item):
        if item.column()==0:
            keys = [name for i,name in enumerate(self.names) if self.item(i,0).checkState()==Qt.Checked]
            self.w.pose_panel.interp_keys = None if keys==self.names else keys
        else:
            self.record(item.row(),1 if item.column()<4 else 4,False)

    def record(self,row,col,status):
        side = 'a' if col==1 else 'b'
        combo = self.cellWidget(row,col+2)
        cells = [self.item(row,k) for k in (col,col+1)]
        with QSignalBlocker(self), QSignalBlocker(combo):
            if status and combo.currentData()=='missing':
                for cell in cells:
                    cell.setText('')
            elif not status and combo.currentData()=='missing':
                combo.setCurrentIndex(0)
        name = self.names[row]
        self.drafts.setdefault(self.keys[side],{})[name] = dict(
            state=combo.currentData(),x=cells[0].text().strip(),y=cells[1].text().strip())
        for cell in cells:
            with QSignalBlocker(self):
                cell.setToolTip(cell.text())
        self.counts()

    def counts(self):
        for side,button in self.w.interp_expand.items():
            rows = dict(self.nodes[side],**self.drafts.get(self.keys[side],{}))
            count = sum(n.get('state')=='visible' and all(n.get(k) not in ('',None) for k in 'xy')
                        for n in rows.values())
            arrow = '▾' if button.isChecked() else '▸'
            total = len(self.names)
            button.setText(f'{count} {arrow}' if total else '—')
            button.setToolTip(f'{count}/{total} · {self.toolTip()}')

    def overrides(self,tid,frames):
        result = []
        selected = self.w.pose_panel.interp_keys
        # A confirmed merge can give the two original anchors different IDs.
        source_ids = {f:key for key,f in self.targets().values() if key is not None}
        for f in frames:
            nodes = {}
            for name,item in self.drafts.get(f'{source_ids.get(f,tid)}/{f}',{}).items():
                if selected is not None and name not in selected:
                    continue
                state = item['state']
                x = y = None
                if state=='visible' or item['x'] or item['y']:
                    try:
                        x,y = float(item['x']),float(item['y'])
                    except ValueError:
                        raise ValueError(tr('Enter both coordinates for {point}.',point=name)) from None
                    inside(x,y,self.w.session.width,self.w.session.height)
                nodes[name] = dict(x=x,y=y,state=state,score=None)
            if nodes:
                result.append(dict(frame=f,nodes=nodes))
        return result
