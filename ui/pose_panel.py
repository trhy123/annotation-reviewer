"""Pose overlay and single-instance edits through the normal Reviewer command path."""
import json
from pathlib import Path
from PySide6.QtCore import QEvent, Qt, QPointF, QProcess, QSignalBlocker
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QSizePolicy, QWidget
from app.i18n import tr
from core.pose import decode, point, node_roles
from ui.pose_profiles import PointNamesDialog, profiles_for
from core.reviewer_core import safe_int
from ui.widgets import QCheckBox, QComboBox, QLabel, QDialog, QLineEdit, CompactTextButton
from ui.region_panel import pixel
from ui.pose_styles import direction_style, point_style, write_style
from ui.pose_links import PoseLinksDialog, SwapPointsDialog
from rendering import pose_overlay
from rendering.marker_symbols import draw_coordinate_marker


from ui.pose_edit import PoseEditMixin


def current_pose_flags(rows, metadata, height, cache=None):
    """Derive warnings from current kept annotations, preserving the history of actions."""
    from math import dist
    from core.pose import front
    from core.reviewer_core import bool_keep_mask
    from core.inference_roi import Region
    from inference.postprocess.pose import delta, pose_group
    config = metadata.get('postprocess_config') or {}
    params = config.get('parameters') or {}
    threshold = params.get('POSE_MIN_SCORE',.5)
    profiles = metadata.get('pose_profiles') or {}
    roi = metadata.get('inference_roi') or {}
    region = None
    arenas = (config.get('modules') or {}).get('pose_two_arenas')
    if roi.get('enabled') and arenas:
        video = roi['video']
        region = Region(roi,video['width'],video['height'],profiles)
    flags = {}
    status = rows.get('pose_review',['']*len(rows))
    if 'pose_json' not in rows:
        return {i:set(s.split(',')) for i,s in enumerate(status) if isinstance(s,str) and s}
    # Reuse only decoded geometry across revisions. Membership and neighbours can
    # change on a delete, ID edit or ROI change, even with untouched keypoints.
    previous = cache.copy() if cache is not None else {}
    if cache is not None:
        cache.clear()
    kept = bool_keep_mask(rows).to_numpy()
    groups = {}
    checks = (config.get('modules') or {}).get('pose_checks',True)
    def measure(value):
        pose = decode(value)
        nodes = pose.get('nodes')
        if not nodes:
            return None
        roles = node_roles(pose,profiles)
        axis = (roles.get('thorax'),roles.get('head'))
        center,head = (point(pose,k,threshold) for k in axis)
        issues = []
        if any(point(pose,k) is None for k in nodes):
            issues.append('missing_point')
        if any(point(pose,k) and not point(pose,k,threshold) for k in nodes):
            issues.append('low_score')
        if center and head and dist(center,head)<params.get('POSE_MIN_FRONT_PX',20.):
            issues.append('short_axis')
        if any(v.get('origin')=='interpolated' for v in nodes.values()):
            issues.append('interpolated')
        return axis,front(pose,threshold,axis),tuple(issues),center

    values = zip(rows['frame'],rows['track_id'],rows['class'],rows.get('x',[None]*len(rows)),
                 rows['y'],rows['pose_json'],status)
    detected = rows['detected'].to_numpy() if 'detected' in rows else None
    for i,(f,track,cls,x,y,value,s) in enumerate(values):
        if not kept[i]:
            continue
        actions = set(s.split(',')) if isinstance(s,str) else set()
        issues = actions.intersection(('interpolated','reselected'))
        result = previous[value] if value in previous else measure(value)
        if result and cache is not None:
            cache[value] = result
        if result:
            axis,angle,derived,center = result
            if checks:
                issues.update(derived)
                if detected is None or detected[i]==1:
                    key = pose_group(region,track,x,y,value,height if arenas else None,center,f)
                    groups.setdefault((cls,key,axis,f),[]).append((i,angle))
            elif 'interpolated' in derived:
                issues.add('interpolated')
        if issues or actions-{'','manual','model'}:
            flags[i] = issues
    for (cls,key,axis,f),items in groups.items():
        if len(items)>1:
            for i,_ in items:
                flags.setdefault(i,set()).add('multiple')
            continue
        following = groups.get((cls,key,axis,f+1))
        if following and len(following)==1:
            i,a = items[0]
            j,b = following[0]
            if a is not None and b is not None and delta(a,b)>params.get('POSE_TURN_DEG',120.):
                flags.setdefault(i,set()).add('turn')
                flags.setdefault(j,set()).add('turn')
    return flags


class PosePanel(PoseEditMixin, QWidget):
    display_flags = ('points', 'edges', 'arrow', 'names', 'scores')

    def __init__(self, window):
        super().__init__()
        self.w = window
        self.reset_edit_options()
        self.drag = self.drag_xy = None
        self.styles = {}
        self.point_roles = {}
        self.highlight = None
        self.layouts = {key: links for key in window.settings.allKeys()
                        if key.startswith('pose_display/links/') and
                        (links := pose_overlay.read_links(key, window.settings.value(key)))}
        layout = QGridLayout(self)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(3)
        for index in range(3):
            layout.setRowStretch(index,1)
        self.points = QCheckBox(tr('Keypoints'))
        self.edges = QCheckBox(tr('Skeleton'))
        self.arrow = QCheckBox(tr('Direction'))
        self.arrow_style = direction_style(window.settings)
        self.arrow_btn = CompactTextButton(tr('Arrow style'))
        self.arrow_btn.clicked.connect(self.edit_arrow)
        window.pose_display_layout.addWidget(self.arrow_btn, 2, 2)
        self.definitions = CompactTextButton(tr('Keypoint definitions'))
        self.definitions.clicked.connect(self.open_definitions)
        window.pose_display_layout.addWidget(self.definitions, 2, 0)
        self.links = CompactTextButton(tr('Skeleton and direction'))
        self.links.clicked.connect(self.open_links)
        window.pose_display_layout.addWidget(self.links, 2, 1)
        self.names = QCheckBox(tr('Point names'))
        self.scores = QCheckBox(tr('Point confidence'))
        for i, name in enumerate(self.display_flags):
            check = getattr(self,name)
            key = 'pose_display/'+name
            check.setChecked(window.settings.value(key,i<3,type=bool))
            check.toggled.connect(lambda checked,k=key: self.set_display(k,checked))
            window.pose_display_layout.addWidget(check, i // 3, i % 3)
        missing = {k: v for k, v in self.display_settings().items() if not window.settings.contains(k)}
        if missing:
            for key, value in missing.items():
                window.settings.setValue(key, value)
            window.settings.sync()
        self.instance = QComboBox()
        self.node = QComboBox()
        self.node.setProperty('translateChoices', False)
        self.edit = QCheckBox(tr('Edit'))
        self.move = QCheckBox(tr('Move all'))
        self.move.toggled.connect(lambda checked: self.edit.setChecked(True) if checked else None)
        self.edit.toggled.connect(lambda checked: self.move.setChecked(False) if not checked else None)
        self.edit.toggled.connect(self.end_copy_group)
        self.edit.setToolTip(tr('Drag a point to move it. Select a missing point by name, then click to place it.'))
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
        self.add.clicked.connect(self.options)
        selection.addWidget(self.add)
        selection.addWidget(self.instance, 6)
        selection.addWidget(self.node, 5)
        selection.addWidget(self.edit)
        selection.addWidget(self.move)
        layout.addLayout(selection, 0, 0, 1, 5)
        for i, button in enumerate((self.swap, self.remove, self.occlude, self.restore, self.lock)):
            layout.addWidget(button, 1, i)
            button.clicked.connect(lambda checked=False,b=button:self.change(b))
        self.external_db = self.external_source = self.external_path = None
        self.issue = QComboBox()
        self.flag_styles = {
            'missing_point':((222,62,56),10), 'low_score':((208,118,37),10), 'short_axis':((234,143,23),10),
            'turn':((145,78,196),10), 'multiple':((0,125,179),15),
            'reselected':((0,145,115),15), 'interpolated':((76,164,52),15)}
        self.issue_labels = {}
        for key,label in [('','All pose flags'),('missing_point','Missing point'),('low_score','Low point confidence'),('short_axis','Short axis'),
                          ('turn','Abrupt turn'),('multiple','Multiple candidates'),('reselected','Reselected'),
                          ('interpolated','Interpolated')]:
            self.issue_labels[key] = label
            self.issue.addItem(tr(label) + ' (0)', key)
            if key:
                swatch=QPixmap(12,12)
                swatch.fill(QColor(*self.flag_styles[key][0]))
                self.issue.setItemIcon(self.issue.count()-1,QIcon(swatch))
        self.issue.currentIndexChanged.connect(window.update_tracking_timeline)
        self.previous = CompactTextButton(tr('Previous ({n})', n=0))
        self.next = CompactTextButton(tr('Next ({n})', n=0))
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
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
        self.node.currentIndexChanged.connect(self.node_selected)
        self.move.toggled.connect(self.node_selected)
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
            self.w.statusBar().showMessage(tr('Open a pose result or use File → Import.'), 5000)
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

    def display_settings(self):
        values = {'pose_display/'+name:int(getattr(self,name).isChecked()) for name in self.display_flags}
        values.update({'pose_display/direction/'+k:v for k,v in self.arrow_style.items()})
        return values

    def restore_display(self, settings):
        for i,name in enumerate(self.display_flags):
            check = getattr(self,name)
            with QSignalBlocker(check):
                check.setChecked(settings.value('pose_display/'+name,i<3,type=bool))
        self.arrow_style = direction_style(settings)

    def set_display(self, key, checked):
        self.w.settings.setValue(key,int(checked))
        self.sync_display_defaults()
        self.w.canvas.update()

    def sync_display_defaults(self):
        self.w.settings.sync()
        self.w.schedule_settings_dirty_state()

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
            self.sync_display_defaults()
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

    def flag_ranges(self):
        from core.reviewer_core import contiguous_ranges
        rows = self.w.session.working_df
        meta = self.w.session.metadata
        settings = (id(self.w.session),repr(meta.get('pose_profiles')),repr(meta.get('postprocess_config')))
        if getattr(self,'_geometry_key',None)!=settings:
            self._geometry_key,self._geometry_cache = settings,{}
        key = (id(rows),self.w._annotation_revision,len(rows),settings,id(meta.get('inference_roi')))
        if getattr(self,'_flags_key',None)!=key:
            frames = {self.issue.itemData(i):set() for i in range(1,self.issue.count())}
            self._row_flags = {}
            if 'pose_json' in rows or 'pose_review' in rows:
                for i,issues in current_pose_flags(rows,meta,self.w.session.height,self._geometry_cache).items():
                    self._row_flags[rows.index[i]] = issues
                    for issue in issues:
                        if issue in frames:
                            frames[issue].add(int(rows['frame'].iat[i]))
            self._flags = {flag:contiguous_ranges(sorted(values)) for flag,values in frames.items() if values}
            self._flag_frames = {k:sorted(values) for k,values in frames.items()}
            self._flag_frames[''] = sorted(set().union(*frames.values()))
            self._flags_key = key
            from app.i18n import bind_text
            for i in range(self.issue.count()):
                k = self.issue.itemData(i)
                text = tr(self.issue_labels[k]) + f' ({len(self._flag_frames[k])})'
                self.issue.setItemText(i, text)
                bind_text(self.issue, ('choice', i), text, lambda combo, value, i=i: combo.setItemText(i,value),
                          lambda combo, i=i: combo.itemText(i))
        issue = self.issue.currentData()
        from bisect import bisect_left, bisect_right
        ids = self._flag_frames.get(issue, ())
        frame = self.w.current_frame
        for button, label, n in ((self.previous, 'Previous ({n})', bisect_left(ids,frame)),
                                 (self.next, 'Next ({n})', len(ids)-bisect_right(ids,frame))):
            if button.property('flagCount') != n:
                button.setProperty('flagCount', n)
                button.setText(tr(label,n=n))
                button.setEnabled(n > 0)
        return {k:v for k,v in self._flags.items() if not issue or k==issue}

    def flag_bands(self):
        return [(ranges,*self.flag_styles[key]) for key,ranges in self.flag_ranges().items()]

    def jump(self, forward):
        current = self.w.current_frame
        candidates = []
        for ranges in self.flag_ranges().values():
            for start,end in ranges:
                if forward and end>current:
                    candidates.append(max(start,current+1))
                elif not forward and start<current:
                    candidates.append(min(end,current-1))
        if candidates:
            self.w.seek_frame(min(candidates) if forward else max(candidates),preserve_playback=False)
            return
        self.w.statusBar().showMessage(tr('No further pose flags.'), 5000)

    def previewing(self):
        lab = getattr(getattr(self.w, 'inference_ui', None), 'lab', None)
        return ((lab and lab.active()) or getattr(self.w,'_raw_preview_cache',None)
                or getattr(self.w,'temporary_inference_rows_by_frame', None))

    def detach(self):
        if self.external_db is not None:
            self.external_db.close()
        self.external_db = self.external_source = self.external_path = None

    def attach(self, source, output):
        import sqlite3
        db = sqlite3.connect(Path(output).resolve().as_uri() + '?mode=ro', uri=True)
        if self.w.manual_track_path:
            self.w.close_current_manual_track()
        self.detach()
        self.external_db, self.external_source, self.external_path = db, Path(source), Path(output)
        self.w.update_file_panel()
        self.w.canvas.update()

    def open_import(self, source=None, *, boris=False):
        if not hasattr(self, 'import_dialog'):
            dialog = self.import_dialog = QDialog(self.w)
            dialog.setWindowTitle(tr('Import annotations'))
            grid = QGridLayout(dialog)
            grid.setColumnStretch(1, 1)
            grid.addWidget(QLabel(tr('Source file:')), 0, 0, alignment=Qt.AlignLeft)
            self.source = QLineEdit()
            self.source.setPlaceholderText(tr('Select a Tracker, NPZ, CSV, SLP or BORIS file'))
            self.pick_source = CompactTextButton(tr('Select'))
            self.pick_source.clicked.connect(self.choose_source)
            grid.addWidget(self.source, 0, 1)
            grid.addWidget(self.pick_source, 0, 2)
            grid.addWidget(QLabel(tr('Source type:')), 1, 0, alignment=Qt.AlignLeft)
            self.import_format = QComboBox()
            self.import_format.add_translated_item(tr('Tracker project or table (.trk, .csv, .txt, .tsv)'), 'tracker')
            self.import_format.add_translated_item(tr('SLEAP project (.slp)'), 'slp')
            self.import_format.add_translated_item(tr('Pose CSV (frame0, box, keypoints)'), 'csv')
            self.import_format.add_translated_item(tr('Pose NPZ sequence (000000.npz)'), 'npz')
            self.import_format.add_translated_item(tr('BORIS events (.boris)'), 'boris')
            self.import_format.setToolTip(tr('Detected from the source. Select another format to override.'))
            self.detect_format = CompactTextButton(tr('Detect again'))
            self.detect_format.clicked.connect(self.detect_source)
            grid.addWidget(self.import_format, 1, 1)
            grid.addWidget(self.detect_format, 1, 2)
            self.output_label = QLabel(tr('SQLite file:'))
            self.output = QLineEdit()
            self.output.setPlaceholderText(tr('Create a new result'))
            self.pick_output = CompactTextButton(tr('Save as'))
            self.pick_output.clicked.connect(self.choose_output)
            grid.addWidget(self.output_label, 3, 0, alignment=Qt.AlignLeft)
            grid.addWidget(self.output, 3, 1)
            grid.addWidget(self.pick_output, 3, 2)
            self.boris_label = QLabel(tr('Observation:'))
            self.boris_observation = QComboBox()
            self.boris_observation.setProperty('translateChoices',False)
            self.boris_observation.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
            self.boris_alignment = QComboBox()
            self.boris_alignment.add_translated_item(tr('Event time'), 'time')
            self.boris_alignment.add_translated_item(tr('Frame index'), 'frame')
            grid.addWidget(self.boris_label, 2, 0, alignment=Qt.AlignLeft)
            grid.addWidget(self.boris_observation, 2, 1)
            grid.addWidget(self.boris_alignment, 2, 2)
            self.boris_observation.currentIndexChanged.connect(self.preview_boris)
            self.boris_alignment.currentIndexChanged.connect(self.preview_boris)
            self.import_hint = QLabel()
            self.import_hint.setWordWrap(True)
            self.import_hint.setFixedHeight(self.import_hint.fontMetrics().lineSpacing() * 2 + 4)
            grid.addWidget(self.import_hint, 4, 0, 1, 3)
            self.convert = CompactTextButton(tr('Import'))
            self.convert.clicked.connect(self.import_poses)
            self.report = QLabel()
            self.report.setTextFormat(Qt.PlainText)
            self.report.setWordWrap(True)
            self.report.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self.report.setFixedHeight(self.report.fontMetrics().lineSpacing() * 3 + 4)
            grid.addWidget(self.report, 5, 0, 1, 2)
            grid.addWidget(self.convert, 5, 2)
            for label in (self.import_hint,self.report):
                label.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
            metrics = self.convert.fontMetrics()
            width = max(metrics.horizontalAdvance('Convert and import')+32,
                        metrics.horizontalAdvance(tr('Convert and import'))+32,
                        self.boris_alignment.sizeHint().width(),self.detect_format.sizeHint().width())
            for button in (self.pick_source,self.detect_format,self.boris_alignment,self.pick_output,self.convert):
                button.setFixedWidth(width)
            self.source.textChanged.connect(self.source_changed)
            self.import_format.currentIndexChanged.connect(self.import_format_changed)
            self.import_format_changed()
            dialog.setFixedSize(max(660,dialog.sizeHint().width()), dialog.sizeHint().height())
        if self.convert.isEnabled():
            self.report.setText('')
            path = source or self.external_source or self.w.manual_track_path
            if boris:
                if self.import_format.currentData()!='boris':
                    self.source.clear()
                    self.import_format.setCurrentIndex(self.import_format.findData('boris'))
                self.load_boris()
            elif path:
                self.source.setText(str(path))
                self.detect_source()
            elif self.import_format.currentData()=='boris':
                self.load_boris()
        self.import_dialog.open()

    def source_changed(self, text):
        self.output.clear()
        self.detect_source()

    def detect_source(self):
        from inference.pose_import import source_format
        kind = source_format(self.source.text().strip())
        with QSignalBlocker(self.import_format):
            self.import_format.setCurrentIndex(self.import_format.findData(kind))
        self.import_format_changed()

    def import_format_changed(self):
        self.report.clear()
        kind = self.import_format.currentData()
        boris = kind=='boris'
        pose = kind not in ('tracker','boris')
        for widget in (self.output_label, self.output, self.pick_output):
            widget.setEnabled(pose)
        for widget in (self.boris_label,self.boris_observation,self.boris_alignment):
            widget.setEnabled(boris)
        if boris:
            self.output.clear()
            self.output.setPlaceholderText(tr('No conversion required'))
            self.convert.setText(tr('Import reference'))
            self.import_hint.setText(tr('Read-only reference in Edit → Events. Use Event types → Match BORIS to add selected events.'))
            self.load_boris()
            return
        with QSignalBlocker(self.boris_observation):
            self.boris_observation.clear()
        self.boris_project = None
        source = Path(self.source.text().strip())
        if not pose:
            self.output.clear()
        elif source.name and not self.output.text():
            self.output.setText(str(source.with_suffix('.sqlite')))
        self.output.setPlaceholderText(tr('Create a new result') if pose else tr('No conversion required'))
        self.convert.setText(tr('Convert and import') if pose else tr('Import'))
        self.import_hint.setText(
            tr('Creates a new SQLite file and opens a read-only overlay. To edit it, open the new file as an annotation.')
            if pose else tr('Opens a read-only Tracker overlay. Use Match to align the tracks.'))

    def choose_source(self):
        source, _ = QFileDialog.getOpenFileName(self.import_dialog, tr('Import annotations'), self.source.text(),
                                                'Annotations (*.trk *.txt *.tsv *.npz *.csv *.slp *.boris);;Tracker (*.trk *.csv *.txt *.tsv);;Pose (*.npz *.csv *.slp);;BORIS (*.boris)')
        if source:
            self.source.setText(source)

    def choose_output(self):
        output, _ = QFileDialog.getSaveFileName(self.import_dialog, tr('Create a new result'),
                                                self.output.text(), 'SQLite (*.sqlite)')
        if output:
            self.output.setText(output)

    def load_boris(self):
        from core.boris import load_project, media_name
        video = Path(self.w.session.video_path or '').name.casefold()
        combo = self.boris_observation
        self.boris_project = None
        with QSignalBlocker(combo):
            combo.clear()
            try:
                project = load_project(Path(self.source.text().strip()))
                matches = []
                for key, obs in project['observations'].items():
                    name = media_name(obs)
                    if name:
                        if name.casefold() == video:
                            matches.append(combo.count())
                        combo.addItem(f'{key} · {name}', key)
                self.boris_project = project
                combo.setCurrentIndex(matches[0] if len(matches)==1 else -1)
            except (OSError, TypeError, ValueError, AttributeError) as exc:
                self.report.setText(tr(str(exc)) if self.source.text().strip() else tr('Select a BORIS project.'))
                return
        self.preview_boris()

    def preview_boris(self):
        from core.boris import read_events, media_name
        w = self.w
        self.report.clear()
        key = self.boris_observation.currentData()
        if not w.session.video_path:
            self.report.setText(tr('Open a video first.'))
            return
        if not self.boris_project or key is None:
            self.report.setText(tr('Select a matching single-video observation.'))
            return
        if w.video_index_pending():
            self.report.setText(tr('Wait for video indexing and click Detect again.'))
            return
        total = w.session.total_frames
        if not total or not w.session.fps:
            self.report.setText(tr('Open a video first.'))
            return
        end = w.frame_elapsed_seconds(total)
        duration = end + (end-w.frame_elapsed_seconds(total-1) if total>1 else 1/w.session.fps)
        try:
            events, differences = read_events(self.boris_project, key, self.source.text().strip(),
                total=total, duration=duration, to_frame=w.elapsed_seconds_to_frame,
                by_frame=self.boris_alignment.currentData()=='frame')
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
            self.report.setText(tr(str(exc)))
            return
        media = media_name(self.boris_project['observations'][key])
        warning = '' if media.casefold()==Path(w.session.video_path).name.casefold() else tr('Different filename. Verify the video before importing.')+' '
        self.report.setText(warning + tr('{v0} reference events · {v1} frame/time differences',
            v0=len(events), v1=differences))
        return events

    def import_boris(self):
        events = self.preview_boris()
        if events:
            self.w.set_boris_reference(events)
            self.import_dialog.accept()
            self.w.command_mode_tabs.setCurrentWidget(self.w.edit_tab_widget)
            self.w.edit_tabs.setCurrentWidget(self.w.events_tab_widget)

    def import_poses(self):
        video = self.w.session.video_path
        kind = self.import_format.currentData()
        if kind == 'boris':
            self.import_boris()
            return
        if kind == 'tracker':
            path = Path(self.source.text().strip())
            if path.is_file() and path.suffix.lower() in ('.trk', '.csv', '.tsv', '.txt'):
                self.import_dialog.accept()
                self.w.remember_dir("paths/last_trk_dir", str(path))
                self.w.open_manual_track_with_metadata_dialog(path)
            else:
                self.report.setText(self.source.placeholderText())
            return
        if not video or not Path(video).is_file():
            self.report.setText(tr('Open a video first.'))
            return
        source, output = self.source.text().strip(), self.output.text().strip()
        if not Path(source).is_file():
            self.report.setText(self.source.placeholderText())
            return
        if not output or Path(output).suffix.lower() != '.sqlite' or Path(output).exists():
            self.report.setText(tr('Choose a new filename.'))
            return
        try:
            program,args = self.w.inference_worker_command()
        except ValueError as exc:
            self.report.setText(str(exc))
            return
        proc = QProcess(self)
        session = self.w.session
        controls = (self.source, self.output, self.pick_output, self.pick_source, self.import_format, self.detect_format)
        for control in controls:
            control.setEnabled(False)
        self.convert.setEnabled(False)
        self.report.setText(tr('Importing poses…'))
        from ui.reviewer_workflows import job_start, job_end
        job = job_start(self.w,'pose_import',proc.kill,output)
        def finish(code):
            if not code and Path(output).is_file():
                job_end(self.w,job,'completed')
                self.report.setText(tr('Open result')+' · '+output)
                if session is self.w.session and video==session.video_path:
                    self.attach(source,output)
                    self.import_dialog.accept()
            else:
                message = bytes(proc.readAllStandardOutput() or proc.readAllStandardError())
                status = 'cancelled' if job.get('status')=='cancel_requested' else 'failed'
                job_end(self.w,job,status)
                self.report.setText(message.decode('utf8','replace')[-500:] or proc.errorString())
            for control in controls:
                control.setEnabled(True)
            self.convert.setEnabled(True)
            proc.deleteLater()
        proc.errorOccurred.connect(lambda error: finish(1) if error==QProcess.FailedToStart else None)
        proc.finished.connect(finish)
        proc.start(program,[*args,'--video',str(video),'--import-pose',source,'--pose-format',kind,'--pose-output',output])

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
        self.flag_ranges()
        key = (self.w.session,getattr(self.w,'_document_load_generation',0))
        if key!=self.edit_session:
            self.reset_edit_options()
            self.w.pose_endpoints.clear_drafts()
            self.sync_edit_labels()
        is_pose = 'pose_json' in self.w.session.working_df
        if getattr(self,'_merge_session',None)!=(key,is_pose):
            self._merge_session = (key,is_pose)
            self.w.id_interpolate_between_check.setChecked(not is_pose)
        if self.w.edit_tabs.currentWidget() is self.w.interpolate_tab_widget:
            self.w.pose_endpoints.refresh()
        self.w.update_pose_trajectory()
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
        cleared = self.node.count()>0 and self.node.currentIndex()<0
        block = QSignalBlocker(self.node)
        self.node.clear()
        self.point_roles = {}
        if row is not None:
            pose = decode(row['pose_json'])
            self.point_roles = self.labels(pose, 'roles')
            self.ensure_styles(self.point_roles.values())
            for key, label in self.labels(pose).items():
                self.node.addItem(label, key)
            self.node.setCurrentIndex(-1 if cleared and not self.reference else max(0, self.node.findData(self.reference or old)))
        block.unblock()
        self.describe()

    def describe(self,*_):
        row = self.current()
        node = self.node.currentData()
        self.show_style(self.point_roles.get(node))
        text = tr('Open a pose result or use File → Import.')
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
                text += f" · {data['score']:.2%}"
            if self._row_flags.get(row.name):
                labels = {self.issue.itemData(i): self.issue.itemText(i) for i in range(1,self.issue.count())}
                active = self._row_flags.get(row.name,set())
                flags = [k for k in labels if k in active]
                if flags:
                    text += ' · '+', '.join(labels.get(k,k) for k in flags)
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
            applied = self.w.reviewer_api.call('edit', kind='pose', revision=revision, allow_actions=True,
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
        return applied

    def node_selected(self, *_):
        if self.isVisible() and self.node.currentData() and self.current() is not None:
            self.pick_reference(self.current(),self.node.currentData(),self.move.isChecked())

    def pick_reference(self,row,key=None,whole=False):
        w = self.w
        tid = safe_int(row.get('track_id'),None)
        if str(row['_review_uid'])!=w.active_uid or len(w.selected_track_ids)>1:
            w.select_uid(str(row['_review_uid']))
        if tid is not None and w.parse_id_text(w.id_edit.text())!={tid}:
            w.set_id_edit_text({tid},force=True)
        self.reference = key
        self.curve_scope = ('whole' if whole else 'point') if key else (
            'box' if self.curve_scope=='box' else 'whole')
        w.update_pose_trajectory()
        if self.isVisible() and self.instance.currentData()!=w.active_uid:
            self.refresh()
        if self.node.count():
            with QSignalBlocker(self.node):
                self.node.setCurrentIndex(self.node.findData(key) if key else -1)
            if self.isVisible():
                self.describe()
        self.sync_reference_fields(row)
        w.canvas.update()

    def sync_reference_fields(self,row):
        w = self.w
        if row is None:
            return
        w.set_box_fields_from_box(row)
        if self.reference:
            xy = point(decode(row.get('pose_json')),self.reference)
            for i,edit in enumerate((w.x_edit,w.y_edit)):
                edit.setText(f'{xy[i]:.3f}'.rstrip('0').rstrip('.') if xy else '')
                edit.setCursorPosition(0)
        if w.apply_change_btn.isChecked():
            w.update_change_preview()

    def drag_position(self, obj, pos):
        return obj.widget_to_source_float(pos,allow_outside=True)

    def eventFilter(self,obj,event):
        w = self.w
        if obj is not w.canvas or event.type() not in (QEvent.MouseButtonPress,QEvent.MouseButtonRelease,QEvent.MouseMove):
            return False
        if event.type()==QEvent.MouseMove:
            if self.drag and self.drag[4]:
                try:
                    self.drag_xy = self.drag_position(obj,event.position())
                except ValueError:
                    self.drag_xy = None
                obj.update()
            return self.drag is not None
        if event.button()!=Qt.LeftButton:
            return False
        box_page = w.edit_tabs.currentIndex()==0 and w.edit_tabs.isVisible()
        if (not w.edit_tabs.isVisible() or 'pose_json' not in w.session.working_df
                or w.playback_is_running() or self.previewing() or obj.draw_mode
                or not obj.overlay_display_enabled or obj.marker_pick_active or obj.allow_outside_click
                or w.tracking_controller.curve_preview is not None):
            self.drag = None
            return False
        try:
            target = self.drag_position(obj,event.position())
        except ValueError:
            dragging = self.drag is not None
            self.drag = self.drag_xy = None
            if dragging:
                obj.update()
            return dragging
        if event.type()==QEvent.MouseButtonRelease:
            if self.drag is None:
                return False
            frame,uid,name,start,action,revision,repeat = self.drag
            self.drag = self.drag_xy = None
            obj.update()
            if frame!=w.current_frame or uid!=w.active_uid:
                return True
            moved = start is None or (start-event.position()).manhattanLength()>3
            if repeat and not moved:
                row=w.session.row_by_uid(uid)
                if row is not None:
                    self.pick_reference(row)
            elif action and moved:
                if self.submit(uid,name,action,revision,x=target[0],y=target[1]) and not self.advance_points:
                    self.sync_reference_fields(w.session.row_by_uid(uid))
            return True
        if event.modifiers():
            return False
        self.drag_xy = None
        editing = self.edit.isChecked() if self.isVisible() else box_page and w.apply_change_btn.isChecked()
        current = self.current() if self.isVisible() else w.current_active_row()
        name = self.node.currentData() if self.isVisible() else self.reference
        # A missing point has no hit area. Keep click-to-place for this case and sequential input.
        if editing and current is not None and name:
            nodes = decode(current.get('pose_json')).get('nodes',{})
            if name in nodes and (self.advance_points or nodes[name]['x'] is None):
                self.drag = (w.current_frame,str(current['_review_uid']),name,None,'place',w.reviewer_api.revision(),False)
                return True
        hits = []
        if self.points.isChecked():
            for row in w.session.frame_rows(w.current_frame,drawable_only=True).to_dict('records'):
                pose = decode(row.get('pose_json'))
                for key in pose.get('nodes',{}):
                    pt = point(pose,key)
                    if pt:
                        dist = pixel(obj,*pt)-event.position()
                        hits.append((dist.x()**2+dist.y()**2,row,key))
        hit = min(hits,default=None,key=lambda item:item[0])
        if hit and hit[0] <= 12**2:
            _,row,name = hit
            whole = (self.move.isChecked() if self.isVisible() else
                     self.curve_scope=='whole' and self.reference==name and w.active_uid==str(row['_review_uid']))
            repeat = self.reference==name and w.active_uid==str(row['_review_uid']) and len(w.selected_track_ids)<=1
            self.pick_reference(row,name,whole)
            action = ('move' if whole else 'place') if editing else None
            self.drag = (w.current_frame,str(row['_review_uid']),name,event.position(),action,w.reviewer_api.revision(),repeat)
            return True
        if obj.hit_pending_handle(event.position().toPoint()) is not None:
            return False
        if not (self.isVisible() or box_page or w.edit_tabs.currentWidget() is w.trajectory_panel):
            return False
        boxes = w.session.hit_test(w.current_frame,*target)
        if boxes:
            row = w.session.row_by_uid(str(boxes[0]['uid']))
            if row is not None and decode(row.get('pose_json')):
                self.pick_reference(row)
                return True
        if self.reference:
            self.reference = None
            if self.curve_scope=='point':
                self.curve_scope = 'whole'
            w.update_pose_trajectory()
            self.node.setCurrentIndex(-1)
            self.sync_reference_fields(current)
        return False

    def display_rows(self, *, exporting=False):
        w = self.w
        if not exporting and self.previewing():
            return w.inference_preview_rows(w.current_frame)
        rows = []
        if self.external_db is not None:
            external = self.external_db.execute('SELECT pose_json FROM reviewed_detections WHERE frame=?',
                                                (w.current_frame,))
            rows.extend({'pose_json': r[0]} for r in external)
        if 'pose_json' in w.session.working_df:
            rows.extend(w.session.frame_rows(w.current_frame,drawable_only=True).to_dict('records'))
            if exporting:
                return rows
            if self.drag and self.drag_xy:
                from core.pose import edit_point
                frame,uid,name,_,action,_,_ = self.drag
                for row in rows:
                    if frame==w.current_frame and uid==row.get('_review_uid'):
                        try:
                            row.update(edit_point(row,name,action,*self.drag_xy,w.session.width,w.session.height))
                        except ValueError:
                            pass
                return rows
            ctrl = w.tracking_controller
            preview = ctrl.curve_preview
            if hasattr(preview,'source_rows') and ctrl.buffer:
                from core.pose_edit import curve_preview_row
                try:
                    item = curve_preview_row(preview,w.current_frame,w.session.width,w.session.height)
                except ValueError:
                    item = None
                if item:
                    rows = [r for r in rows if r.get('track_id')!=ctrl.buffer.track_id]+[item]
            elif w.apply_change_btn.isChecked() and getattr(w.canvas,'pending_box',None):
                from core.pose_edit import transform
                for row in rows:
                    if 'track_id' in row and row['track_id']==w.active_track_id:
                        try:
                            row.update(transform(row,w.canvas.pending_box,self.box_transform(),w.session.width,w.session.height))
                        except ValueError:
                            pass
        ctrl = getattr(w,'tracking_controller',None)
        if not exporting and ctrl and ctrl.buffer and ctrl.points.active:
            buf = ctrl.buffer
            pending = buf.rows.get(w.current_frame)
            if pending or w.current_frame in buf.deleted:
                rows = [r for r in rows if r.get('track_id')!=buf.track_id]
                if pending:
                    rows.append(pending)
        return rows

    def display_options(self, profiles):
        checks = {k: getattr(self, k).isChecked() for k in self.display_flags}
        return dict(checks, layouts=self.layouts, profiles=profiles, styles=self.styles, arrow_style=self.arrow_style)

    def export_options(self):
        from urllib.parse import unquote
        if ('pose_json' not in self.w.session.working_df and not self.external_path) or not any(
                c.isChecked() for c in (self.points, self.edges, self.names, self.scores, self.arrow)):
            return None
        # Freeze independent values. The export process never reads GUI settings or preview state.
        from copy import deepcopy
        self.ensure_styles({unquote(k.split('/')[1]) for k in self.w.settings.allKeys()
                            if k.startswith('pose_styles/') and k.count('/') == 2})
        options = deepcopy(self.display_options(profiles_for(self.w, self.w.session.metadata)))
        if self.external_path:
            options['external_path'] = str(self.external_path)
        return options

    def paint(self,painter, *, exporting=False):
        w = self.w
        options = None
        if self.ghost and not exporting:
            painter.save()
            painter.setOpacity(.45)
            pose_overlay.draw_pose(painter,decode(self.ghost['pose_json']),'',lambda x,y:pixel(w.canvas,x,y),
                                   self.display_options(self.profiles()))
            painter.restore()
        rows = self.display_rows(exporting=exporting)
        for row in rows:
            pose = decode(row.get('pose_json'))
            if not pose:
                continue
            if options is None:
                options = self.display_options(self.profiles())
            self.ensure_styles(pose_overlay.labels(pose, options['profiles'], 'roles').values())
            pose_overlay.draw_pose(painter, pose, row.get('pose_review'), lambda x,y: pixel(w.canvas,x,y), options)
            if exporting:
                continue
            tracking = w.tracking_controller.points
            selected = None
            if w.edit_tabs.isVisible() and w.active_uid==str(row.get('_review_uid')):
                selected = self.reference
            elif tracking.active and tracking.clicked_point and not tracking.c.running:
                if tracking.clicked_point == (w.current_frame,row.get('track_id'),tracking.key):
                    selected = tracking.key
            if selected and self.points.isChecked():
                pt = point(pose,selected)
                if pt:
                    painter.setBrush(Qt.NoBrush)
                    painter.setPen(QPen(QColor('#ffd65b'),2))
                    painter.drawEllipse(pixel(w.canvas,*pt),10,10)
            if self.highlight and str(row.get('_review_uid')) == self.highlight[0]:
                for tag, name, color in zip('AB', self.highlight[1:], ('#ffce3c', '#3ddcff')):
                    node = pose['nodes'].get(name)
                    if node and node['x'] is not None:
                        pos = pixel(w.canvas, node['x'], node['y'])
                        painter.setBrush(Qt.NoBrush)
                        painter.setPen(QPen(QColor(color), 2))
                        painter.drawEllipse(pos, 11, 11)
                        painter.drawText(pos + QPointF(-5, -15), tag)
