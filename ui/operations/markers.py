
from __future__ import annotations

import math

from PySide6.QtGui import QBrush, QColor, QPen
from PySide6.QtCore import QObject, QEvent, QPointF, QSignalBlocker, Qt

from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QFormLayout, QHeaderView, QHBoxLayout, QSizePolicy,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.i18n import tr
from core.markers import (
    AXIS_KEYS, DEFAULT_TYPES, FRAME_MARKERS, analysis_boundary, analysis_boundary_key, default_marker_kind,
    clean_marker_style, marker_coordinate, GEOMETRY_KINDS, measure_geometry,
    marker_text, marker_value, parse_marker_value, reference_key, link_ids,
    validate_marker_reference, with_origin,
)
from core.reviewer_core import EditCommand, display_track_id, safe_float, safe_int
from rendering.marker_symbols import draw_direction_marker
from ui.help_text import set_help
from ui.marker_style_preview import MarkerStylePreviewDelegate, marker_label, show_marker_symbol
from ui.tables import ToggleSelectionTable
from ui.widgets import QLineEdit, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton


class MarkerPickingFilter(QObject):
    """Clear the candidate when the user clicks away from Markers or the video."""

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseMove, QEvent.Type.KeyPress):
            return False
        window = self.parent()
        if not hasattr(window, 'canvas_pick'):
            return False
        if window.canvas_pick is not None and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            window.end_canvas_pick()
            return True
        if obj is window.canvas and window.marker_arrow_event(event):
            return True
        if (event.type() == QEvent.Type.MouseButtonPress and window.picking_marker_key
                and event.button() == Qt.MouseButton.LeftButton and isinstance(obj, QWidget)
                and obj.window() is window
                and all(obj is not widget and not widget.isAncestorOf(obj)
                        for widget in (window.canvas, window.markers_tab_widget))):
            window.clear_marker_candidate()
        return False


class OperationsMarkersMixin:
    def marker_definitions(self):
        saved = self.session.working_info_points.get('marker_types')
        return with_origin(saved if isinstance(saved, list) else self.marker_types)

    def visible_markers(self):
        return [row for row in self.marker_definitions() if row.get('enabled', True)]

    @staticmethod
    def marker_name(row):
        return row.get('name') or marker_label(row['key'])

    def build_markers_panel(self):
        panel = self.markers_tab_widget = QWidget()
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(4, 3, 4, 3)
        layout.setSpacing(6)
        group = QWidget(panel)
        group.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        controls = QVBoxLayout(group)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(3)
        self.marker_set_btn = QPushButton(tr('Set'))
        self.marker_set_btn.setCheckable(True)
        self.marker_set_btn.clicked.connect(self.set_selected_marker)
        set_help(self.marker_set_btn, tr('Use the current frame or pick a value in the video. Double-click a value to edit it.'))
        controls.addWidget(self.marker_set_btn)
        sync = QHBoxLayout()
        sync.setSpacing(3)
        sync.addWidget(QLabel(tr('Sync:')))
        self.marker_sync_buttons = []
        for label, tip, slot in (
            ('From', 'Read marker values from the Boutlist.', self.sync_markers_from_boutlist),
            ('To', 'Write marker values to the Boutlist.', self.sync_markers_to_boutlist),
        ):
            button = QPushButton(tr(label, context='MarkerSync'))
            set_help(button, tr(tip))
            button.clicked.connect(slot)
            self.marker_sync_buttons.append(button)
            sync.addWidget(button)
        controls.addLayout(sync)
        types = QPushButton(tr('Types'))
        types.clicked.connect(self.open_marker_types)
        controls.addWidget(types)
        layout.addWidget(group)
        table = self.marker_table = ToggleSelectionTable(3, 0, panel)
        table.setSortingEnabled(False)
        table.setItemDelegate(MarkerStylePreviewDelegate(table))
        table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(False)
        header.sectionHandleDoubleClicked.connect(lambda _section: table.resizeColumnsToContents())
        table.setVerticalHeaderLabels([tr('Value'), tr('Symbol'), tr('Note')])
        row_height = max(header.fontMetrics().height(), table.fontMetrics().height()) + 5
        table.verticalHeader().setMinimumSectionSize(row_height)
        header.setFixedHeight(row_height)
        for row in range(3):
            table.verticalHeaderItem(row).setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setRowHeight(row, row_height)
        table.setMinimumHeight(4 * row_height + table.horizontalScrollBar().sizeHint().height() + 2 * table.frameWidth())
        header.sectionClicked.connect(self.goto_marker)
        table.cellClicked.connect(self.marker_cell_clicked)
        table.cellDoubleClicked.connect(self.marker_cell_double_clicked)
        table.itemSelectionChanged.connect(self.marker_selection_changed)
        self._marker_columns = []
        layout.addWidget(table, 1)
        self.update_marker_table()
        return panel

    def update_marker_table(self):
        if not hasattr(self, 'marker_table'):
            return
        table = self.marker_table
        for button in self.marker_sync_buttons:
            width = button.fontMetrics().horizontalAdvance(button.text()) + 16
            if button.width() != width:
                button.setFixedWidth(width)
        active = self.selected_marker_column()
        selected_row = table.currentRow()
        saved = self._marker_columns[active] if active >= 0 else None
        rows = self.visible_markers()
        columns = [row['key'] for row in rows]
        with QSignalBlocker(table):
            columns_changed = self._marker_columns != columns
            if columns_changed:
                self._marker_columns = columns
                table.setColumnCount(len(columns))
                for col, row in enumerate(rows):
                    table.setHorizontalHeaderItem(col, QTableWidgetItem())
                    table.setItem(0, col, QTableWidgetItem())
                    table.setItem(1, col, QTableWidgetItem())
                    table.setItem(2, col, QTableWidgetItem())
                if saved in columns:
                    table.setCurrentCell(max(0, selected_row), columns.index(saved))
                else:
                    table.setCurrentCell(-1, -1)
            for col, row in enumerate(rows):
                key = row['key']
                header = table.horizontalHeaderItem(col)
                item = table.item(0, col)
                header.setText(self.marker_name(row))
                header.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                set_help(header, row.get('tip') or tr(DEFAULT_TYPES.get(key, ('', '', ''))[2]))
                value = self._marker_draft if self.picking_marker_key == key else marker_value(self.session, key)
                note = self.marker_note(key, row['kind'], value)
                cell = table.item(2, col)
                text = f"Frame={note['frame']}" if note.get('frame') else ''
                if note.get('ids'):
                    text += ' ID=' + ','.join(map(str,note['ids']))
                cell.setText((text + ' ' + note.get('text','')).strip())
                tip = cell.text()
                if note.get('frame'):
                    tip += ' · ' + self.marker_elapsed_time(note['frame'])
                cell.setToolTip(tip)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if cell.text() and not columns_changed:
                    width = min(190,table.fontMetrics().horizontalAdvance(cell.text())+12)
                    if table.columnWidth(col)<width:
                        table.setColumnWidth(col,width)
                if row['kind'] == 'direction':
                    text = ''
                    if value:
                        x, y = value['direction_px']
                        angle = math.degrees(math.atan2(value['y']-y, x-value['x']))
                        text = f"{angle:.2f}° (Frame={value['frame']})"
                    elif key in AXIS_KEYS:
                        other = AXIS_KEYS[1 - AXIS_KEYS.index(key)]
                        if marker_value(self.session, other):
                            text = '${' + other + '}' + (' − 90°' if key == 'x_positive' else ' + 90°')
                        else:
                            text = '0.00°' if key == 'x_positive' else '90.00°'
                    item.setText(text)
                    item.setToolTip(marker_text(value) or tr('Select Set to pick two points. Double-click to edit the endpoints.'))
                    show_marker_symbol(table.item(1, col), key, row['kind'], row.get('style'))
                    continue
                if row['kind'] in GEOMETRY_KINDS and value:
                    text, tip = self.geometry_measurement(value)
                    item.setText(text)
                    item.setToolTip(tip)
                    show_marker_symbol(table.item(1,col),key,row['kind'],row.get('style'))
                    continue
                item.setText(marker_text(value))
                if row['kind'] == 'frame' and value:
                    item.setToolTip(self.reference_time_tip(value))
                else:
                    item.setToolTip(marker_text(marker_coordinate(self.session, key)) if row['kind'] == 'coordinate' and reference_key(value)
                                else item.text())
                show_marker_symbol(table.item(1, col), key, row['kind'], row.get('style'))
            if columns_changed:
                table.resizeColumnsToContents()
            if self.canvas_pick and self.canvas_pick[0] in ('direction','geometry'):
                self.paint_pick_cell(True)
        picking = self.picking_marker_key is not None
        drawing = self.canvas_pick and self.canvas_pick[0] == 'geometry'
        self.marker_set_btn.setText(tr('Apply') if picking or drawing else tr('Set'))
        self.marker_set_btn.setChecked(picking or bool(self.canvas_pick and self.canvas_pick[0] in ('direction','geometry')))
        self.marker_selection_changed()
        if hasattr(self, 'match_video_reference_edit'):
            self.match_video_reference_edit.refresh_display()

    def selected_marker_column(self):
        selected = self.marker_table.selectedIndexes()
        return selected[0].column() if selected else -1

    def marker_selection_changed(self):
        col = self.selected_marker_column()
        selected = self._marker_columns[col] if col >= 0 else None
        if self.picking_marker_key and selected != self.picking_marker_key:
            self.clear_marker_draft()
        self.marker_set_btn.setEnabled(col >= 0)


    def marker_elapsed_time(self, frame):
        from media.video_timeline import format_video_time
        return format_video_time(self.frame_elapsed_seconds(frame), show_hours=True)

    def marker_note(self, key, kind, value):
        note = dict(self.session.working_info_points.get('marker_notes', {}).get(key, {}))
        if 'frame' not in note:
            if kind == 'frame':
                note['frame'] = value
            elif isinstance(value, dict):
                note['frame'] = value.get('frame')
        return note

    def reference_time_tip(self, start, end=None):
        def label(frame):
            return tr('Frame {frame}', frame=frame) + ' · ' + self.marker_elapsed_time(frame)
        return label(start) if end in (None, start) else label(start) + ' — ' + label(end)

    def jump_reference(self, start, end=None):
        if start:
            self.sync_video_to_frame(max(start, min(self.current_frame, end or start)), update_panels=True)

    def edit_marker_note(self, column):
        key = self._marker_columns[column]
        kind = self.visible_markers()[column]['kind']
        note = self.marker_note(key, kind, marker_value(self.session,key))
        result = self.edit_reference_note(note)
        if result is None:
            return
        notes = dict(self.session.working_info_points.get('marker_notes', {}))
        if any(result.values()):
            notes[key] = result
        else:
            notes.pop(key,None)
        self.commit_info_points({'marker_notes':notes or None}, note=f'Edit marker note {key}', sync=False)

    def edit_reference_note(self, note, interval=None):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Note'))
        layout = QFormLayout(dialog)
        if interval:
            layout.addRow(tr('Frame:'), QLabel(self.reference_time_tip(*interval)))
        else:
            frame = QLineEdit(str(note.get('frame') or self.current_frame))
            layout.addRow(tr('Frame:'),frame)
        ids = QLineEdit(', '.join(map(str,note.get('ids',[]))))
        text = QLineEdit(note.get('text',''))
        layout.addRow(tr('IDs:'),ids)
        layout.addRow(tr('Note:'),text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        layout.addRow(buttons)
        buttons.rejected.connect(dialog.reject)
        result = {}
        def save():
            try:
                f = None if interval or not frame.text().strip() else int(frame.text())
                if f is not None and (f < 1 or self.session.total_frames and f > self.session.total_frames):
                    raise ValueError
                tracks = link_ids([int(x) for x in ids.text().replace('，',',').split(',') if x.strip()])
            except ValueError:
                QMessageBox.warning(dialog,tr('Note'),tr('Enter a valid frame and comma-separated integer IDs.'))
                return
            result.update(frame=f, ids=tracks, text=text.text().strip())
            dialog.accept()
        buttons.accepted.connect(save)
        accepted = dialog.exec()
        dialog.deleteLater()
        return result if accepted else None

    def marker_cell_clicked(self, row, column):
        self.end_canvas_pick()
        if row == 2:
            key = self._marker_columns[column]
            note = self.marker_note(key, self.visible_markers()[column]['kind'], marker_value(self.session,key))
            self.jump_reference(note.get('frame'))
            return
        if row == 1 and self.marker_table.item(row, column).isSelected():
            self.goto_marker(column, select_value=False)

    def marker_cell_double_clicked(self, row, column):
        self.end_canvas_pick()
        if row == 0:
            self.edit_marker_text(self._marker_columns[column])
        elif row == 2:
            self.edit_marker_note(column)

    def open_marker_types(self):
        from ui.marker_types import MarkerTypesDialog

        self.clear_marker_draft()
        dialog = getattr(self, 'marker_types_dialog', None)
        if dialog is None:
            dialog = self.marker_types_dialog = MarkerTypesDialog(self)
        if not dialog.isVisible():
            dialog.reload()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def goto_marker(self, column, *, select_value=True):
        row = self.visible_markers()[column]
        key, kind = row['key'], row['kind']
        self.clear_marker_draft()
        if select_value:
            self.marker_table.setCurrentCell(0, column)
        value = marker_value(self.session, key)
        if kind in GEOMETRY_KINDS and value:
            self.sync_video_to_frame(value['frame'], update_panels=True)
            return
        if kind in ('coordinate', 'direction'):
            point = self.marker_reference_point(key)
            if point:
                x, y, frame = point
                display = (self.source_point_to_camera_canvas(x, y, frame)
                           if self.camera_expanded_canvas_enabled() else (x, y))
                self.sync_video_to_frame(frame, update_panels=True)
                if display is not None:
                    self.center_view_on_marker(*display)
                if key == 'hive':
                    self.clear_selection()
                    self.hive_selected = True
                    self.update_selected_info()
                return
        elif kind == 'frame':
            frame = value if value is not None or key != 'analysis_end_frame' else self.session.effective_analysis_end()
            if frame is not None:
                self.sync_video_to_frame(frame, update_panels=True)
                return
        elif kind == 'box_id' and value is not None:
            self.id_edit.setText(display_track_id(value))
            self.jump_select_id()
            return
        elif kind in ('text','number','choice','timestamp'):
            self.edit_marker_text(key)
            return
        self.statusBar().showMessage(tr('{v0} is not set.', v0=self.marker_name(row)), 4000)

    def set_selected_marker(self):
        column = self.selected_marker_column()
        if (self.canvas_pick and self.canvas_pick[0]=='geometry' and column>=0
                and self.canvas_pick[1]==self._marker_columns[column]):
            self.finish_geometry()
            return
        self.end_canvas_pick()
        if column < 0:
            self.marker_set_btn.setChecked(False)
            return
        row = self.visible_markers()[column]
        key, kind = row['key'], row['kind']
        if self.picking_marker_key == key:
            value = self._marker_draft
            self.clear_marker_draft()
            self.confirm_marker_value(row, value)
            return
        if kind == 'direction':
            if self.canvas_pick == ('direction', key):
                self.end_canvas_pick()
            elif self.prepare_for_annotation_edit():
                self.start_canvas_pick(('direction', key), tr('Pick the start of the vector. Esc cancels.'))
            else:
                self.marker_set_btn.setChecked(False)
            return
        if kind in GEOMETRY_KINDS:
            if self.prepare_for_annotation_edit():
                value = marker_value(self.session, key)
                if value and value['frame'] != self.current_frame:
                    self.sync_video_to_frame(value['frame'], update_panels=True)
                self.start_canvas_pick(('geometry', key), tr('Drag vertices or click to add. Apply or right-click to finish. Esc cancels.'))
                self._vertices = [list(p) for p in value['points']] if value else []
                self._geometry_frame = value['frame'] if value else self.current_frame
                self._vertex_drag = None
                self.marker_set_btn.setText(tr('Apply'))
            else:
                self.marker_set_btn.setChecked(False)
            return
        if kind == 'timestamp':
            self.marker_set_btn.setChecked(False)
            from datetime import datetime
            stamp = datetime.now().astimezone().isoformat(timespec='milliseconds')
            self.apply_marker_value(row, stamp)
        elif kind in ('text','number','choice'):
            self.edit_marker_text(key)
        elif kind == 'frame':
            if self.prepare_for_annotation_edit():
                self.confirm_marker_value(row, int(self.current_frame))
        elif self.prepare_for_annotation_edit():
            self.clear_marker_draft()
            self.picking_marker_key = key
            self.canvas.marker_pick_active = True
            if kind == 'coordinate':
                self.canvas.allow_outside_click = True
                tip = 'Click a video or canvas position, then click Apply.'
            else:
                selected = self.selected_track_ids
                self._marker_draft = next(iter(selected)) if len(selected) == 1 else None
                tip = 'Click a box, then click Apply.'
            self.canvas.pick_hint = tr(tip)
            self.canvas.update()
            self.statusBar().showMessage(tr(tip), 5000)
        self.update_marker_table()

    def confirm_marker_value(self, row, value):
        name = self.marker_name(row)
        box = QMessageBox(self)
        box.setWindowTitle(tr('Confirm edit'))
        box.setText(tr('No value selected for {v0}.', v0=name) if value is None else
                    tr('Set {v0} to {v1}?', v0=name, v1=marker_text(value)))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        yes = box.button(QMessageBox.StandardButton.Yes)
        yes.setEnabled(value is not None)
        clear = box.addButton(tr('Clear'), QMessageBox.ButtonRole.DestructiveRole)
        clear.setEnabled(marker_value(self.session, row['key']) is not None)
        box.setDefaultButton(QMessageBox.StandardButton.No if value is None else QMessageBox.StandardButton.Yes)
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        if clicked in (yes, clear):
            try:
                self.apply_marker_value(row, None if clicked is clear else value)
            except ValueError as exc:
                QMessageBox.warning(self, tr('Invalid marker'), tr(str(exc)))

    def clear_marker_candidate(self):
        if self._marker_draft is None and self.canvas.axis_preview_point is None:
            return
        self._marker_draft = None
        self.set_marker_origin_preview(None)
        self.update_marker_preview()
        self.update_marker_table()

    def clear_marker_draft(self):
        if self.picking_marker_key is None:
            return
        self.picking_marker_key = None
        self._marker_draft = None
        self.canvas.marker_pick_active = False
        self.canvas.pick_hint = ""
        self.canvas.allow_outside_click = False
        self.canvas.marker_preview = None
        self.set_marker_origin_preview(None)
        self.canvas.update()
        self.update_marker_table()

    def start_canvas_pick(self, target, hint):
        self.clear_marker_draft()
        self.end_canvas_pick()
        self.canvas_pick = target
        self._direction_drag = None
        self._vector_start = None
        self._pick_document = (self.session, getattr(self, '_document_load_generation', 0))
        self.canvas.pick_hint = hint
        self.canvas.marker_pick_active = True
        self._line_press = None
        self.canvas.allow_outside_click = target[0] in ('direction','geometry')
        if target[0] in ('direction','geometry'):
            self.marker_set_btn.setChecked(True)
        self.paint_pick_cell(True)
        self.canvas.update()

    def paint_pick_cell(self, active):
        if self.canvas_pick[0] == 'event':
            table, column = self.info_events_table, self.canvas_pick[1]
        else:
            table = self.marker_table
            if self.canvas_pick[1] not in self._marker_columns:
                return
            column = self._marker_columns.index(self.canvas_pick[1])
        item = table.item(2 if self.canvas_pick[0] == 'event' else 0, column)
        if item is not None:
            with QSignalBlocker(table):
                item.setData(Qt.ItemDataRole.CheckStateRole, Qt.CheckState.Checked if active else None)
                item.setData(Qt.ItemDataRole.BackgroundRole, QBrush(QColor('#ffe600')) if active else None)
                item.setData(Qt.ItemDataRole.ForegroundRole, QBrush(QColor('#101010')) if active else None)
                if not active:
                    table.clearSelection()

    def end_canvas_pick(self):
        if self.canvas_pick is None:
            return
        self.paint_pick_cell(False)
        if self.canvas_pick[0] in ('direction','geometry'):
            self.marker_set_btn.setChecked(False)
            self.marker_set_btn.setText(tr('Set'))
            self._line_press = None
            self._vertices = []
            self._vertex_drag = None
        self.canvas_pick = None
        self._direction_drag = None
        self._drag_start = False
        self._vector_start = None
        self.canvas.pick_hint = ''
        self.canvas.marker_pick_active = self.canvas.allow_outside_click = False
        self.canvas.update()

    def accept_canvas_pick(self, x, y):
        target = self.canvas_pick
        if target is None:
            return False
        if self._pick_document != (self.session, getattr(self, '_document_load_generation', 0)):
            self.end_canvas_pick()
            return True
        if target[0] == 'geometry':
            if self.current_frame != self._geometry_frame:
                self.end_canvas_pick()
                return True
            vertex = [round(x),round(y)]
            if len(self._vertices) == 3 and self.visible_markers()[self._marker_columns.index(target[1])]['kind'] in ('angle','oriented_angle'):
                return True
            if not self._vertices or vertex != self._vertices[-1]:
                self._vertices.append(vertex)
            self.canvas.update()
            row = self.visible_markers()[self._marker_columns.index(target[1])]
            if row['kind'] in ('angle','oriented_angle') and len(self._vertices)==3:
                self.finish_geometry()
            return True
        if target[0] == 'direction':
            point = (round(x), round(y))
            if self._vector_start is None:
                self._vector_start = (*point, self.current_frame)
                self.canvas.pick_hint = tr('Pick the endpoint on the same frame. Esc cancels.')
                self.canvas.update()
                return True
            u, v, frame = self._vector_start
            if frame != self.current_frame:
                self.end_canvas_pick()
                self.statusBar().showMessage(tr('Choose two different points on the same frame.'), 5000)
                return True
            start, end = (point, (u, v)) if getattr(self, '_drag_start', False) else ((u, v), point)
            self.end_canvas_pick()
            try:
                self.set_marker_vector(target[1], start, end)
            except ValueError as exc:
                self.statusBar().showMessage(tr(str(exc)), 6000)
            return True
        _, col, event = target
        events = self.normalized_info_events()
        if col >= len(events) or events[col] != event:
            self.end_canvas_pick()
            return True
        click = self.marker_widget_point((x, y))
        for row in self.visible_markers():
            if row['kind'] != 'coordinate':
                continue
            point = self.marker_position(row['key'], self.current_frame)
            if point is not None and (click - self.marker_widget_point(point)).manhattanLength() <= 10:
                text = self.marker_name(row)
                break
        else:
            hits = self.session.hit_test(self.current_frame, x, y)
            if not hits:
                return True
            event['ids'] = link_ids([*event.get('ids', []), int(hits[0]['track_id'])])
            text = None
        self.end_canvas_pick()
        if text:
            event['note'] = ' '.join(filter(None, [event.get('note'), text]))
        events[col] = event
        self.commit_info_events(events, note='Edit event note', edited_indices=(col,))
        return True

    def set_marker_vector(self, key, start, end):
        if start == end:
            raise ValueError('Choose two different points on the same frame.')
        row = next(r for r in self.visible_markers() if r['key'] == key)
        self.apply_marker_value(row, dict(kind='direction', x=start[0], y=start[1],
                                         direction_px=list(end), frame=int(self.current_frame)))

    def validate_axis_vectors(self, values):
        if all(values.get(k) for k in AXIS_KEYS):
            cal = self.current_display_scale_calibration()
            if self.axis_vector(self.scale_view_reference(cal), cal, values) is None:
                raise ValueError('Cannot verify the two directions in this plane. Clear one direction first.')

    def axis_vector(self, reference, calibration, values=None):
        from core.scale_calibration import origin_axis_rotation
        result = None
        for key in AXIS_KEYS:
            value = marker_value(self.session, key, values)
            if not value:
                continue
            start, end = (value['x'], value['y']), value['direction_px']
            if self.camera_enabled_for_display() and value['frame'] != reference:
                matrix = self.camera_reference_matrix(value['frame'], reference, expanded=False)
                start, end = [self.camera_canvas_transform_point(matrix, *p) for p in (start, end)]
            if start is None or end is None:
                return None
            rotation = origin_axis_rotation(calibration, start, end, y_axis=key == 'y_positive', y_up=True)
            if rotation is None:
                return None
            if result is None:
                result = rotation
            elif values is not None and result[0] @ rotation[0] < math.cos(math.radians(.5)):
                raise ValueError('The positive Y direction must be 90° counterclockwise from positive X in the calibrated plane. Clear one direction to derive it automatically.')
        if result is None:
            # Read saved coordinate-attached directions until the next marker edit.
            value = marker_value(self.session, 'origin')
            if isinstance(value, dict) and value.get('direction_px'):
                start = self.marker_position('origin', reference)
                end = self.marker_endpoint('origin', reference)
                if start is not None and end is not None:
                    return origin_axis_rotation(calibration, start, end)
        return result

    def marker_endpoint(self, key, frame):
        value = marker_value(self.session, key)
        if not isinstance(value, dict) or not value.get('direction_px'):
            return None
        point = value['direction_px']
        source = (value.get('direction_observation') or value).get('frame', 1)
        if self.camera_motion_enable_check.isChecked() and source != frame:
            return self.camera_canvas_transform_point(self.camera_reference_matrix(source, frame, expanded=False), *point)
        return point

    def marker_widget_point(self, point):
        return self.canvas.video_to_widget_float(*self.canvas.source_to_display_float(*point))

    def marker_arrows(self):
        editing = (self.command_mode_tabs.currentWidget() is self.edit_tab_widget
                   and self.edit_tabs.currentWidget() is self.markers_tab_widget)
        if not editing and not self.axis_vectors_check.isChecked():
            return
        for row in self.visible_markers():
            key = row['key']
            if row['kind'] != 'direction' or not editing and key not in AXIS_KEYS:
                continue
            point = self.marker_position(key, self.current_frame)
            end = self.marker_endpoint(key, self.current_frame)
            if point is not None and end is not None:
                yield row, self.marker_widget_point(point), self.marker_widget_point(end)

    def finish_geometry(self):
        key = self.canvas_pick[1]
        if (self.current_frame != self._geometry_frame or key not in self._marker_columns
                or self._pick_document != (self.session,getattr(self,'_document_load_generation',0))):
            self.end_canvas_pick()
            return
        row = self.visible_markers()[self._marker_columns.index(key)]
        try:
            value = parse_marker_value(row['kind'],dict(points=self._vertices),self.current_frame)
        except ValueError as exc:
            self.canvas.pick_hint = tr(str(exc))
            self.canvas.update()
            return
        self.end_canvas_pick()
        self.apply_marker_value(row,value)
        if key in self._marker_columns:
            self.marker_table.setCurrentCell(0,self._marker_columns.index(key))
        self.canvas.update()

    def geometry_measurement(self,value):
        from core.scale_calibration import pixel_to_metric
        kind, points = value['kind'], value['points']
        def label(vertices,unit):
            values = measure_geometry(kind,vertices)
            if kind in ('angle','oriented_angle'):
                return f'{values[0]:.2f}°'
            return ' · '.join(f'{v:.2f} {unit}{"²" if i else ""}' for i,v in enumerate(values))
        text = label(points,'px')
        tip = [text, marker_text(value)]
        cal = self.current_committed_scale_calibration()
        if cal and kind in ('polyline','polygon'):
            ref = self.scale_view_reference(cal)
            if self.camera_enabled_for_display() and value['frame'] != ref:
                matrix = self.camera_reference_matrix(value['frame'],ref,expanded=False)
                points = [self.camera_canvas_transform_point(matrix,*p) for p in points]
            if all(p is not None for p in points):
                metric = [pixel_to_metric(cal,*p,origin_px=points[0]) for p in points]
                if all(p is not None and all(map(math.isfinite,p)) for p in metric):
                    try:
                        tip.insert(1,label(metric,'cm'))
                    except ValueError:
                        pass  # Degenerate projection. Keep the image measurement.
        return text,'\n'.join(tip)

    def draw_marker_geometry(self,painter):
        if self.command_mode_tabs.currentWidget() is not self.edit_tab_widget or self.edit_tabs.currentWidget() is not self.markers_tab_widget:
            return
        for row in self.visible_markers():
            if row['kind'] not in GEOMETRY_KINDS:
                continue
            if self.canvas_pick == ('geometry',row['key']):
                points = self._vertices if self._geometry_frame==self.current_frame else []
            else:
                value = marker_value(self.session,row['key'])
                points = value['points'] if value and value['frame']==self.current_frame else []
            if not points:
                continue
            pts = [QPointF(self.marker_widget_point(p)) for p in points]
            painter.save()
            painter.setPen(QPen(QColor('#ffe600'),2))
            for i,p in enumerate(pts):
                selected = self.canvas_pick == ('geometry',row['key']) and i == self._vertex_drag
                radius = 6. if selected else 3.
                painter.drawEllipse(p,radius,radius)
            if row['kind']=='polygon' and len(pts)>=3:
                pts.append(pts[0])
            for a,b in zip(pts,pts[1:]):
                painter.drawLine(a,b)
            painter.drawText(pts[0]+QPointF(6.,-5.),str(self.marker_name(row)))
            painter.restore()

    def draw_marker_arrows(self, painter):
        self.draw_marker_geometry(painter)
        if getattr(self, '_vector_start', None) and self._direction_drag is None:
            x, y, frame = self._vector_start
            if frame == self.current_frame:
                painter.save()
                painter.setPen(QPen(QColor('#ffe600'), 2))
                painter.drawEllipse(QPointF(self.marker_widget_point((x, y))), 5., 5.)
                painter.restore()
        for row, start, end in self.marker_arrows():
            key = row['key']
            if self.canvas_pick == ('direction', key) and self._direction_drag is not None:
                if self._drag_start:
                    start = self._direction_drag
                else:
                    end = self._direction_drag
            start, end = QPointF(start), QPointF(end)
            style = clean_marker_style('direction', row.get('style') or {})
            draw_direction_marker(painter, start, end, style)
            painter.save()
            painter.setPen(QColor(style['fill']))
            painter.drawText(end+QPointF(5., -6.), str(self.marker_name(row)))
            painter.restore()

    def nearby_vertex(self, points, pos):
        distances = [(QPointF(self.marker_widget_point(p))-pos).manhattanLength() for p in points]
        if distances and min(distances) <= 10:
            return distances.index(min(distances))

    def marker_arrow_event(self, event):
        kind = event.type()
        if self.canvas_pick and self.canvas_pick[0] == 'geometry' and self._vertex_drag is not None:
            if kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
                point = self.canvas.widget_to_video(event.position().toPoint(), allow_outside=True)
                if point is not None:
                    self._vertices[self._vertex_drag] = [round(v) for v in point]
                    self.canvas.update()
                if kind == QEvent.Type.MouseButtonRelease:
                    self._vertex_drag = None
                return True
        if self.canvas_pick and self.canvas_pick[0] in ('geometry','direction') and self._direction_drag is None:
            if kind == QEvent.Type.MouseButtonPress:
                if event.button() == Qt.RightButton and self.canvas_pick[0]=='geometry':
                    self.finish_geometry()
                    return True
                if event.button() == Qt.LeftButton:
                    if self.canvas_pick[0] == 'geometry' and self._vertices:
                        self._vertex_drag = self.nearby_vertex(self._vertices,event.position())
                        if self._vertex_drag is not None:
                            self.canvas.update()
                            return True
                    self._line_press = event.position().toPoint()
                    return True
            if kind == QEvent.Type.MouseButtonRelease and event.button()==Qt.LeftButton and self._line_press is not None:
                start, self._line_press = self._line_press, None
                end = event.position().toPoint()
                first = self._vector_start is None if self.canvas_pick[0]=='direction' else not self._vertices
                for pos in ([start,end] if first and (end-start).manhattanLength()>3 else [end]):
                    point = self.canvas.widget_to_video(pos,allow_outside=True)
                    if point is not None and self.canvas_pick:
                        self.accept_canvas_pick(*point)
                return True
        if (kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton
                and not self.canvas.marker_pick_active and self.command_mode_tabs.currentWidget() is self.edit_tab_widget
                and self.edit_tabs.currentWidget() is self.markers_tab_widget):
            for col,row in enumerate(self.visible_markers()):
                if row['kind'] not in GEOMETRY_KINDS:
                    continue
                value = marker_value(self.session,row['key'])
                if not value or value['frame'] != self.current_frame:
                    continue
                vertex = self.nearby_vertex(value['points'],event.position())
                if vertex is not None:
                    self.marker_table.setCurrentCell(0,col)
                    self.set_selected_marker()
                    if self.canvas_pick == ('geometry',row['key']):
                        self._vertex_drag = vertex
                    return True
            for row, start, end in self.marker_arrows():
                key = row['key']
                distances = [(QPointF(p)-event.position()).manhattanLength() for p in (start, end)]
                if min(distances) < 13 and self.prepare_for_annotation_edit():
                    self.start_canvas_pick(('direction', key), tr('Drag the direction endpoint. Esc cancels.'))
                    self._drag_start = distances[0] < distances[1]
                    other = self.marker_endpoint(key, self.current_frame) if self._drag_start else self.marker_position(key, self.current_frame)
                    self._vector_start = (round(other[0]), round(other[1]), self.current_frame)
                    self._direction_drag = start if self._drag_start else end
                    return True
        if getattr(self, '_direction_drag', None) is not None:
            if kind == QEvent.Type.MouseMove:
                self._direction_drag = event.position().toPoint()
                self.canvas.update()
                return True
            if kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                point = self.canvas.widget_to_video(event.position().toPoint(), allow_outside=True)
                if point is None:
                    self.end_canvas_pick()
                else:
                    self.accept_canvas_pick(*point)
                return True
        return False

    def pick_marker(self, x, y):
        key = self.picking_marker_key
        if key is None:
            return False
        row = next(row for row in self.visible_markers() if row['key'] == key)
        if row['kind'] == 'coordinate':
            self._marker_draft = dict(x=float(x), y=float(y), **self.geometry_observation((x, y)))
        else:
            hits = self.session.hit_test(self.current_frame, x, y)
            self._marker_draft = safe_int(hits[0].get('track_id'), None) if hits else None
        self.update_marker_preview()
        self.update_marker_table()
        return True

    def preview_marker_origin(self, x, y):
        if self.picking_marker_key == 'origin' and self._marker_draft is None:
            self.set_marker_origin_preview((x, y, int(self.current_frame)))

    def set_marker_origin_preview(self, point):
        changed = self._marker_origin_preview != point
        self._marker_origin_preview = point
        self.canvas.set_axis_preview_point(self.canvas.source_to_display_float(*point[:2]) if point else None)
        if changed:
            self.refresh_metric_grid_overlay()

    def update_marker_preview(self):
        previous = self.canvas.marker_preview
        self.canvas.marker_preview = None
        if self.picking_marker_key == 'origin':
            point = self._marker_origin_preview
            if self._marker_draft is not None:
                point = (self._marker_draft['x'], self._marker_draft['y'], self._marker_draft['frame'])
            self.set_marker_origin_preview(point if point and point[2] == self.current_frame else None)
        elif isinstance(self._marker_draft, dict) and self._marker_draft['frame'] == self.current_frame:
            row = next(row for row in self.visible_markers() if row['key'] == self.picking_marker_key)
            point = self.canvas.source_to_display_float(self._marker_draft['x'], self._marker_draft['y'])
            self.canvas.marker_preview = point, clean_marker_style('coordinate', row.get('style') or {})
        if previous != self.canvas.marker_preview:
            self.canvas.update()

    def coordinate_marker_overlay(self, frame_id):
        markers = []
        for row in self.visible_markers():
            if row['kind'] == 'coordinate' and row['key'] != 'origin':
                point = self.marker_position(row['key'], frame_id)
                if point is not None:
                    marker = (point, clean_marker_style('coordinate', row.get('style') or {}))
                    if marker not in markers:
                        markers.append(marker)
        return markers

    def edit_marker_text(self, key, *, initial=None):
        row = next((row for row in self.visible_markers() if row['key'] == key), None)
        if row is None or not self.prepare_for_annotation_edit():
            return
        self.clear_marker_draft()
        text = marker_text(marker_value(self.session, key)) if initial is None else initial
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Edit marker'))
        layout = QFormLayout(dialog)
        editor = QLineEdit(text, dialog, comma_separated=row['kind'] in ('coordinate', 'direction'))
        editor.selectAll()
        if row['kind'] == 'direction':
            editor.setPlaceholderText(tr('x1, y1 -- x2, y2 (Frame=n)'))
            editor.setMinimumWidth(280)
        field = editor
        if row['kind'] in GEOMETRY_KINDS:
            editor.setPlaceholderText(tr('Use x1,y1; x2,y2; … (Frame=n).'))
            editor.setMinimumWidth(320)
        elif row['kind']=='timestamp':
            editor.setPlaceholderText('HH:MM:SS / YYYY-MM-DDTHH:MM:SS')
        elif row['kind']=='choice':
            field = QComboBox(dialog)
            field.addItems(['',*(row.get('style') or {}).get('choices',[])])
            if field.count()==1:
                QMessageBox.information(self,tr('Choice'),tr('Double-click Style in Marker types to set choices.'))
                dialog.deleteLater()
                return
            field.setCurrentIndex(field.findText(text))
            field.currentTextChanged.connect(editor.setText)
            editor.hide()
        layout.addRow(QLabel(self.marker_name(row) + ':'), field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        buttons.setProperty("reviewerChoices", True)
        clear = QPushButton(tr('Clear'), buttons)
        buttons.addButton(clear, QDialogButtonBox.ButtonRole.DestructiveRole)
        clear.clicked.connect(editor.clear)
        clear.clicked.connect(dialog.accept)
        layout.addRow(buttons)
        try:
            while dialog.exec() == QDialog.DialogCode.Accepted:
                try:
                    value = parse_marker_value(row['kind'], editor.text(), self.current_frame, style=row.get('style'))
                    self.apply_marker_value(row, value)
                except ValueError as exc:
                    QMessageBox.warning(self, tr('Invalid marker'), tr(str(exc)))
                else:
                    break
        finally:
            dialog.deleteLater()

    def marker_graph(self):
        return {key: marker_value(self.session, key, kind='coordinate') for key in ('origin', 'hive')} | dict(
            self.session.working_info_points.get('markers') or {})

    def apply_marker_value(self, row, value):
        key, kind = row['key'], row['kind']
        frame = value if kind == 'frame' else value.get('frame') if isinstance(value, dict) else None
        if frame is not None and self.session.total_frames and frame > self.session.total_frames:
            raise ValueError('The marker frame is outside the video.')
        if value == marker_value(self.session, key):
            return
        boundary = analysis_boundary(key)
        if kind == 'frame' and boundary and value is not None:
            side, number = boundary
            paired_key = analysis_boundary_key('end' if side == 'start' else 'start', number)
            if any(item['key'] == paired_key and item['kind'] == 'frame' for item in self.visible_markers()):
                other = marker_value(self.session, paired_key)
                if other is not None and ((side == 'start' and value > other) or (side == 'end' and value < other)):
                    raise ValueError('Start must not be after End.')
        changes = {}
        if kind in ('text','number','choice','timestamp','box_id'):
            notes = dict(self.session.working_info_points.get('marker_notes', {}))
            if not set(notes.get(key, {})).difference({'frame'}):
                if value is not None:
                    notes[key] = {'frame':int(self.current_frame)}
                else:
                    notes.pop(key, None)
                changes['marker_notes'] = notes or None
        if kind == 'frame' and key in FRAME_MARKERS:
            _, operation, parameter = FRAME_MARKERS[key]
            self.confirm_and_apply(EditCommand(operation, {parameter: value}, note=f"Set {key}"), confirm=False)
        elif key in DEFAULT_TYPES and kind not in ('coordinate', 'direction') and kind == default_marker_kind(key):
            if self.commit_info_points({key: value, **changes}, note=f"Set {key}") and key == 'review_notes':
                if hasattr(self, 'operation_input_history'):
                    self.operation_input_history.queue('notes')
        else:
            values = self.marker_graph()
            previous = values.get('origin')
            if isinstance(previous, dict) and previous.get('direction_px') and (key == 'origin' or key in AXIS_KEYS):
                endpoint = self.marker_endpoint('origin', previous.get('frame', 1))
                if endpoint is not None and not any(values.get(k) for k in AXIS_KEYS):
                    values['x_positive'] = dict(kind='direction', x=previous['x'], y=previous['y'],
                                                frame=previous.get('frame') or 1, direction_px=list(endpoint))
                values['origin'] = {k: v for k, v in previous.items() if k not in ('direction_px', 'direction_observation')}
            if value is not None and kind == 'direction':
                value = dict(value, **self.geometry_observation((value['x'], value['y']), frame))
            values[key] = value
            if key in AXIS_KEYS:
                self.validate_axis_vectors(values)
            if kind == 'coordinate':
                keys = {item['key'] for item in self.marker_definitions() if item['kind'] == 'coordinate'}
                validate_marker_reference(key, reference_key(value), keys, values)
            self.commit_info_points({'markers': values, **changes}, note=f"Set {key}")
            if key in AXIS_KEYS or key == 'origin':
                self.refresh_display()
                self.refresh_metric_grid_overlay()
                self.canvas.update()

    def frame_hud_markers(self):
        markers = []
        for row in self.visible_markers():
            key = row['key']
            if row['kind'] == 'frame' and (key == 'capture_frame' or analysis_boundary(key)):
                value = marker_value(self.session, key)
                if value is not None:
                    markers.append((value, str(self.marker_name(row))))
        return markers

    def marker_reference_point(self, key):
        value = marker_coordinate(self.session, key)
        if value is None:
            return None
        x, y = safe_float(value['x']), safe_float(value['y'])
        if not (math.isfinite(x) and math.isfinite(y)):
            return None
        frame = safe_int(value.get('frame'), None)
        # Unframed source points must not depend on the current canvas transform.
        return x, y, frame or 1

    def marker_position(self, key, frame_id):
        point = self.marker_reference_point(key)
        if point is None:
            return None
        x, y, reference = point
        if self.camera_motion_enable_check.isChecked():
            return self.camera_canvas_transform_point(
                self.camera_reference_matrix(reference, frame_id, expanded=False), x, y)
        return x, y

    def missing_marker_columns(self, columns):
        missing = []
        columns = set(columns)
        for row in self.visible_markers():
            key = row['key']
            if key == 'hive' and {'nest_x_px', 'nest_y_px'} <= columns:
                continue
            column = self._boutlist_field_mapping.get(key)
            if not column:
                missing.append(tr('{v0} ({v1}): no mapping', v0=self.marker_name(row), v1=key))
            elif key not in columns:
                missing.append(tr('{v0}: missing Boutlist column {v1}', v0=self.marker_name(row), v1=column))
        if missing:
            return tr('Skipped markers. Set their columns in Display > Boutlist fields.') + '\n' + '\n'.join(missing)
        return ''

    def marker_boutlist_values(self, columns):
        legacy_fields = DEFAULT_TYPES.keys() - {'origin', 'hive', *AXIS_KEYS}
        return {row['key']: marker_text(marker_value(self.session, row['key']))
                for row in self.visible_markers() if row['key'] not in legacy_fields
                and row['key'] in columns and self._boutlist_field_mapping.get(row['key'])}

    def read_marker_boutlist_values(self, row):
        values, errors = {}, []
        definitions = {item['key']: item for item in self.visible_markers()}
        for key in self.marker_boutlist_values(row.index):
            definition = definitions[key]
            try:
                values[key] = parse_marker_value(definition['kind'], row[key], self.current_frame, style=definition.get('style'))
            except ValueError as exc:
                errors.append(f"{self.marker_name(definition)}: {tr(str(exc))}")
        boundaries = {boundary[1] for key in values if definitions[key]['kind'] == 'frame'
                      and (boundary := analysis_boundary(key))}
        for number in sorted(boundaries):
            start, end = (analysis_boundary_key(side, number) for side in ('start', 'end'))
            if any(key not in definitions or definitions[key]['kind'] != 'frame' for key in (start, end)):
                continue
            first, last = (values.get(key, marker_value(self.session, key)) for key in (start, end))
            if first is not None and last is not None and first > last:
                for key in (start, end):
                    if key in values:
                        values.pop(key)
                        errors.append(f"{self.marker_name(definitions[key])}: {tr('Start must not be after End.')}")
        coordinates = {item['key'] for item in self.marker_definitions() if item['kind'] == 'coordinate'}
        graph = {**self.marker_graph(), **values}
        if any(k in values for k in AXIS_KEYS):
            try:
                self.validate_axis_vectors(graph)
            except ValueError as exc:
                for key in AXIS_KEYS:
                    values.pop(key, None)
                errors.append(tr(str(exc)))
        for key, value in list(values.items()):
            if key not in coordinates:
                continue
            try:
                validate_marker_reference(key, reference_key(value), coordinates, graph)
            except ValueError as exc:
                values.pop(key)
                errors.append(f"{self.marker_name(definitions[key])}: {tr(str(exc))}")
        return values, '\n'.join(errors)

    def marker_box_styles(self):
        styles = {}
        for row in self.visible_markers():
            if row['kind'] != 'box_id' or not row.get('style'):
                continue
            track_id = safe_int(marker_value(self.session, row['key']), None)
            if track_id is not None and track_id not in styles:
                style = clean_marker_style('box_id', row['style'])
                color = QColor(style['color']).getRgb()[:3] if 'color' in style else None
                styles[track_id] = color, style.get('width')
        return styles
