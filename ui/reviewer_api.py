"""Shared operations for in-process Python, Script snapshots and local MCP clients."""
from concurrent.futures import Future
import copy
import json
import math
import inspect

from PySide6.QtCore import QBuffer, QIODevice, QObject, QThread, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication

from ui import reviewer_controls as controls

from core.reviewer_core import EditCommand
from core.script_bundle import COLUMNS, ScriptSnapshot
from media.video_timeline import has_picture_refs
from ui.reviewer_workflows import WorkflowActions, frame_sheet
from ui.time_review import review_states, timeline_for_save


class ReviewerAPI(QObject, WorkflowActions):
    """Use call() on the owner thread or submit() from a worker."""
    _request = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self._request.connect(self._dispatch, Qt.ConnectionType.QueuedConnection)
        self._read = dict(window_info=self._window_info, scene=self._scene, trajectory_state=self._trajectory_state,
                          state=self._state, annotations=self._annotations, controls=self._controls,
                          image=self._image, snapshot=self._snapshot, project=self._project, table=self._table,
                          items=self._items, history=self._history)
        self._actions = dict(dialog_choice=self._dialog_choice, edit_range=self._edit_range, open_file=self._open_file, save_as=self._save_as,
                             trajectory=self._trajectory, tracking=self._tracking, shortcut=self._shortcut,
                             seek=self._seek, select=self._select, playback=self._playback,
                             update_box=self._update_box, edit=self._edit, control=self._control,
                             canvas=self._canvas, undo=self._undo, redo=self._redo)
        self._read.update(jobs=self._jobs)
        self._actions.update(batch=self._batch, events=self._events, camera=self._camera,
                             scale=self._scale, roi=self._roi, export_video=self._export_video,
                             inference=self._inference, cancel_job=self._cancel_job,
                             source_edit=self._source_edit, build_indexes=self._build_indexes)
        self.job_serial = 0
        self.tasks = {}
        self._pending = set()
        self.destroyed.connect(lambda *_, pending=self._pending: [f.cancel() for f in tuple(pending)])

    def capabilities(self):
        return dict(version=1, read=sorted(self._read), actions=sorted(self._actions))

    def _schema(self, fn):
        kinds = {float: 'number', str: 'string', int: 'integer', bool: 'boolean', dict: 'object', list: 'array'}
        properties = {}
        required = []
        for key, param in inspect.signature(fn, eval_str=True).parameters.items():
            properties[key] = {'type': kinds[param.annotation]} if param.annotation in kinds else {}
            if param.default is inspect.Parameter.empty:
                required.append(key)
        if 'value' in properties:
            properties['value'] = {'anyOf': [{'type': t} for t in ('boolean', 'number', 'string', 'array', 'object', 'null')]}
        if 'box' in properties:
            properties['box'] = dict(type='object', required=list('xywh'), additionalProperties=False,
                                     properties={c: dict(type='number') for c in 'xywh'})
        for key, prop in properties.items():
            if prop.get('type') != 'array':
                continue
            if key in ('videos', 'modifiers'):
                prop['items'] = dict(type='string')
            elif key in ('path', 'revision', 'crop', 'frames'):
                prop['items'] = dict(type='integer')
            elif key not in ('points', 'operations'):
                raise TypeError('Specify array items for ' + key)
            if key == 'points':
                prop['items'] = dict(type='array', minItems=2, maxItems=2, items=dict(type='number'))
            if key == 'crop':
                prop.update(minItems=4, maxItems=4)
            if key == 'frames':
                prop.update(minItems=1, maxItems=12)
            if key == 'operations':
                prop.update(minItems=1, maxItems=128, items=self._schema(self._edit_range))
        return dict(type='object', properties=properties, required=required, additionalProperties=False)

    def tools(self, allow_actions=False):
        """Derive external tool schemas from the same bound, explicitly registered methods."""
        tools = []
        for name, fn in (self._read | (self._actions if allow_actions else {})).items():
            if name == 'snapshot':  # A local Python object, including paths and DataFrames.
                continue
            schema = self._schema(fn)
            properties, required = schema['properties'], schema['required']
            if name in self._actions:
                properties['revision'] = dict(type='array', items={'type': 'integer'},
                                              minItems=3, maxItems=3, description='Copy revision from the latest state.')
                if 'revision' not in required:
                    required.append('revision')
            tools.append(dict(name=name, description=inspect.getdoc(fn), inputSchema=schema))
        return tools

    def call(self, operation, *, allow_actions=False, **args):
        if QThread.currentThread() != self.thread():
            raise RuntimeError('Use submit() from a worker thread.')
        handler = self._read.get(operation)
        if handler is None:
            if operation not in self._actions:
                raise KeyError(operation)
            if not allow_actions:
                raise PermissionError(operation)
            if operation not in ('cancel_job','dialog_choice'):
                self._check_ready()
            if (operation not in ('control','cancel_job','dialog_choice') and QApplication.activeModalWidget() is not None
                    and not (operation=='shortcut' and args.get('target'))):
                raise RuntimeError('Close the active dialog first.')
            if 'revision' in args:
                if args['revision'] != self.revision():
                    raise ValueError('The project changed. Read state again.')
                if operation not in ('update_box', 'edit', 'canvas'):
                    args.pop('revision')
            handler = self._actions[operation]
        return handler(**args)

    def submit(self, operation, **params):
        params = copy.deepcopy(params)
        future = Future()
        self._pending.add(future)
        future.add_done_callback(self._pending.discard)
        self._request.emit((future, operation, params))
        return future

    @Slot(object)
    def _dispatch(self, request):
        future, operation, params = request
        if future.set_running_or_notify_cancel():
            try:
                result = self.call(operation, **params)
            except Exception as exc:
                future.set_exception(exc)
            else:
                future.set_result(result)

    def _check_ready(self):
        w = self.parent()
        if w._closing or w.annotation_commit_busy() or getattr(w, '_active_edit_worker', None):
            raise RuntimeError('Wait for the current project operation to finish.')

    def revision(self):
        w = self.parent()
        return [getattr(w, '_document_load_generation', 0), getattr(w, '_annotation_revision', 0),
                w.session._save_generation]

    def _state(self):
        """Read frame, primary analysis_start_frame and analysis_end_frame, selection, busy/unsaved status and revision."""
        w = self.parent()
        session = w.session
        busy = bool(w.annotation_commit_busy() or getattr(w, '_active_edit_worker', None))
        modal = QApplication.activeModalWidget()
        script = w.script_dialog
        state = dict(dialog=modal.windowTitle() if modal else None,
                     status=w.statusBar().currentMessage(),
                     script=dict(running=script.worker is not None, status=script.status.text()) if script else None,
                     pending_box=copy.deepcopy(getattr(w, 'pending_draw_box', None)),
                     saving=getattr(w, 'annotation_save_worker', None) is not None,
                     history_count=len(session.commands), redo_count=len(session.redo_commands),
                     classes=list(w.class_names),
                     tab=w.command_mode_tabs.tabText(w.command_mode_tabs.currentIndex()),
                     canvas_size=[w.canvas.width(), w.canvas.height()], zoom=float(w.canvas.zoom),
                     editing_scale=bool(w.scale_edit_active), tracking=w.tracking_controller.buffer is not None,
                     trajectory_preview=w.tracking_controller.curve_preview is not None,
                     source_size=[session.width, session.height],
                     frame=int(w.current_frame), overlay_frame=getattr(w.canvas, 'overlay_frame_id', None),
                     playing=w.playback_is_running(), busy=busy, revision=self.revision(),
                     dirty=bool(session.dirty), selected_ids=sorted(map(int, w.selected_track_ids)),
                     selected_uids=sorted(map(str, w.selected_uids)))
        if script and script.replay.model:
            view = script.replay
            state['script'].update(step=view.step.value(), frame=view.frame.value(), steps=len(view.model.steps),
                                   matches=view.model.matches, coverage=view.model.coverage,
                                   baseline_verified=view.model.baseline_verified, missing=view.model.missing,
                                   extra=view.model.extra, prior=view.model.prior, skipped=len(view.model.skips))
        if not busy:
            actions, history, fields, reason = w.pending_project_changes()
            state.update(unsaved=bool(session.dirty or actions or history or fields or reason),
                         changed_fields=sorted(fields), reason=reason,
                         edits=[a.op if isinstance(a, EditCommand) else a.get('op') for a in history.values()],
                         analysis_start_frame=session.working_analysis_start_frame,
                         analysis_end_frame=session.working_analysis_end_frame,
                         ranges=session.analysis_ranges(), rows=len(session.working_df))
        return state

    def _project(self, section: str = ''):
        """Read project metadata. Optional section: points, events, event_types, scale, scale_draft, camera, timeline, roi, pose_styles, pose_profiles."""
        self._check_ready()
        w = self.parent()
        sections = dict(points=w.compact_session_metadata, events=w.compact_session_events,
                        event_types=w.event_type_map,
                        pose_styles=lambda: w.pose_panel.styles,
                        pose_profiles=w.pose_panel.profiles,
                        roi=lambda: w.region_panel.for_video(w.session.video_path),
                        scale=w.compact_scale_calibration, camera=w.compact_camera_state,
                        timeline=lambda: timeline_for_save(w))
        if section == 'scale_draft' or w.scale_edit_active:
            sections['scale_draft'] = w.scale_draft_snapshot if w.scale_edit_active else lambda: None
        if section and section not in sections:
            raise ValueError('Unknown project section.')
        return copy.deepcopy({name: fn() for name, fn in sections.items() if not section or name == section})

    def _roi(self, region: int, geometry: dict):
        """Adjust an existing unlocked static ROI by 1-based Region number. Read project(section="roi") first. Supply changed geometry only, e.g. {"center":[620,405],"radius":390} in source pixels. Does not move annotations or save SQLite."""
        w = self.parent()
        panel = w.region_panel
        config = panel.for_video(w.session.video_path)
        shapes = (config or {}).get('shapes', [])
        if type(region) is not int or not 1 <= region <= len(shapes):
            raise ValueError('Choose an existing ROI region.')
        shape = shapes[region - 1]
        if shape.get('locked') or shape.get('motion') or panel.poll.isActive() or panel.drafts:
            raise ValueError('Finish ROI preview or unlock the static shape first.')
        allowed = {'center', 'radius', 'inner_radius', 'angle', 'size', 'radii', 'points'}
        if not isinstance(geometry, dict) or not geometry or not geometry.keys() <= (allowed & shape.keys()):
            raise ValueError('Only existing geometry fields can be updated.')
        def number(x):
            return type(x) in (int, float) and -1e7 <= x <= 1e7

        def pair(x):
            return isinstance(x, list) and len(x) == 2 and all(map(number, x))

        for key, value in geometry.items():
            if key == 'points':
                valid = isinstance(value, list) and len(value) >= 3 and all(map(pair, value))
            elif key in ('center', 'size', 'radii'):
                valid = pair(value)
            else:
                valid = number(value)
            if not valid:
                raise ValueError('Invalid ROI geometry.')
        before = copy.deepcopy(shape)
        shape.update(copy.deepcopy(geometry))
        if shape != before:
            panel.commit(config)
            panel.shapes.setCurrentIndex(region - 1)
        return dict(region=region, before=before, after=copy.deepcopy(panel.config['shapes'][region - 1]),
                    changed=shape != before, annotations_changed=False)

    def _history(self, redo: bool = False, offset: int = 0, limit: int = 25):
        """Document commands, newest first. redo=true lists next redo first. Preview/local undo can take priority."""
        self._check_ready()
        if offset < 0 or not 1 <= limit <= 200:
            raise ValueError('Invalid history page.')
        session = self.parent().session
        stack = session.redo_commands if redo else session.commands
        end = max(0, len(stack) - offset)
        return dict(revision=self.revision(), total=len(stack),
                    commands=[dict(op=c.op, time=str(c.created_at), note=str(c.note)[:512],
                                   ids=self.parent().command_history_ids(c)[:512],
                                   frames=self.parent().command_history_frames(c)[:512])
                              for c in reversed(stack[max(0, end-limit):end])])

    def _annotations(self, start: int = None, end: int = None, offset: int = 0, limit: int = 500,
                     track_id: int = None):
        """Read live rows and _review_uid, including unsaved edits. Inclusive frames, current by default."""
        self._check_ready()
        w = self.parent()
        first = int(w.current_frame if start is None else start)
        last = int(first if end is None else end)
        if not 1 <= first <= last or offset < 0 or not 1 <= limit <= 5000:
            raise ValueError('Invalid frame range, offset or page size.')
        rows = w.session.working_df
        if rows.empty:
            return dict(total=0, rows=[])
        mask = rows.frame.between(first, last)
        if track_id is not None:
            mask &= rows.track_id.eq(track_id)
        page = rows.loc[mask].iloc[offset:offset+limit].filter(items=(*COLUMNS, '_review_uid'))
        return dict(total=int(mask.sum()), rows=json.loads(page.to_json(orient='records', double_precision=15)))

    def _scene(self, frame: int = None, track_id: int = None, offset: int = 0, limit: int = 100):
        """Compact live boxes in source pixels. Columns: uid, ID, class, centre x,y, width,height. Optional track filter."""
        self._check_ready()
        w = self.parent()
        frame = w.current_frame if frame is None else frame
        if not 1 <= frame <= w.session.max_frame or offset < 0 or not 1 <= limit <= 1000:
            raise ValueError('Invalid frame or page.')
        rows = w.session.working_df
        columns = ['_review_uid', 'track_id', 'class', 'x', 'y', 'w', 'h']
        if not rows.empty:
            rows = rows[rows.frame == frame]
            if track_id is not None:
                rows = rows[rows.track_id == track_id]
        page = rows.iloc[offset:offset + limit].reindex(columns=columns)
        return dict(frame=int(frame), revision=self.revision(), source_size=[w.session.width, w.session.height],
                    columns=columns, total=len(rows), boxes=json.loads(page.to_json(orient='values', double_precision=2)))

    def _window_info(self, layer: str = 'window', name: str = ''):
        """Read window or dialog title, logical size, visible labels and approved prompt choices. Use controls for fields and rects. Optional name identifies a control in a modeless dialog."""
        if name and layer!='dialog':
            raise ValueError('Use name only to identify a dialog.')
        return dict(controls.window_info(self.parent(),layer,self._widget(name) if name else None),revision=self.revision())

    def _dialog_choice(self, prompt: str, choice: str):
        """Click one exact choice from window_info(layer='dialog') with its current prompt token. For normal buttons use control."""
        controls.dialog_choice(self.parent(),prompt,choice)

    def _controls(self, query: str = '', visible_only: bool = False, offset: int = 0, limit: int = 1000):
        """Find controls by name or label. Use visible_only and small pages for long lists."""
        if offset < 0 or not 1 <= limit <= 5000:
            raise ValueError('Invalid offset or page size.')
        items = {}
        for name, widget in controls.discover(self.parent()):
            if visible_only and not widget.isVisible():
                continue
            item = controls.describe(widget)
            if query.casefold() not in ' '.join((name, item.get('label', ''), item.get('help', ''))).casefold():
                continue
            if offset:
                offset -= 1
                continue
            items[name] = item
            if len(items) >= limit:
                break
        return items

    def _widget(self, name):
        for key, widget in controls.discover(self.parent()):
            if key == name:
                return widget
        raise KeyError('Control unavailable. Read controls again.')

    def _table(self, name: str, offset: int = 0, limit: int = 50):
        """Read up to 200 table rows with zero-based indices. For rows with editors use control cell_control [row,col,index/value/check/text/submit,arg]."""
        return controls.table_page(self._widget(name), offset, limit)

    def _items(self, name: str, path: list = None, offset: int = 0, limit: int = 50):
        """List templates or filter tree children. Omit path for root, pass a row path such as [0,1] for children."""
        return controls.item_page(self._widget(name), [] if path is None else path, offset, limit)

    def _control(self, name: str, verb: str, value=None):
        """Use reveal to switch to containing tabs. Visible control verbs: header({axis,points,double}), trigger, click, menu(index), dismiss, double, pointer({points,button,modifiers,double} in surface pixels), check (bool), index, value, text, submit, select/activate [row,col], select_many [[row,col]], set_cell/check_cell [row,col,value], cell_control [row,col,verb,arg], choose/activate_item(path), check_item/expand([path,bool]), drop_videos(paths). Zero based."""
        return controls.operate(self._widget(name), verb, value)

    def _canvas(self, frame: int, points: list, revision: list, space: str = 'source',
                button: str = 'left', modifiers: list = (), double: bool = False):
        """Click or double-click [[x,y]], or drag a path in paused source or widget pixels. left/right/middle/hover/wheel_up/wheel_down, modifiers ctrl (wheel zoom), shift, alt."""
        controls.gesture(self.parent(), frame, points, space, button, modifiers, double)

    def _open_file(self, kind: str, path: str):
        """Open a local video, annotation, import, manual (.trk), boutlist or review_queue via the normal workflow. Keep any confirmations."""
        from pathlib import Path
        w = self.parent()
        source = Path(path)
        if not source.is_absolute() or source.drive.startswith(chr(92) * 2) or not source.is_file():
            raise ValueError('Choose an existing absolute local file.')
        if kind == 'video':
            if w.confirm_save_if_dirty("opening another video"):
                w.load_video(source, replace_bout=True)
        elif kind == 'annotation' and source.suffix.lower() in ('.sqlite', '.sqlite3', '.csv', '.db'):
            w.import_annotation_dialog(source)
        elif kind == 'import':
            w.pose_panel.open_import(source)
        elif kind == 'manual' and source.suffix.lower() == '.trk':
            w.open_manual_track_with_metadata_dialog(source)
        elif kind == 'boutlist' and source.suffix.lower() == '.csv':
            w.show_boutlist_path(source)
        elif kind == 'review_queue' and source.suffix.lower() == '.csv':
            from ui.review_queue import open_review_queue
            open_review_queue(w, source)
        else:
            raise ValueError('Unsupported project file.')

    def _save_as(self, path: str, registered: bool = False):
        """Save As to NEW local .sqlite (can change project) or .csv (registered=true for metric). Poll jobs. Keep confirmations."""
        from pathlib import Path
        from ui.operations.file import OperationsFileMixin
        from ui.preview_editing import editor
        w = self.parent()
        dest = Path(path)
        if (not dest.is_absolute() or dest.drive.startswith(chr(92) * 2) or dest.suffix.lower() not in ('.sqlite', '.csv')
                or (registered and dest.suffix.lower() != '.csv')
                or not dest.parent.is_dir() or dest.exists() or dest.is_symlink()):
            raise ValueError('Choose a new local .sqlite or .csv file in an existing folder.')
        if (editor(w) is not None or w.video_index_pending() or w.tracking_controller.buffer is not None
                or getattr(w, 'annotation_save_worker', None) is not None or not w.save_btn.isEnabled()):
            raise ValueError('Finish indexing, preview, tracking or saving before Save As.')
        if dest.suffix.lower() == '.csv' and (dest.with_suffix('.metadata.json').exists() or dest.with_suffix('.metadata.json').is_symlink()):
            raise ValueError('Choose a name without an existing metadata file.')
        start = self.job_serial
        OperationsFileMixin._save_annotations(w, save_as=True, destination=dest, metric_csv=registered)
        return dict(saving=getattr(w, 'annotation_save_worker', None) is not None,
                    job_id=self.job_serial if self.job_serial > start else None)

    def _shortcut(self, key: str, modifiers: list = (), target: str = ''):
        """Send to the main window or a named visible input (target). Prefer control text/value for filling fields. Reviewer key: Return, Escape, Delete, Space, arrows (Left/Right/Up/Down), Home, End or one letter/digit. ctrl/shift/alt."""
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        if key not in ('Return', 'Escape', 'Delete', 'Space', 'Left', 'Right', 'Up', 'Down', 'Home', 'End',
                       'Comma', 'Period', 'BracketLeft', 'BracketRight', 'Backspace', 'Plus', 'Minus') and not (
                len(key) == 1 and key.isascii() and key.isalnum()):
            raise ValueError('Unsupported Reviewer key.')
        code = getattr(Qt.Key, 'Key_' + (key.upper() if len(key) == 1 else key))
        mods = Qt.NoModifier
        for mod in modifiers:
            mods |= {'ctrl': Qt.ControlModifier, 'shift': Qt.ShiftModifier, 'alt': Qt.AltModifier}[mod]
        w = self.parent()
        if target:
            from PySide6.QtWidgets import QLineEdit, QAbstractSpinBox, QComboBox
            w = self._widget(target)
            if not isinstance(w,(QLineEdit,QAbstractSpinBox,QComboBox)) or not w.isVisible() or not w.isEnabled():
                raise ValueError('Choose a visible input.')
            w.setFocus()
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            QApplication.sendEvent(w, QKeyEvent(kind, code, mods, key if len(key) == 1 else ''))

    def _trajectory_state(self, offset: int = 0, limit: int = 100):
        """Read live tracking buffer and curve preview, including unsaved positions and Bezier anchors. Check space and busy."""
        self._check_ready()
        if offset < 0 or not 1 <= limit <= 1000:
            raise ValueError('Invalid page.')
        c = self.parent().tracking_controller
        p, b = c.curve_preview, c.buffer
        state = dict(preview=p is not None, busy=bool(c.curve_busy or c.curve_committing),
                     mode=b.mode if b else None, track_id=b.track_id if b else None,
                     manual=c.manual_active, camera=c.camera_anchor is not None, revision=self.revision())
        if p is not None:
            frames = p.edit_frames
            page = frames[offset:offset + limit]
            positions = p.positions()
            state.update(space='reference' if p.camera_motion is not None else 'source',
                         selected=p.selected, version=p.revision, total=len(frames),
                         points=[[f, *positions[f]] for f in page],
                         anchors={str(f): {k: v.tolist() if hasattr(v, 'tolist') else v
                                            for k, v in p.anchors[f].items()} for f in page if f in p.anchors})
        elif b and c.camera_anchor is None:
            frames = sorted(b.rows)
            state.update(space='source', total=len(frames), deleted=sorted(b.deleted)[offset:offset + limit],
                         points=[[f, b.rows[f]['x'], b.rows[f]['y']] for f in frames[offset:offset + limit]])
        return state

    def _trajectory(self, kind: str, track_id: int = None, start: int = None, end: int = None,
                    frame: int = None, points: list = None, part: str = 'point', version: int = None,
                    space: str = 'preview'):
        """preview(track_id,start,end) starts in Edit. For Pick center then set trajectory.tool to Transform via control. Other operations: add/remove(frame), move(frame,points=[[x,y]],part=point/incoming/outgoing), draw(points), smooth, transform, redistribute, undo, redo, apply or discard. Check trajectory_state version. move defaults to preview coordinates. For pixel targets from scene or source image set space=source."""
        import numpy as np
        w = self.parent()
        c, panel = w.tracking_controller, w.trajectory_panel
        p = c.curve_preview
        if c.camera_anchor is not None or w.playback_is_running() or c.curve_committing:
            raise ValueError('Pause and finish camera or active edits first.')
        if space != 'preview' and not (space == 'source' and kind == 'move'):
            raise ValueError('Only move can use source coordinates.')
        if kind == 'preview':
            if p is not None or c.buffer is not None:
                raise ValueError('Finish the current tracking session first.')
            if (start is not None or end is not None) and not (
                    type(start) is int and type(end) is int and 1 <= start < end <= w.session.max_frame):
                raise ValueError('Provide a valid start and end.')
            if start is not None and w.explicit_multi_frame_ranges():
                raise ValueError('Clear the explicit range or omit start and end.')
            if track_id is not None:
                if type(track_id) is not int or track_id not in w.session.track_index:
                    raise ValueError('Select an existing track.')
                w.id_edit.setText(str(track_id))
            if start is not None:
                panel.whole_curve.setChecked(False)
                w.all_frames_check.setChecked(False)
                panel.curve_start.setValue(start)
                panel.curve_end.setValue(end)
            panel.tool.setCurrentIndex(0)
            w.start_trajectory_edit()
            if c.curve_preview is None:
                raise ValueError(w.statusBar().currentMessage() or 'Cannot start preview.')
        elif p is None or (version is not None and p.revision != version):
            raise ValueError('Read trajectory_state first. No matching preview.')
        elif kind == 'discard':
            c.discard_curve()
        elif c.curve_busy:
            raise ValueError('Wait for the preview worker.')
        elif kind in ('undo', 'redo'):
            c.undo_point(redo=kind == 'redo')
        elif kind in ('apply', 'smooth', 'redistribute', 'transform'):
            if {'apply': c.apply_curve, 'smooth': c.smooth_curve, 'redistribute': c.redistribute_curve,
                'transform': c.transform_curve}[kind]() is False:
                raise ValueError('Could not apply this operation.')
        elif kind in ('move', 'draw'):
            if not points or len(points) > 4096 or any(len(xy) != 2 for xy in points):
                raise ValueError('Provide up to 4096 pairs of coordinates.')
            xy = np.asarray(points, dtype=float)
            if not np.isfinite(xy).all():
                raise ValueError('Invalid coordinates.')
            if kind == 'draw':
                if len(points) < 2:
                    raise ValueError('Draw needs at least two points.')
                c.draw_curve(xy)
            else:
                if (len(points) != 1 or part not in ('point', 'incoming', 'outgoing')
                        or frame not in p.edit_anchors or p.anchors[frame]['locked']):
                    raise ValueError('Move one unlocked anchor or handle.')
                if space == 'source' and p.camera_motion is not None:
                    xy = p.camera_motion.to_reference([frame], xy)
                    if not np.isfinite(xy).all():
                        raise ValueError('No camera registration for this frame.')
                p.move(frame, part, xy[0])
        elif kind == 'add':
            p.add_anchor(frame)
        elif kind == 'remove' and frame in p.edit_anchors:
            p.remove_anchor(frame)
        else:
            raise ValueError('Invalid operation or anchor.')
        w.update_tracking_controls()
        w.canvas.update()
        return self._trajectory_state(limit=10)

    def _tracking(self, kind: str, frame: int = None, x: float = None, y: float = None):
        """Manual tracking: start, point(frame,x,y in source pixels), delete, undo, redo, pause, finish, cancel. Uses current tracking panel."""
        w = self.parent()
        c = w.tracking_controller
        if c.camera_anchor is not None or c.curve_preview is not None:
            raise ValueError('Finish camera or curve editing first.')
        if kind == 'start' and not c.manual_active:
            c.start_manual()
        elif c.buffer is None:
            raise ValueError('Start tracking first.')
        elif kind in ('point', 'delete'):
            if not c.manual_active or w.playback_is_running() or frame != w.current_frame:
                raise ValueError('Check manual mode and current paused frame.')
            if kind == 'point':
                if not all(type(v) in (int,float) and math.isfinite(v) for v in (x,y)):
                    raise ValueError('Provide finite point coordinates.')
                c.manual_point(x, y, advance=False)
            else:
                c.delete_point()
        elif kind in ('undo', 'redo'):
            c.undo_point(redo=kind == 'redo')
        elif kind in ('pause', 'finish', 'cancel'):
            {'pause': c.pause, 'finish': c.finish, 'cancel': c.cancel}[kind]()
        else:
            raise ValueError('Invalid tracking operation.')
        return self._trajectory_state(limit=10)

    def _undo(self):
        """Undo via the current Reviewer tool."""
        self.parent().undo()

    def _redo(self):
        """Redo via the current Reviewer tool."""
        self.parent().redo()

    def _image(self, format: str = 'png', max_side: int = 0, crop: list = None, quality: int = 85,
               layer: str = 'canvas', frames: list = None, name: str = ''):
        """PNG or JPEG of layer=window (main), dialog (active), control (visible name), canvas or source. UI crops use logical pixels. frames=[...] returns a labelled source contact sheet (1–12 frames). layer=canvas shows overlays. layer=source reads the paused cached video frame without overlays. crop [left,top,width,height] uses canvas or source pixels before max_side resize."""
        w = self.parent()
        canvas = w.canvas
        if format not in ('png', 'jpeg') or not 0 <= max_side <= 8192 or not 1 <= quality <= 100:
            raise ValueError('Use png or jpeg, max_side 0–8192 and quality 1–100.')
        sheet = {}
        if name and layer not in ('control','dialog') or frames is not None and layer not in ('source','canvas'):
            raise ValueError('Use name with control or dialog, frames with source.')
        if frames is not None:
            self._check_ready()
            layer = 'source'
            width, height = w.session.width, w.session.height
        elif layer == 'source':
            self._check_ready()
            frame = w.frame_cache.get(w.current_frame)
            if w.playback_is_running() or frame is None or frame.shape[:2] != (w.session.height, w.session.width):
                raise ValueError('Pause and seek to a decoded source frame first.')
            height, width = frame.shape[:2]
        elif layer == 'canvas':
            width, height = canvas.width(), canvas.height()
        elif layer in ('window','dialog','control'):
            target = self._widget(name) if name else None
            surface = target if layer=='control' else controls.review_surface(w,layer,target)
            hidden = controls.check_surface(w,surface)
            width,height = surface.width(),surface.height()
            sheet['logical_size'] = [width,height]
        else:
            raise ValueError('Choose window, dialog, control, canvas or source.')
        if crop is None:
            crop = [0, 0, width, height]
        if len(crop) != 4 or any(type(v) is not int for v in crop):
            raise ValueError('Invalid crop.')
        x, y, cw, ch = crop
        if min(x, y) < 0 or min(cw, ch) <= 0 or x + cw > width or y + ch > height:
            raise ValueError('Crop outside canvas.')
        if layer == 'source':
            from ui.image_helpers import bgr_to_qimage
            if frames is None:
                image = bgr_to_qimage(frame[y:y + ch, x:x + cw])
            else:
                grid, sheet = frame_sheet(w, frames, crop, max_side)
                image = bgr_to_qimage(grid)
            ratio = 1
        elif layer!='canvas':
            image = surface.grab().toImage()
            # QWidget.grab can omit the GL pose and HUD layers on Windows.
            overlay = (layer=='window' and canvas.isVisible() and hasattr(canvas,'grabFramebuffer')
                       and canvas.isValid())
            if hidden or overlay:
                from PySide6.QtCore import QPoint
                from PySide6.QtGui import QPainter
                with QPainter(image) as painter:
                    if overlay:
                        rect = canvas.rect().translated(canvas.mapTo(w,QPoint()))
                        painter.drawImage(rect,canvas.grabFramebuffer())
                    for rect in hidden:
                        painter.fillRect(rect.adjusted(-1,-1,1,1),surface.palette().window())
            ratio = image.devicePixelRatio()
            if crop != [0,0,width,height]:
                image = image.copy(*(round(v*ratio) for v in crop))
        else:
            image = (canvas.grabFramebuffer() if hasattr(canvas, 'grabFramebuffer') and canvas.isValid()
                     else canvas.grab().toImage())
            ratio = image.devicePixelRatio()
            if crop != [0, 0, width, height]:
                image = image.copy(*(round(v * ratio) for v in crop))
        if max_side and max(image.width(), image.height()) > max_side:
            image = image.scaled(max_side, max_side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        buf = QBuffer()
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buf, format.upper(), quality if format == 'jpeg' else -1):
            raise RuntimeError('The canvas is not available.')
        return dict(frame=int(w.current_frame), layer=layer, crop=crop, size=[image.width(), image.height()],
                    canvas_size=[canvas.width(), canvas.height()], source_size=[w.session.width, w.session.height],
                    pixel_ratio=ratio, overlay_frame=getattr(canvas, 'overlay_frame_id', None),
                    **sheet, **{format: bytes(buf.data())})

    def _seek(self, frame: int):
        """Pause and seek to a one-based project frame."""
        w = self.parent()
        if not 1 <= int(frame) <= w.session.max_frame:
            raise ValueError('Frame outside project.')
        w.seek_frame(int(frame), preserve_playback=False)

    def _select(self, uid: str):
        """Select an annotation by _review_uid."""
        if self.parent().session.row_by_uid(str(uid)) is None:
            raise KeyError(uid)
        self.parent().select_uid(str(uid))

    def _playback(self, playing: bool):
        """Play or pause."""
        if not isinstance(playing, bool):
            raise TypeError('playing must be a boolean.')
        if self.parent().playback_is_running() != playing:
            self.parent().toggle_play()

    def _box(self, box):
        if not isinstance(box, dict) or set(box) != {'x', 'y', 'w', 'h'} or not all(math.isfinite(float(v)) for v in box.values()):
            raise ValueError('Provide finite x, y, w and h.')
        box = {k: float(v) for k, v in box.items()}
        if min(box['w'], box['h']) <= 0:
            raise ValueError('Box dimensions must be positive.')
        return box

    def _update_box(self, uid: str, box: dict, revision: list):
        """Change one annotation by UID. Use source-pixel centre x,y and positive w,h."""
        return self._edit('update_box', revision, uid=uid, box=box)

    def _edit(self, kind: str, revision: list, uid: str = None, frame: int = None,
              track_id: int = None, label: str = None, box: dict = None,
              node: str = None, action: str = None, x: float = None, y: float = None,
              other_node: str = None, pose_mode: str = 'auto'):
        """One row. add(frame,track_id,label,box), delete(uid), class(uid,label), set_id(uid,track_id), update_box(uid,box) or pose(uid,node,action). Pose actions place and move (translate instance) use x,y in decoded source pixels. Other actions are remove, occlude, restore, lock (toggle) and swap (requires other_node, a different named keypoint on this instance)."""
        w = self.parent()
        params = {}
        if other_node is not None and kind != 'pose':
            raise ValueError('Only a pose swap takes a second point.')
        if kind == 'add':
            if type(frame) is not int or not 1 <= frame <= w.session.max_frame:
                raise ValueError('Invalid frame.')
        elif kind in {'delete', 'class', 'set_id', 'update_box','pose'}:
            row = w.session.row_by_uid(str(uid))
            if row is None:
                raise KeyError(uid)
            frame = int(row['frame'])
            params['target_uids'] = [str(uid)]
        else:
            raise ValueError('Unsupported edit.')
        params['ranges'] = [(frame, frame)]
        if kind=='pose':
            from core.pose import edit_point
            if w.pose_panel.previewing() or w.playback_is_running():
                raise ValueError('Pause playback and load the result before editing points.')
            params.update(edit_point(row, node, action, x, y, w.session.width, w.session.height, other_node))
            note = f'Pose · {node} ↔ {other_node}' if action == 'swap' else 'Pose · '+node
            return w.pose_panel.apply_adjustment(EditCommand('update_box', params, note=note),uid,action)
        if kind in {'add', 'set_id'}:
            if type(track_id) is not int or not 0 <= track_id <= 2147483647:
                raise ValueError('Invalid track ID.')
            rows = w.session.working_df
            if not rows.empty and ((rows.frame == frame) & (rows.track_id == track_id)).any():
                raise ValueError('ID already present on this frame. Resolve conflicts in Reviewer.')
            params['track_id' if kind == 'add' else 'new_id'] = track_id
        if kind in {'add', 'class'}:
            if not label or label.strip() not in w.class_names:
                raise ValueError('Choose a class from state.classes.')
            params['class'] = label.strip()
        if kind in {'add', 'update_box'}:
            params['box'] = self._box(box)
        if kind=='update_box':
            from core.pose_edit import transform
            params.update(transform(row,params['box'],pose_mode,w.session.width,w.session.height))
        return self._apply_explicit(EditCommand(kind, params))

    def _apply_explicit(self, command):
        # A persisted box selection or "all frames" in Edit belongs to the GUI.
        return self.parent().confirm_and_apply(command, confirm=False, sync_boutlist=False, use_ui_scope=False)

    def _edit_range(self, kind: str, track_id: int, start: int, end: int,
                    new_id: int = None, label: str = None, box: dict = None):
        """Inclusive frames. delete, class(label), set_id(new_id) for a split or non-overlapping join, swap(new_id) to exchange IDs, add(box,label) on empty frames, update_box(box) on existing rows, interpolate to fill bounded gaps. Before analysis means 1 to state.analysis_start_frame minus 1."""
        return self._apply_explicit(self._range_command(kind, track_id, start, end, new_id, label, box))

    def _range_command(self, kind, track_id, start, end, new_id=None, label=None, box=None):
        w = self.parent()
        if (type(track_id) is not int or type(start) is not int or type(end) is not int
                or not 1 <= start <= end <= w.session.max_frame or not 0 <= track_id <= 2147483647
                or (kind != 'add' and track_id not in w.session.track_index)):
            raise ValueError('Check track ID and frame range.')
        if w.tracking_controller.buffer is not None or w.tracking_controller.curve_preview is not None:
            raise ValueError('Finish tracking or the curve preview first.')
        if kind == 'interpolate':
            anchors, gaps = w.session.interpolation_gap_plan(track_id, start, end)
            if 'pose_json' in w.session.working_df:
                from core.pose import decode
                rows = w.session.track_rows(track_id,kept_only=True)
                if any(decode(x) for x in rows.pose_json):
                    if rows.frame.duplicated().any():
                        raise ValueError('Resolve duplicate IDs before interpolating.')
                    ordered = rows.sort_values('frame')
                    before,after = ordered[ordered.frame<start],ordered[ordered.frame>end]
                    lo = int(before.frame.max()) if len(before) else start
                    hi = int(after.frame.min()) if len(after) else end
                    anchors = ordered[ordered.frame.between(lo,hi)][['frame','x','y','w','h']].to_dict('records')
                    if len(anchors)>=2:
                        gaps = [(start,end)]
            if not gaps:
                raise ValueError('No bounded gaps in this range.')
            params = dict(track_id=track_id, anchors=anchors,
                          gap_ranges=[(max(start, a), min(end, b)) for a, b in gaps])
            return EditCommand(kind, params)
        rows = w.session.working_df
        in_range = rows.loc[rows.frame.between(start, end)]
        frames = in_range.loc[in_range.track_id == track_id, 'frame']
        params = dict(ranges=[(start, end)], track_id=track_id)
        if kind == 'add':
            if not frames.empty or label not in w.class_names:
                raise ValueError('Choose a class from state.classes and an ID absent throughout the range.')
            params['class'] = label
            params['box'] = self._box(box)
            return EditCommand(kind, params)
        if frames.empty:
            raise ValueError('No positions in this range.')
        if kind in ('set_id', 'swap'):
            if type(new_id) is not int or not 0 <= new_id <= 2147483647 or new_id == track_id:
                raise ValueError('Invalid new ID.')
            other = in_range.loc[in_range.track_id == new_id, 'frame']
            if kind == 'swap':
                if other.empty or other.duplicated().any() or frames.duplicated().any():
                    raise ValueError('Swap requires two unambiguous tracks in this range.')
                command = EditCommand('swap_range', dict(id_a=track_id, id_b=new_id, ranges=[(start, end)]))
                return command
            if frames.duplicated().any() or other.isin(frames).any():
                raise ValueError('Resolve overlapping IDs in Reviewer.')
            params['new_id'] = new_id
        elif kind == 'update_box':
            params['box'] = self._box(box)
            if 'pose_json' in rows:
                from core.pose_edit import transform
                children = []
                for row in in_range.loc[in_range.track_id==track_id].to_dict('records'):
                    payload = transform(row,params['box'],'auto',w.session.width,w.session.height)
                    children.append(dict(op='update_box',params=dict(params,target_uids=[str(row['_review_uid'])],
                                                                     **payload)))
                return EditCommand('change_position',dict(commands=children,ranges=params['ranges'],track_ids=[track_id]))
        elif kind == 'class':
            if label not in w.class_names:
                raise ValueError('Choose a class from state.classes.')
            params['class'] = label
        elif kind == 'delete':
            params['track_ids'] = [params.pop('track_id')]
        else:
            raise ValueError('Unsupported range edit.')
        return EditCommand(kind, params)

    def _snapshot(self, history=False):
        self._check_ready()
        w = self.parent()
        session = w.session
        rows = session.working_df
        if rows.empty:
            raise ValueError('Open a reviewed annotation project first.')
        if (any(has_picture_refs(c.params) for c in session.commands) or
                ('_picture_refs' in rows and any(has_picture_refs({'_picture_refs': v}) for v in rows['_picture_refs']))):
            raise ValueError('Finish picture indexing before exporting annotations.')
        camera = json.loads(w.camera_save_payload()['keyframes_text'])
        if not camera.get('keyframes') and getattr(w, 'camera_motion_by_frame', None):
            camera = {}
        points = w.compact_session_metadata()
        metadata = dict(info_video=session.video_info(), info_points=points, info_events=w.compact_session_events(),
                        geometry_timeline=timeline_for_save(w), geometry_review_states=review_states(w),
                        camera_anchor_keyframes=camera, scale_calibration=w.compact_scale_calibration(),
                        scale_px_per_cm=points.get('scale_px_per_cm'),
                        legacy_displacement_space=session.metadata.get('legacy_displacement_space'))
        if session.metadata.get('inference_roi') is not None:
            metadata['inference_roi'] = session.metadata['inference_roi']
        archive = dict(prior_count=len(w.prior_history_entries)) if history else None
        if history and session.commands:
            from core.undo_archive import SESSION_FIELDS
            archive = dict(base_df=session.base_df.copy(), commands=copy.deepcopy(session.commands),
                           session_fields={k: copy.deepcopy(getattr(session, k)) for k in SESSION_FIELDS},
                           prior_count=len(w.prior_history_entries), total_frames=session.total_frames,
                           manual_snapshots=len(w.manual_undo_stack), camera_snapshots=len(w.camera_undo_stack))
        live = session.total_frames, bool(getattr(session, 'video_frame_count_verified', False))
        return ScriptSnapshot(rows.filter(items=COLUMNS).copy(), copy.deepcopy(metadata),
                              session.analysis_ranges() or [(1, session.max_frame)], archive, live,
                              (session.last_saved_path, session._store_revision))
