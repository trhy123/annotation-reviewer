
from __future__ import annotations

import math

from PySide6.QtGui import QBrush, QColor, QPen, QPolygonF
from PySide6.QtCore import QObject, QEvent, QPointF, QSignalBlocker, Qt

from PySide6.QtWidgets import (
    QAbstractItemView, QFormLayout, QHeaderView, QHBoxLayout, QLineEdit, QSizePolicy,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.i18n import tr
from core.markers import (
    DEFAULT_TYPES, FRAME_MARKERS, analysis_boundary, analysis_boundary_key, default_marker_kind,
    clean_marker_style, marker_coordinate,
    marker_text, marker_value, parse_marker_value, reference_key,
    validate_marker_reference, with_origin,
)
from core.reviewer_core import EditCommand, display_track_id, safe_float, safe_int
from ui.help_text import set_help
from ui.marker_style_preview import MarkerStylePreviewDelegate, marker_label, show_marker_symbol
from ui.tables import ToggleSelectionTable
from ui.widgets import QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton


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
        controls.addStretch(1)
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
        table.setVerticalHeaderLabels([tr('Value'), tr('Symbol'), tr('Direction')])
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
                item.setText(marker_text(value))
                item.setToolTip(marker_text(marker_coordinate(self.session, key)) if row['kind'] == 'coordinate' and reference_key(value)
                                else item.text())
                show_marker_symbol(table.item(1, col), key, row['kind'], row.get('style'))
                direction = table.item(2, col)
                enabled = row['kind'] == 'coordinate' and isinstance(value, dict)
                direction.setFlags((Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled) if enabled else Qt.ItemFlag.NoItemFlags)
                endpoint = value.get('direction_px') if enabled else None
                label = '+X' if key == 'origin' else '↗'
                text = ', '.join(str(round(v)) for v in endpoint) if endpoint else tr('Pick')
                direction.setText(f'{label} {text}' if enabled else '—')
                direction.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                direction.setToolTip(tr('Click to pick the endpoint. Double-click to enter x, y or clear.') if enabled else '')
                if enabled:
                    width = max(table.fontMetrics().horizontalAdvance(direction.text()) + 34,
                                table.fontMetrics().horizontalAdvance(item.text()) + 12)
                    if table.columnWidth(col) < width:
                        table.setColumnWidth(col, width)
            if columns_changed:
                table.resizeColumnsToContents()
            if self.canvas_pick and self.canvas_pick[0] == 'direction':
                self.paint_pick_cell(True)
        picking = self.picking_marker_key is not None
        self.marker_set_btn.setText(tr('Apply') if picking else tr('Set'))
        self.marker_set_btn.setChecked(picking)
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


    def marker_cell_clicked(self, row, column):
        target = ('direction', self._marker_columns[column])
        if row == 2 and self.canvas_pick != target:
            if self.marker_table.item(row, column).flags() & Qt.ItemFlag.ItemIsEnabled and self.prepare_for_annotation_edit():
                self.marker_table.setCurrentCell(row, column)
                self.start_canvas_pick(target, tr('Pick the positive X direction. Esc cancels.') if target[1] == 'origin'
                                       else tr('Pick the direction endpoint. Esc cancels.'))
            return
        self.end_canvas_pick()
        if row == 1 and self.marker_table.item(row, column).isSelected():
            self.goto_marker(column, select_value=False)

    def marker_cell_double_clicked(self, row, column):
        self.end_canvas_pick()
        if row == 0:
            self.edit_marker_text(self._marker_columns[column])
        elif row == 2:
            self.edit_marker_direction(self._marker_columns[column])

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
        if kind == 'coordinate':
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
        elif kind == 'text':
            self.edit_marker_text(key)
            return
        self.statusBar().showMessage(tr('{v0} is not set.', v0=self.marker_name(row)), 4000)

    def set_selected_marker(self):
        column = self.selected_marker_column()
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
        if kind == 'text':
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
        self._pick_document = (self.session, getattr(self, '_document_load_generation', 0))
        self.canvas.pick_hint = hint
        self.canvas.marker_pick_active = True
        self.canvas.allow_outside_click = target[0] == 'direction'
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
        item = table.item(2, column)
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
        self.canvas_pick = None
        self._direction_drag = None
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
        if target[0] == 'direction':
            self.end_canvas_pick()
            self.set_marker_direction(target[1], (x, y))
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
            text = f"ID {hits[0]['track_id']}"
        self.end_canvas_pick()
        event['note'] = ' '.join(filter(None, [event.get('note'), text]))
        events[col] = event
        self.commit_info_events(events, note='Edit event note', edited_indices=(col,))
        return True

    def edit_marker_direction(self, key):
        from PySide6.QtWidgets import QInputDialog
        value = marker_value(self.session, key)
        if not isinstance(value, dict) or not self.prepare_for_annotation_edit():
            return
        document = getattr(self, '_document_load_generation', 0)
        endpoint = self.marker_endpoint(key, self.current_frame)
        text, accepted = QInputDialog.getText(self, tr('Direction'),
            tr('Direction endpoint x, y on the current video frame. Leave empty to clear.'),
            text=', '.join(str(round(v)) for v in endpoint) if endpoint is not None else '')
        if not accepted or getattr(self, '_document_load_generation', 0) != document or marker_value(self.session, key) != value:
            return
        try:
            point = None
            if text.strip():
                x, y = map(int, text.split(','))
                point = (x, y)
            self.set_marker_direction(key, point)
        except ValueError:
            QMessageBox.warning(self, tr('Direction'), tr('Invalid marker'))

    def set_marker_direction(self, key, point):
        row = next((r for r in self.visible_markers() if r['key'] == key and r['kind'] == 'coordinate'), None)
        value = marker_value(self.session, key)
        if not row or not isinstance(value, dict):
            return
        revised = dict(value)
        revised.pop('direction_px', None)
        revised.pop('direction_observation', None)
        if point is not None:
            base = self.marker_position(key, self.current_frame)
            if base is None or math.dist(base, point) < .5:
                self.statusBar().showMessage(tr('Choose an endpoint away from the marker.'), 4000)
                return
            revised['direction_px'] = list(point)
            revised['direction_observation'] = self.geometry_observation(point)
        self.apply_marker_value(row, revised)
        self.refresh_metric_grid_overlay()
        if key == 'origin':
            self.refresh_display()
        self.canvas.update()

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
        if (self.command_mode_tabs.currentWidget() is not self.edit_tab_widget
                or self.edit_tabs.currentWidget() is not self.markers_tab_widget):
            return
        for row in self.visible_markers():
            if row['kind'] != 'coordinate':
                continue
            key = row['key']
            point = self.marker_position(key, self.current_frame)
            end = self.marker_endpoint(key, self.current_frame)
            if point is not None and end is not None:
                yield key, self.marker_widget_point(point), self.marker_widget_point(end)

    def draw_marker_arrows(self, painter):
        for key, start, end in self.marker_arrows():
            if self.canvas_pick == ('direction', key) and getattr(self, '_direction_drag', None) is not None:
                end = self._direction_drag
            d = QPointF(end-start)
            unit = d / max(1., math.hypot(d.x(), d.y()))
            normal = QPointF(-unit.y(), unit.x())
            painter.save()
            color = QColor('#ffe600' if self.canvas_pick == ('direction', key) else '#23efff')
            painter.setPen(QPen(color, 2))
            painter.setBrush(color)
            painter.drawLine(start, end)
            tip = QPointF(end)
            base = tip - unit * 13.
            painter.drawPolygon(QPolygonF([tip, base + normal * 5., base - normal * 5.]))
            if key == 'origin':
                painter.drawText(end.x()+5, end.y()-6, '+X')
            painter.restore()

    def marker_arrow_event(self, event):
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton and not self.canvas.marker_pick_active:
            for key, _, end in self.marker_arrows():
                if (end-event.position().toPoint()).manhattanLength() < 13 and self.prepare_for_annotation_edit():
                    self.start_canvas_pick(('direction', key), tr('Drag the direction endpoint. Esc cancels.'))
                    self._direction_drag = end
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
        editor = QLineEdit(text, dialog)
        editor.selectAll()
        layout.addRow(QLabel(self.marker_name(row)), editor)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        clear = buttons.addButton(tr('Clear'), QDialogButtonBox.ButtonRole.DestructiveRole)
        clear.clicked.connect(editor.clear)
        clear.clicked.connect(dialog.accept)
        layout.addRow(buttons)
        try:
            while dialog.exec() == QDialog.DialogCode.Accepted:
                try:
                    value = parse_marker_value(row['kind'], editor.text(), self.current_frame)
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
        frame = value if kind == 'frame' else value.get('frame') if kind == 'coordinate' and isinstance(value, dict) else None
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
        if kind == 'frame' and key in FRAME_MARKERS:
            _, operation, parameter = FRAME_MARKERS[key]
            self.confirm_and_apply(EditCommand(operation, {parameter: value}, note=f"Set {key}"), confirm=False)
        elif key in DEFAULT_TYPES and kind != 'coordinate' and kind == default_marker_kind(key):
            if self.commit_info_points({key: value}, note=f"Set {key}") and key == 'review_notes':
                if hasattr(self, 'operation_input_history'):
                    self.operation_input_history.queue('notes')
        else:
            values = self.marker_graph()
            values[key] = value
            if kind == 'coordinate':
                keys = {item['key'] for item in self.marker_definitions() if item['kind'] == 'coordinate'}
                validate_marker_reference(key, reference_key(value), keys, values)
            self.commit_info_points({'markers': values}, note=f"Set {key}")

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
        if frame is None and (self.camera_motion_keyframes or self.camera_motion_by_frame):
            mapped = self.camera_canvas_point_to_source(x, y, 1)
            if mapped is not None:
                x, y = mapped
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
        legacy_fields = DEFAULT_TYPES.keys() - {'origin', 'hive'}
        return {row['key']: marker_text(marker_value(self.session, row['key']))
                for row in self.visible_markers() if row['key'] not in legacy_fields
                and row['key'] in columns and self._boutlist_field_mapping.get(row['key'])}

    def read_marker_boutlist_values(self, row):
        values, errors = {}, []
        definitions = {item['key']: item for item in self.visible_markers()}
        for key in self.marker_boutlist_values(row.index):
            definition = definitions[key]
            try:
                values[key] = parse_marker_value(definition['kind'], row[key], self.current_frame)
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
