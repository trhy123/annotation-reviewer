"""Pose overlay and single-instance edits through the normal Reviewer command path."""
import json
from pathlib import Path
from PySide6.QtCore import QEvent, Qt, QPointF, QProcess
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QSizePolicy, QWidget
from app.i18n import tr
from core.pose import decode, point
from ui.pose_profiles import PointNamesDialog, profiles_for
from core.reviewer_core import safe_int
from ui.widgets import QCheckBox, QComboBox, QLabel, QDialog, QLineEdit, CompactTextButton
from ui.region_panel import pixel
from ui.pose_styles import direction_style, point_style, write_style
from ui.pose_links import PoseLinksDialog, SwapPointsDialog
from rendering import pose_overlay
from rendering.marker_symbols import draw_coordinate_marker


from ui.pose_edit import PoseEditMixin


class PosePanel(PoseEditMixin, QWidget):
    def __init__(self, window):
        super().__init__()
        self.w = window
        self.reset_edit_options()
        self.drag = None
        self.styles = {}
        self.point_roles = {}
        self.highlight = None
        self.layouts = {key: links for key in window.settings.allKeys()
                        if key.startswith('pose_display/links/') and
                        (links := pose_overlay.read_links(key, window.settings.value(key)))}
        layout = QGridLayout(self)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(3)
        layout.setAlignment(Qt.AlignTop)
        self.points = QCheckBox(tr('Keypoints'))
        self.edges = QCheckBox(tr('Skeleton'))
        self.arrow = QCheckBox(tr('Direction'))
        self.arrow_style = direction_style(window.settings)
        self.arrow_btn = CompactTextButton(tr('Arrow style'))
        self.arrow_btn.clicked.connect(self.edit_arrow)
        window.pose_display_layout.addWidget(self.arrow_btn, 2, 2)
        self.definitions = CompactTextButton(tr('Keypoint setup'))
        self.definitions.clicked.connect(self.open_definitions)
        window.pose_display_layout.addWidget(self.definitions, 2, 0)
        self.links = CompactTextButton(tr('Connections'))
        self.links.clicked.connect(self.open_links)
        window.pose_display_layout.addWidget(self.links, 2, 1)
        self.names = QCheckBox(tr('Point names'))
        self.scores = QCheckBox(tr('Point scores'))
        for i, name in enumerate(('points','edges','arrow','names','scores')):
            check = getattr(self,name)
            key = 'pose_display/'+name
            check.setChecked(window.settings.value(key,i<3,type=bool))
            check.toggled.connect(lambda checked,k=key: self.set_display(k,checked))
            window.pose_display_layout.addWidget(check, i // 3, i % 3)
        self.instance = QComboBox()
        self.node = QComboBox()
        self.node.setProperty('translateChoices', False)
        self.edit = QCheckBox(tr('Edit'))
        self.move = QCheckBox(tr('Move all'))
        self.move.toggled.connect(lambda checked: self.edit.setChecked(True) if checked else None)
        self.edit.toggled.connect(lambda checked: self.move.setChecked(False) if not checked else None)
        self.edit.toggled.connect(self.end_copy_group)
        self.edit.setToolTip(tr('Pause playback. Drag a point, or select its name and click to place it.'))
        self.move.setToolTip(tr('Move the box and all its points together. Locked points prevent the move.'))
        self.swap = CompactTextButton(tr('Swap points'))
        self.swap.setToolTip(tr('Swap two points on this instance. Skeleton links stay fixed.'))
        self.remove = CompactTextButton(tr('Missing'))
        self.occlude = CompactTextButton(tr('Occluded'))
        self.lock = CompactTextButton(tr('Lock / unlock'))
        self.restore = CompactTextButton(tr('Visible'))
        for combo in (self.instance, self.node):
            combo.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            combo.setMinimumContentsLength(6)
        self.instance.setToolTip(tr('Choose one instance on the current frame. Pose edits affect this frame only.'))
        self.node.setToolTip(tr('Select the keypoint to edit or style.'))
        self.instance.setPlaceholderText(tr('Instance'))
        self.node.setPlaceholderText(tr('Keypoint'))
        selection = QHBoxLayout()
        self.add = CompactTextButton(tr('Add / copy'))
        self.add.clicked.connect(lambda:self.options('add'))
        selection.addWidget(self.add)
        selection.addWidget(self.instance, 6)
        selection.addWidget(self.node, 5)
        selection.addWidget(self.edit)
        selection.addWidget(self.move)
        layout.addLayout(selection, 0, 0, 1, 5)
        for i, button in enumerate((self.swap, self.remove, self.occlude, self.restore, self.lock)):
            layout.addWidget(button, 1, i)
            button.clicked.connect(lambda checked=False,b=button:self.change(b))
        self.load = CompactTextButton(tr('Import poses'))
        self.load.clicked.connect(self.open_import)
        self.issue = QComboBox()
        for key,label in [('','All pose flags'),('missing_point','Missing point'),('short_axis','Short axis'),
                          ('turn','Abrupt turn'),('multiple','Multiple candidates'),('reselected','Reselected'),
                          ('interpolated','Interpolated')]:
            self.issue.add_translated_item(tr(label),key)
        self.previous = CompactTextButton(tr('Previous flag'))
        self.next = CompactTextButton(tr('Next flag'))
        self.previous.clicked.connect(lambda:self.jump(False))
        self.next.clicked.connect(lambda:self.jump(True))
        layout.addWidget(self.issue,2,0,1,2)
        layout.addWidget(self.previous,2,2)
        layout.addWidget(self.next,2,3)
        self.style_btn = CompactTextButton(tr('Style'))
        self.style_btn.setEnabled(False)
        self.style_btn.clicked.connect(self.edit_style)
        layout.addWidget(self.style_btn,2,4)
        self.setToolTip(tr('Pause to drag points. Display controls are in Display → Pose.'))
        self.instance.currentIndexChanged.connect(self.select_instance)
        self.node.currentIndexChanged.connect(self.describe)
        window.canvas.installEventFilter(self)

    def profiles(self):
        metadata = self.w.session.metadata
        if self.previewing() and getattr(self.w.inference_ui.lab, 'metadata', None):
            metadata = self.w.inference_ui.lab.metadata
        return profiles_for(self.w, metadata)

    def labels(self, pose, field='labels'):
        return pose_overlay.labels(pose, self.profiles(), field)

    def project_names(self):
        metadata = self.w.session.metadata
        names = (metadata.get('raw_metadata') or metadata).get('pose_names')
        if names:
            return names
        groups = {}
        for row in self.display_rows():
            pose = decode(row.get('pose_json'))
            if pose:
                groups[tuple(pose['nodes'])] = list(pose['nodes'])
        # Older imports only carry their point names on annotated frames.
        rows = self.w.session.working_df
        if not groups and 'pose_json' in rows:
            for value in rows['pose_json']:
                pose = decode(value)
                if pose:
                    groups[tuple(pose['nodes'])] = list(pose['nodes'])
                    break
        return groups

    def open_definitions(self, checked=False, *, model=False):
        names = self.w.inference_ui.model_info.get('pose_names', {}) if model else self.project_names()
        if not names:
            self.w.statusBar().showMessage(tr('Open a pose result or use File → Import poses.'), 5000)
            return
        self.names_dialog = PointNamesDialog(self, names, model=model)
        self.names_dialog.open()

    def default_links(self, pose):
        return pose_overlay.default_links(pose, self.profiles())

    def links_for(self, pose):
        profiles = self.profiles()
        return self.layouts.get(pose_overlay.layout_key(pose, profiles)) or pose_overlay.default_links(pose, profiles)

    def save_links(self, pose, edges, arrow):
        key = pose_overlay.layout_key(pose, self.profiles())
        if (edges, arrow) == self.default_links(pose):
            self.w.settings.remove(key)
            self.layouts.pop(key, None)
        else:
            self.w.settings.setValue(key, json.dumps(dict(edges=edges, arrow=arrow), ensure_ascii=False))
            self.layouts[key] = (edges, arrow)
        self.w.settings.sync()
        self.w.canvas.update()

    def open_links(self):
        rows = list(self.display_rows())
        rows.sort(key=lambda row: row.get('_review_uid') != self.w.active_uid)
        for row in rows:
            pose = decode(row.get('pose_json'))
            if len(pose.get('nodes', {})) >= 2:
                self.links_dialog = PoseLinksDialog(self, pose)
                self.links_dialog.open()
                return
        self.w.statusBar().showMessage(tr('Choose a frame with at least two named points.'), 5000)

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

    def edit_arrow(self):
        from ui.marker_types import MarkerStyleDialog
        dialog = self.arrow_dialog = MarkerStyleDialog('direction', self.arrow_style, self.w)
        dialog.setWindowTitle(tr('Arrow style'))
        dialog.setAttribute(Qt.WA_DeleteOnClose)

        def save():
            self.arrow_style = direction_style(self.w.settings, dialog.style_values)
            self.w.settings.sync()
            self.w.canvas.update()
        dialog.accepted.connect(save)
        dialog.open()

    def edit_style(self):
        from ui.marker_types import MarkerStyleDialog
        name = self.point_roles.get(self.node.currentData())
        if not name:
            return
        dialog = self.style_dialog = MarkerStyleDialog('coordinate',self.styles[name],self)
        dialog.setWindowTitle(tr('Style')+' · '+name)
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        def save():
            self.styles[name] = write_style(self.w.settings,name,dialog.style_values)
            self.w.settings.sync()
            self.show_style(self.point_roles.get(self.node.currentData()))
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
        self.w.statusBar().showMessage(tr('No further pose flags.'), 5000)

    def previewing(self):
        lab = getattr(getattr(self.w, 'inference_ui', None), 'lab', None)
        return ((lab and lab.active()) or getattr(self.w,'_raw_preview_cache',None)
                or getattr(self.w,'temporary_inference_rows_by_frame', None))

    def open_import(self):
        if not hasattr(self, 'import_dialog'):
            dialog = self.import_dialog = QDialog(self.w)
            dialog.setWindowTitle(tr('Import poses'))
            grid = QGridLayout(dialog)
            prompt = QLabel(tr('Import results for the open video into a new SQLite file.'))
            prompt.setWordWrap(True)
            grid.addWidget(prompt, 0, 0, 1, 2)
            self.source = QLineEdit()
            self.output = QLineEdit()
            self.source.setPlaceholderText(tr('Select 000000.npz, predictions.csv or SLP'))
            self.output.setPlaceholderText(tr('Create a new result'))
            self.pick_source = CompactTextButton(tr('Select'))
            self.pick_output = CompactTextButton(tr('Save as'))
            self.pick_source.clicked.connect(self.choose_source)
            self.pick_output.clicked.connect(self.choose_output)
            grid.addWidget(self.source, 1, 0)
            grid.addWidget(self.pick_source, 1, 1)
            grid.addWidget(self.output, 2, 0)
            grid.addWidget(self.pick_output, 2, 1)
            self.arenas = QCheckBox(tr('Upper / lower IDs'))
            self.arenas.setToolTip(tr('For two separate arenas, assign IDs by image half.'))
            self.convert = CompactTextButton(tr('Import'))
            self.convert.clicked.connect(self.import_poses)
            self.report = QLabel()
            self.report.setWordWrap(True)
            self.report.setTextInteractionFlags(Qt.TextSelectableByMouse)
            grid.addWidget(self.arenas, 3, 0)
            grid.addWidget(self.convert, 3, 1)
            grid.addWidget(self.report, 4, 0, 1, 2)
            dialog.resize(480, dialog.sizeHint().height())
        if self.convert.isEnabled():
            self.report.setText('')
        self.import_dialog.open()

    def choose_source(self):
        source, _ = QFileDialog.getOpenFileName(self.import_dialog, tr('Import poses'), self.source.text(),
                                                'Pose (*.npz *.csv *.slp)')
        if source:
            self.source.setText(source)
            self.output.setText(str(Path(source).with_suffix('.sqlite')))

    def choose_output(self):
        output, _ = QFileDialog.getSaveFileName(self.import_dialog, tr('Create a new result'),
                                                self.output.text(), 'SQLite (*.sqlite)')
        if output:
            self.output.setText(output)

    def import_poses(self):
        video = self.w.session.video_path
        if not video or not Path(video).is_file():
            self.report.setText(tr('Open a video first.'))
            return
        source, output = self.source.text().strip(), self.output.text().strip()
        if not Path(source).is_file():
            self.report.setText(tr('Select 000000.npz, predictions.csv or SLP'))
            return
        if Path(output).exists():
            self.report.setText(tr('Choose a new filename.'))
            return
        try:
            program,args = self.w.inference_worker_command()
        except ValueError as exc:
            self.report.setText(str(exc))
            return
        proc = QProcess(self)
        self.convert.setEnabled(False)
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
            self.convert.setEnabled(True)
            proc.deleteLater()
        proc.errorOccurred.connect(lambda error: finish(1) if error==QProcess.FailedToStart else None)
        proc.finished.connect(finish)
        proc.start(program,[*args,'--video',str(video),'--import-pose',source,'--pose-output',output]
                   + (['--two-arenas'] if self.arenas.isChecked() else []))

    def showEvent(self,event):
        super().showEvent(event)
        self.refresh()

    def end_copy_group(self):
        self.copy_group = None

    def hideEvent(self,event):
        self.end_copy_group()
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
        key = (self.w.session,getattr(self.w,'_document_load_generation',0))
        if key!=self.edit_session:
            self.reset_edit_options()
            self.w.box_pose_btn.setText(tr("Pose"))
            self.w.pose_endpoints.clear_drafts()
            self.sync_edit_labels()
        is_pose = 'pose_json' in self.w.session.working_df
        if getattr(self,'_merge_session',None)!=(key,is_pose):
            self._merge_session = (key,is_pose)
            self.w.id_interpolate_between_check.setChecked(not is_pose)
        if self.w.edit_tabs.currentWidget() is self.w.interpolate_tab_widget:
            self.w.pose_endpoints.refresh()
        if not self.isVisible():
            return
        self.drag = None
        old = self.instance.currentData()
        self.instance.blockSignals(True)
        self.instance.clear()
        active = self.w.active_track_id
        selected = self.w.active_uid
        match = -1
        if 'pose_json' in self.w.session.working_df:
            for row in self.w.session.frame_rows(self.w.current_frame).to_dict('records'):
                if decode(row.get('pose_json')):
                    uid = str(row['_review_uid'])
                    if uid == selected or (match < 0 and active is not None and safe_int(row['track_id'], None) == active):
                        match = self.instance.count()
                    self.instance.addItem(f"#{row['track_id']}  {row['class']}", uid)
        if match < 0 and active is None:
            match = max(0, self.instance.findData(old))
        self.instance.setCurrentIndex(match)
        if self.copy_group and self.instance.currentData()!=self.copy_group[0]:
            self.end_copy_group()
        if self.advance_points and self.instance.currentData()!=self.placing_uid:
            self.advance_points = self.advance_frame = False
        self.instance.blockSignals(False)
        self.sync_nodes()

    def select_instance(self, *_):
        uid = self.instance.currentData()
        if self.copy_group and uid!=self.copy_group[0]:
            self.end_copy_group()
        if uid and uid != self.w.active_uid and not self.previewing():
            self.w.select_uid(uid)
        self.sync_nodes()

    def sync_nodes(self,*_):
        row = self.current()
        old = self.node.currentData()
        self.node.clear()
        self.point_roles = {}
        if row is not None:
            pose = decode(row['pose_json'])
            self.point_roles = self.labels(pose, 'roles')
            self.ensure_styles(self.point_roles.values())
            for key, label in self.labels(pose).items():
                self.node.addItem(label, key)
            self.node.setCurrentIndex(max(0, self.node.findData(old)))
        self.describe()

    def describe(self,*_):
        row = self.current()
        node = self.node.currentData()
        self.show_style(self.point_roles.get(node))
        text = tr('Open a pose result or use File → Import poses.')
        data = {}
        self.swap.setEnabled(bool(row is not None and len(decode(row['pose_json'])['nodes']) >= 2))
        for button in (self.remove, self.occlude, self.restore, self.lock):
            button.setEnabled(bool(node))
        if row is not None and node:
            data = decode(row['pose_json'])['nodes'][node]
            xy = '' if data['x'] is None else f"   {data['x']:.1f}, {data['y']:.1f}"
            text = tr('{point} · {origin} · {state}{xy}', point=node, origin=tr(data['origin']),
                      state=tr(data['state']), xy=xy)
            if data.get('score') is not None:
                text += f" · {data['score']:.3f}"
            flag = row.get('pose_review')
            if isinstance(flag,str) and flag:
                text += ' · '+flag
            if data.get('locked'):
                text += '   '+tr('Locked')
        self.node.setToolTip(text)
        self.lock.setText(tr('Unlock') if data.get('locked') else tr('Lock'))

    def change(self, action, target=None):
        row = self.current()
        key = self.node.currentData()
        if self.previewing():
            self.w.statusBar().showMessage(tr('Load the result before editing points.'), 5000)
            return
        if row is None or not key or self.w.playback_is_running():
            return
        if action is self.swap:
            self.swap_dialog = SwapPointsDialog(self, row)
            self.swap_dialog.open()
            return
        actions = {self.edit:'place',self.move:'move',self.lock:'lock',
                   self.remove:'remove',self.occlude:'occlude',self.restore:'restore'}
        coords = dict(x=target[0], y=target[1]) if target is not None else {}
        self.submit(str(row['_review_uid']), key, actions[action], self.w.reviewer_api.revision(), **coords)

    def submit(self, uid, node, action, revision, **args):
        try:
            self.w.reviewer_api.call('edit', kind='pose', revision=revision, allow_actions=True,
                                     uid=uid, node=node, action=action, **args)
        except (ValueError,RuntimeError) as exc:
            self.w.statusBar().showMessage(tr(str(exc)), 5000)
            return
        self.refresh()
        if self.advance_points and uid==self.placing_uid and action in ('place','remove','occlude'):
            i = self.node.findData(node)+1
            if i < self.node.count():
                self.node.setCurrentIndex(i)
            else:
                self.advance_points = False
                self.edit.setChecked(False)
                if self.advance_frame:
                    self.advance_frame = False
                    self.w.step_continuous_change_frame()
                    self.w.edit_tabs.setCurrentIndex(0)
                    self.w.set_change_edit_active(True)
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
            if not self.advance_points and hits and min(hits)[0]<16:
                _,uid,name = min(hits)
                if uid == self.instance.currentData():
                    self.select_instance()
                else:
                    self.instance.setCurrentIndex(self.instance.findData(uid))
                self.node.setCurrentIndex(self.node.findData(name))
            self.drag = (self.w.session,self.w.current_frame,self.instance.currentData(),self.node.currentData())
        else:
            if self.drag == (self.w.session,self.w.current_frame,self.instance.currentData(),self.node.currentData()):
                self.change(self.move if self.move.isChecked() else self.edit, target)
            self.drag = None
        return True

    def display_rows(self):
        w = self.w
        if self.previewing():
            return w.inference_preview_rows(w.current_frame)
        if 'pose_json' in w.session.working_df:
            rows = w.session.frame_rows(w.current_frame,drawable_only=True).to_dict('records')
            ctrl = w.tracking_controller
            preview = ctrl.curve_preview
            if hasattr(preview,'source_rows') and ctrl.buffer:
                from core.pose_edit import curve_preview_row
                try:
                    item = curve_preview_row(preview,w.current_frame,w.session.width,w.session.height)
                except ValueError:
                    item = None
                if item:
                    rows = [r for r in rows if r['track_id']!=ctrl.buffer.track_id]+[item]
            elif w.apply_change_btn.isChecked() and getattr(w.canvas,'pending_box',None):
                from core.pose_edit import transform
                for row in rows:
                    if row['track_id']==w.active_track_id:
                        try:
                            row.update(transform(row,w.canvas.pending_box,self.geometry_mode,w.session.width,w.session.height))
                        except ValueError:
                            pass
            return rows
        return ()

    def display_options(self, profiles):
        checks = {k: getattr(self, k).isChecked() for k in ('points', 'edges', 'names', 'scores', 'arrow')}
        return dict(checks, layouts=self.layouts, profiles=profiles, styles=self.styles, arrow_style=self.arrow_style)

    def export_options(self):
        from urllib.parse import unquote
        if 'pose_json' not in self.w.session.working_df or not any(
                c.isChecked() for c in (self.points, self.edges, self.names, self.scores, self.arrow)):
            return None
        # Freeze independent values. The export process never reads GUI settings or preview state.
        from copy import deepcopy
        self.ensure_styles({unquote(k.split('/')[1]) for k in self.w.settings.allKeys()
                            if k.startswith('pose_styles/') and k.count('/') == 2})
        return deepcopy(self.display_options(profiles_for(self.w, self.w.session.metadata)))

    def paint(self,painter):
        w = self.w
        options = None
        if self.ghost:
            painter.save()
            painter.setOpacity(.45)
            pose_overlay.draw_pose(painter,decode(self.ghost['pose_json']),'',lambda x,y:pixel(w.canvas,x,y),
                                   self.display_options(self.profiles()))
            painter.restore()
        for row in self.display_rows():
            pose = decode(row.get('pose_json'))
            if not pose:
                continue
            if options is None:
                options = self.display_options(self.profiles())
            self.ensure_styles(pose_overlay.labels(pose, options['profiles'], 'roles').values())
            pose_overlay.draw_pose(painter, pose, row.get('pose_review'), lambda x,y: pixel(w.canvas,x,y), options)
            if self.highlight and str(row.get('_review_uid')) == self.highlight[0]:
                for tag, name, color in zip('AB', self.highlight[1:], ('#ffce3c', '#3ddcff')):
                    node = pose['nodes'].get(name)
                    if node and node['x'] is not None:
                        pos = pixel(w.canvas, node['x'], node['y'])
                        painter.setBrush(Qt.NoBrush)
                        painter.setPen(QPen(QColor(color), 2))
                        painter.drawEllipse(pos, 11, 11)
                        painter.drawText(pos + QPointF(-5, -15), tag)
