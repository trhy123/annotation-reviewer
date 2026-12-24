"""Compact options for the existing Box, Pose, Interpolate and Trajectory tools."""
from PySide6.QtWidgets import QFormLayout, QHBoxLayout, QScrollArea, QWidget, QVBoxLayout
from app.i18n import tr
from core.pose import decode, encode, make_pose
from core.pose_edit import blank, copy_points, transform
from core.reviewer_core import EditCommand
from ui.widgets import QCheckBox, QComboBox, QDialog, QPushButton, QLabel, QLineEdit


def choices(items, current):
    box = QComboBox()
    for key, text in items:
        box.add_translated_item(tr(text),key)
    box.setCurrentIndex(max(0,box.findData(current)))
    return box


class PoseEditMixin:
    def reset_edit_options(self):
        self.copy_group = None
        self.geometry_mode = 'auto'
        self.new_pose = 'auto'
        self.template = None
        self.pending_template = None
        self.reference = None
        self.curve_scope = 'whole'
        self.interp_mode = 'both'
        self.replace = False
        self.interp_keys = None
        self.advance_points = False
        self.advance_frame = False
        self.ghost = None
        self.edit_session = (self.w.session, getattr(self.w,'_document_load_generation',0))

    def sync_edit_labels(self):
        self.w.box_pose_btn.setText(tr({'auto':'Pose','box':'Box only','move':'Move','scale':'Scale'}[self.geometry_mode]))
        mode = {'both':'Box and pose','box':'Box only','points':'All keypoints','selected':'Selected keypoints'}
        self.w.interp_pose_btn.setText(tr(mode[self.interp_mode]))
        self.w.interp_pose_btn.setToolTip(tr(mode[self.interp_mode])+' · '+tr('Replace' if self.replace else 'Missing only'))
        self.w.trajectory_panel.pose_target.setToolTip((self.reference or tr('Box center'))+' · '+
            tr({'whole':'Move instance','point':'Selected point','box':'Box only'}[self.curve_scope]))

    def selection(self, tid):
        w = self.w
        rows = w.session.frame_rows(w.current_frame)
        if rows.empty:
            return None
        rows = rows.loc[rows.track_id.eq(tid)]
        if len(rows)>1:
            rows = rows.loc[rows['_review_uid'].eq(w.active_uid)]
            if len(rows)!=1:
                raise ValueError('Select one instance on this frame.')
        return rows.iloc[0] if len(rows) else None

    def prepare_box(self, command, tid):
        w, params = self.w, command.params
        if command.op=='update_box':
            if 'pose_json' not in w.session.working_df:
                return
            row = self.selection(tid)
            if row is None:
                return
            params['target_uids'] = [str(row['_review_uid'])]
            params.update(transform(row, params['box'], self.geometry_mode, w.session.width,w.session.height))
            return
        pending = self.pending_template
        if pending and pending[:2]==(tid,w.current_frame):
            template = pending[2]
        elif self.new_pose=='box':
            return
        else:
            template = self.template if self.new_pose=='empty' else None
        if 'pose_json' in w.session.working_df:
            rows = w.session.track_rows(tid,kept_only=True)
            if not rows.empty:
                nearest = rows.loc[(rows.frame-w.current_frame).abs().idxmin()]
                if decode(nearest.get('pose_json')):
                    template = template or decode(nearest['pose_json'])
                    params['class'] = nearest['class']
        if template:
            params['pose_json'] = encode(blank(template))

    def start_placing(self, tid):
        self.pending_template = None
        w = self.w
        row = self.selection(tid)
        if row is not None:
            if not decode(row.get('pose_json')):
                return
            w.select_uid(str(row['_review_uid']))
            w.edit_tabs.setCurrentWidget(self)
            self.refresh()
            self.move.setChecked(False)
            self.edit.setChecked(True)
            pose = decode(row['pose_json'])
            self.advance_points = not any(n['x'] is not None for n in pose['nodes'].values())
            self.placing_uid = str(row['_review_uid'])
            self.node.setCurrentIndex(0)

    def options(self, page):
        w = self.w
        if page=='trajectory' and w.tracking_controller.curve_preview is not None:
            w.statusBar().showMessage(tr('Apply or discard the preview first.'),5000)
            return
        if self.previewing() or w.playback_is_running():
            w.statusBar().showMessage(tr('Pause playback and load the result before editing points.'),5000)
            return
        if self.edit_session != (w.session,getattr(w,'_document_load_generation',0)):
            self.reset_edit_options()
        ids = w.parse_id_text(w.id_edit.text())
        if len(ids)>1 and page=='add':
            w.statusBar().showMessage(tr('Select one instance on this frame.'),5000)
            return
        tid = next(iter(ids)) if len(ids)==1 else w.active_track_id
        if tid is None:
            tid = w.session.next_available_track_id()
        try:
            row = self.selection(tid)
        except ValueError as exc:
            w.statusBar().showMessage(tr(str(exc)),5000)
            return
        revision = w.reviewer_api.revision()
        frame = w.current_frame
        if getattr(self,'edit_options',None):
            self.edit_options.deleteLater()
        d = self.edit_options = QDialog(w)
        d.setWindowTitle(tr({'box':'Box and pose','add':'Add / copy pose','interpolate':'Interpolate','trajectory':'Trajectory'}[page]))
        d.setMinimumWidth(335)
        form = QFormLayout(d)
        d.info = QLabel(tr('ID {v0} · Frame {v1}',v0=tid,v1=frame))
        form.addRow(d.info)
        pose = decode(row.get('pose_json')) if row is not None else {}
        if not pose and 'pose_json' in w.session.working_df:
            rows = w.session.track_rows(tid,kept_only=True)
            pose = next((p for v in rows.get('pose_json',()) if (p:=decode(v))),{})
        has_source = bool(pose)
        options = {}
        if pose:
            options[tuple(pose['nodes'])] = pose
        for names in self.project_names().values():
            if names and tuple(names) not in options:
                options[tuple(names)] = make_pose([(float('nan'),)*2]*len(names),names)
        pose = pose or next(iter(options.values()),{})
        labels = self.labels(pose) if pose else {}
        if page in ('box','add'):
            if page=='box':
                d.mode = choices([('auto','Auto'),('box','Box only'),('move','Move instance'),('scale','Scale with box')],self.geometry_mode)
                form.addRow(tr('Change position'),d.mode)
            items = [('auto','Auto'),('box','Box only'),('empty','Empty pose')]
            if page=='add':
                items = [('empty','Empty pose'),('prev','Copy previous'),('next','Copy next'),('frame','Copy frame')]
            d.source = choices(items,self.new_pose if page=='box' else ('prev' if has_source else 'empty'))
            form.addRow(tr('New annotation') if page=='box' else tr('Source'),d.source)
            d.names = QComboBox()
            d.names.setEditable(True)
            d.names.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            d.names.setMinimumContentsLength(14)
            d.names.setProperty('translateChoices',False)
            for names in options:
                d.names.addItem(', '.join(names))
            if self.template:
                d.names.setCurrentText(', '.join(self.template['nodes']))
            d.names.lineEdit().setPlaceholderText(tr('Point names, separated by commas'))
            form.addRow(tr('Keypoints'),d.names)
            if page=='add':
                d.frame = QLineEdit()
                form.addRow(tr('Frame no.'),d.frame)
                d.write = choices([('missing','Missing only'),('one','Selected point'),('all','Replace unlocked points')],'missing')
                d.write.setEnabled(row is not None)
                form.addRow(tr('Apply to'),d.write)
                d.ref = self.reference_box(labels,None)
                form.addRow(tr('Align by'),d.ref)
                def update_source():
                    key = d.source.currentData()
                    d.names.setEnabled(key=='empty')
                    d.frame.setEnabled(key=='frame')
                    d.ref.setEnabled(key!='empty' and row is not None)
                    d.write.setEnabled(key!='empty' and row is not None)
                    self.ghost = None
                    if key in ('prev','next'):
                        rows = w.session.track_rows(tid,kept_only=True)
                        if not rows.empty and 'pose_json' in rows:
                            rows = rows.loc[rows.pose_json.notna() & rows.pose_json.ne('')]
                        frames = [] if rows.empty else (rows.frame[rows.frame<frame] if key=='prev' else rows.frame[rows.frame>frame])
                        f = (max if key=='prev' else min)(frames,default=None)
                        d.frame.setText(str(int(f)) if f is not None else '')
                    elif key=='empty':
                        d.frame.clear()
                    self.source_preview(tid,d.frame.text())
                d.frame.textChanged.connect(lambda text:self.source_preview(tid,text))
                d.source.currentIndexChanged.connect(update_source)
                update_source()
                d.finished.connect(lambda *_:self.source_preview(tid,''))
            else:
                d.source.currentIndexChanged.connect(lambda *_:d.names.setEnabled(d.source.currentData()=='empty'))
                d.names.setEnabled(d.source.currentData()=='empty')
        elif page=='interpolate':
            d.target = choices([('both','Box and pose'),('box','Box only'),('points','All keypoints'),
                                ('selected','Selected keypoints')],self.interp_mode)
            d.write = choices([(False,'Missing only'),(True,'Replace unlocked points')],self.replace)
            form.addRow(tr('Target'),d.target)
            form.addRow(tr('Write'),d.write)
            d.points = {}
            area = QScrollArea()
            area.setWidgetResizable(True)
            body = QWidget()
            layout = QVBoxLayout(body)
            for name,label in labels.items():
                check = QCheckBox(label)
                check.setChecked(name in (self.interp_keys or []))
                d.points[name] = check
                layout.addWidget(check)
            area.setWidget(body)
            area.setFixedHeight(min(220,body.sizeHint().height()+6))
            form.addRow(area)
            d.target.currentIndexChanged.connect(lambda *_:area.setVisible(d.target.currentData()=='selected'))
            area.setVisible(d.target.currentData()=='selected')
        else:
            d.ref = self.reference_box(labels,self.reference)
            d.scope = choices([('whole','Move instance'),('point','Selected point'),('box','Box only')],self.curve_scope)
            form.addRow(tr('Reference point'),d.ref)
            form.addRow(tr('Apply to'),d.scope)
        d.error = QLabel()
        d.error.setWordWrap(True)
        form.addRow(d.error)
        buttons = QHBoxLayout()
        d.ok = QPushButton(tr('Apply'))
        d.cancel = QPushButton(tr('Cancel'))
        d.ok.setDefault(True)
        buttons.addWidget(d.ok)
        buttons.addWidget(d.cancel)
        d.cancel.clicked.connect(d.reject)
        def accept():
            try:
                if w.reviewer_api.revision()!=revision or w.current_frame!=frame:
                    raise ValueError('Selection changed. Reopen the dialog.')
                if page in ('box','add'):
                    key = d.source.currentData()
                    template = None
                    if key=='empty':
                        names = tuple(i.strip() for i in d.names.currentText().split(',') if i.strip())
                        if not names or len(set(names))!=len(names):
                            raise ValueError('Enter unique keypoint names.')
                        template = options.get(names) or make_pose([(float('nan'),)*2]*len(names),names)
                    if page=='box':
                        self.geometry_mode = d.mode.currentData()
                        self.new_pose,self.template = key,template
                        self.sync_edit_labels()
                    else:
                        if self.create_or_copy(d,tid,row,template) is False:
                            return
                elif page=='interpolate':
                    keys = [k for k,c in d.points.items() if c.isChecked()]
                    if d.target.currentData()=='selected' and not keys:
                        raise ValueError('Select at least one keypoint.')
                    self.interp_mode = d.target.currentData()
                    self.interp_keys = keys if self.interp_mode=='selected' else None
                    self.replace = d.write.currentData()
                    self.sync_edit_labels()
                else:
                    if d.scope.currentData()=='point' and d.ref.currentData() is None:
                        raise ValueError('Select a reference keypoint.')
                    if d.scope.currentData()=='box' and d.ref.currentData() is not None:
                        raise ValueError('Select Box center for a box-only edit.')
                    self.reference,self.curve_scope = d.ref.currentData(),d.scope.currentData()
                    w.canvas.update()
                    self.sync_edit_labels()
                d.accept()
            except (ValueError,RuntimeError) as exc:
                d.error.setText(tr(str(exc)))
        d.ok.clicked.connect(accept)
        form.addRow(buttons)
        d.open()

    def reference_box(self, labels, current):
        box = QComboBox()
        box.setProperty('translateChoices',False)
        box.add_translated_item(tr('Box center'),None)
        for name,label in labels.items():
            box.addItem(label,name)
        box.setCurrentIndex(max(0,box.findData(current)))
        return box

    def source_preview(self, tid, value):
        self.ghost = None
        if value.isdecimal() and 1<=int(value)<=self.w.session.max_frame:
            rows = self.w.session.frame_rows(int(value))
            if not rows.empty:
                rows = rows.loc[rows.track_id.eq(tid)]
            if len(rows)==1 and decode(rows.iloc[0].get('pose_json')):
                self.ghost = rows.iloc[0].to_dict()
        self.w.canvas.update()

    def create_or_copy(self,d,tid,row,template):
        w = self.w
        f = int(w.current_frame)
        if template:
            if row is None:
                self.pending_template = (tid,f,template)
                w.id_edit.setText(str(tid))
                w.edit_tabs.setCurrentIndex(0)
                w.change_mode_combo.setCurrentIndex(w.change_mode_combo.findData('draw_change'))
                w.set_change_edit_active(True)
                return
            if decode(row.get('pose_json')):
                raise ValueError('This instance already has a pose.')
            value = encode(blank(template))
        else:
            src = self.ghost
            if not src or int(src['frame'])==f:
                raise ValueError('Choose a different frame with one pose for this ID.')
            target = row if row is not None else dict(x=src['x'],y=src['y'])
            key = d.write.currentData() if row is not None else 'missing'
            names = [self.node.currentData()] if key=='one' else None
            if names and names[0] not in decode(src['pose_json'])['nodes']:
                raise ValueError('Select a reference keypoint.')
            value = copy_points(src,target,keys=names,replace=key!='missing',reference=d.ref.currentData(),
                                width=w.session.width,height=w.session.height)
        params = dict(ranges=[(f,f)],track_id=int(tid),pose_json=value)
        if row is None:
            params['class'] = src['class']
            params['box'] = {k:float(src[k]) for k in ('x','y','w','h')}
            cmd = EditCommand('add',params)
        else:
            params.update(target_uids=[str(row['_review_uid'])],box={})
            cmd = EditCommand('update_box',params)
        if template:
            summary = tr('Add empty pose · ID {id} · Frame {frame}', id=tid,frame=f)
        else:
            summary = tr('Copy pose · ID {id} · Frame {src} → {frame}', id=tid,src=int(src['frame']),frame=f)
            if row is not None:
                summary += '\n'+d.write.currentText()+' · '+d.ref.currentText()
        cmd.note = summary
        if not w.confirm_and_apply(cmd,preview_override=summary,use_ui_scope=False):
            return False
        self.start_placing(tid)
        if not template:
            self.copy_group = (self.placing_uid,w.reviewer_api.revision(),cmd,[cmd])

    def apply_adjustment(self, command, uid, action):
        w = self.w
        group = self.copy_group
        combine = None
        if (group and action in ('place','move') and self.edit.isChecked()
                and group[:2]==(uid,w.reviewer_api.revision()) and self.instance.currentData()==uid
                and w.session.dirty and not getattr(w,'annotation_save_worker',None)):
            combine = group[2:]
        applied = w.confirm_and_apply(command,confirm=False,sync_boutlist=False,
                                      use_ui_scope=False,combine_with=combine)
        if applied:
            self.copy_group = None
            if combine and w.session.commands[-1] is not command:
                self.copy_group = (uid,w.reviewer_api.revision(),w.session.commands[-1],[*combine[1],command])
        return applied
