from __future__ import annotations
from ui.browse_history import browse_selection
from PySide6.QtCore import QEvent, QObject
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QLineEdit as QtLineEdit, QTextEdit, QPlainTextEdit
from PySide6.QtWidgets import QAbstractScrollArea
from PySide6.QtWidgets import QAbstractSpinBox
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QGroupBox
from PySide6.QtWidgets import QHeaderView
from PySide6.QtWidgets import QTableWidget
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from shiboken6 import isValid
from core.reviewer_core import display_track_id
from core.reviewer_core import safe_int
import copy
import math
import pandas as pd
from ui.tables import configure_table_headers
from ui.widgets import QComboBox, QLineEdit


def text_editor(widget):
    return isinstance(widget,(QtLineEdit,QAbstractSpinBox,QTextEdit,QPlainTextEdit))


def playback_input_popup(widget):
    while widget is not None:
        if widget.property('playbackInputPopup'):
            return True
        widget=widget.parentWidget()
    return False


class PlaybackFocusFilter(QObject):
    """Keep main-window playback keys away from button focus; dialogs stay native."""
    def __init__(self,window):
        super().__init__(window)
        self.window=window

    def eventFilter(self,obj,event):
        w=self.window
        kind=event.type()
        if kind not in (QEvent.Type.MouseButtonPress,QEvent.Type.KeyPress):
            return False
        if not isinstance(obj,QWidget) or obj.window() not in (w,w.canvas):
            return False
        if playback_input_popup(obj):
            return False
        if kind==QEvent.Type.MouseButtonPress:
            current=obj
            while current is not None:
                if text_editor(current) or isinstance(current,QAbstractItemView):
                    return False
                current=current.parentWidget()
            w.focus_playback()
        if kind==QEvent.Type.KeyPress and not text_editor(QApplication.focusWidget()):
            if getattr(w,'_active_document_load',None) is None and w.playback_shortcut(event):
                return True
        return False


class InputMixin:
    def focus_playback(self):
        if QApplication.activeModalWidget() is None and QApplication.activePopupWidget() is None:
            for popup_name,edit_name in (('scale_segment_editor','scale_segment_length_edit'),('scale_angle_editor','scale_angle_edit')):
                popup=getattr(self,popup_name,None)
                if popup is not None and popup.isVisible():
                    getattr(self,edit_name).setFocus(Qt.FocusReason.OtherFocusReason)
                    return
            focus=QApplication.focusWidget()
            if focus is None or focus.window() in (self,self.canvas):
                host=getattr(self,'native_video_host',None)
                target=host if getattr(self,'canvas_is_native_overlay',False) and host is not None else self.canvas
                target.setFocus(Qt.FocusReason.MouseFocusReason)

    def playback_shortcut(self,event):
        if playback_input_popup(QApplication.focusWidget()):
            return False
        key,mods=event.key(),event.modifiers()
        ctrl=self.tracking_controller
        tracking_page=self.command_mode_tabs.currentWidget() is ctrl.panel
        if mods==Qt.KeyboardModifier.NoModifier and key==Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                if ctrl.buffer is not None and ctrl.buffer.mode=='Auto' and ctrl.engine is not None:
                    ctrl.start_auto(from_keyboard=True)
                else:
                    self.toggle_play()
            return True
        if (not mods and key in (Qt.Key.Key_Return,Qt.Key.Key_Enter)
                and tracking_page and ctrl.curve_preview is None):
            if not event.isAutoRepeat():
                ctrl.start_auto(from_keyboard=True)
            return True
        if not mods and key in (Qt.Key.Key_X,Qt.Key.Key_C,Qt.Key.Key_Z):
            if key==Qt.Key.Key_Z:
                if not event.isAutoRepeat():
                    self.toggle_playback_speed()
            else:
                self.step_playback_speed(1 if key==Qt.Key.Key_C else -1)
            return True
        if key==Qt.Key.Key_C and mods==Qt.KeyboardModifier.AltModifier:
            if not event.isAutoRepeat() and (self.active_track_id is not None or self.id_edit.text().strip()):
                choices=[self.class_combo.itemText(i) for i in range(self.class_combo.count())
                         if self.class_combo.itemText(i).strip().lower()!='multiple']
                if choices:
                    current=self.class_combo.currentText()
                    self.class_combo.setCurrentText(choices[(choices.index(current)+1)%len(choices)] if current in choices else choices[0])
                    self.command_class()
            return True
        return False

    def create_native_video_host(self) -> QWidget:
        host = QWidget()
        host.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        host.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        host.setMouseTracking(True)
        host.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        host.setStyleSheet("background: black;")
        host.installEventFilter(self)
        return host

    def recreate_native_video_host(self) -> None:
        self.destroy_native_video_host()
        self.ensure_native_video_host()
        if hasattr(self, "canvas"):
            self.show_canvas_surface()

    def destroy_native_video_host(self) -> None:
        if not hasattr(self, "video_stack"):
            return
        old = getattr(self, "native_video_host", None)
        if old is not None:
            try:
                old.removeEventFilter(self)
            except Exception:
                pass
            try:
                if self.video_stack.indexOf(old) >= 0:
                    self.video_stack.removeWidget(old)
            except Exception:
                pass
            try:
                old.hide()
                old.setParent(None)
                old.deleteLater()
            except Exception:
                pass
        self.native_video_host = None

    def ensure_native_video_host(self) -> QWidget:
        host = getattr(self, "native_video_host", None)
        if host is not None:
            try:
                if self.video_stack.indexOf(host) >= 0:
                    return host
            except Exception:
                pass
            self.destroy_native_video_host()
        host = self.create_native_video_host()
        host.hide()
        self.native_video_host = host
        self.video_stack.insertWidget(0, host)
        return host

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape and self.cancel_ids_selection():
            return True
        if (isinstance(obj, QTableWidget) and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_A and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self.select_all_table(obj)
            return True
        if (isinstance(obj, QTableWidget) and event.type() == QEvent.Type.KeyPress
                and event.key() == Qt.Key.Key_C and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and obj in [self.frame_table, self.track_table, self.manual_frame_table, self.manual_summary_table,
                            *self.ids_tables.values()]):
            self.keyPressEvent(event)
            return True
        if obj in (getattr(self, '_transport_panel', None), getattr(self, 'video_container', None)) and event.type() in {
            QEvent.Type.Resize, QEvent.Type.LayoutRequest, QEvent.Type.Show,
        }:
            QTimer.singleShot(0, self.position_play_button)
        if isinstance(obj, QWidget) and obj in getattr(self, "_undo_focus_snapshots", {}):
            if event.type() == QEvent.Type.FocusIn:
                kind = self._undo_focus_snapshots[obj][0]
                snapshot = self.manual_state_snapshot() if kind == "manual" else self.camera_state_snapshot()
                self._undo_focus_snapshots[obj] = (kind, self.undo_widget_text(obj), snapshot)
            elif event.type() == QEvent.Type.FocusOut:
                self.commit_focus_undo_if_changed(obj)
        if obj is getattr(self, "native_video_host", None) and self.mpv_native_window_enabled():
            if self.handle_native_video_event(event):
                return True
        if obj is getattr(self, "video_container", None) and event.type() in {
            QEvent.Type.Resize,
            QEvent.Type.Move,
            QEvent.Type.Show,
            QEvent.Type.Hide,
        }:
            QTimer.singleShot(0, self.sync_native_overlay_geometry)
        return super().eventFilter(obj, event)

    def undo_widget_text(self, widget: QWidget) -> str:
        if isinstance(widget, QLineEdit):
            return widget.text()
        if isinstance(widget, QComboBox):
            return widget.currentText()
        if isinstance(widget, QCheckBox):
            return "1" if widget.isChecked() else "0"
        return ""

    def register_focus_undo_widget(self, widget: QWidget, kind: str) -> None:
        if kind not in {"manual", "camera"}:
            return
        self._undo_focus_snapshots[widget] = (kind, self.undo_widget_text(widget), {})
        widget.installEventFilter(self)

    def commit_focus_undo_if_changed(self, widget: QWidget) -> None:
        record = self._undo_focus_snapshots.get(widget)
        if not record:
            return
        kind, old_text, snapshot = record
        new_text = self.undo_widget_text(widget)
        if new_text == old_text or not snapshot:
            return
        if kind == "manual" and self.manual_bundle is not None:
            self.manual_undo_stack.append(copy.deepcopy(snapshot))
            self.manual_redo_stack.clear()
            history_ids, history_frames = self.manual_control_history_context(
                widget,
                new_text,
                old_text,
            )
            self.add_history_event(
                "manual_control",
                f"{self.undo_widget_history_name(widget)}: {old_text} -> {new_text}",
                ids=history_ids,
                frames=history_frames,
            )
        elif kind == "camera":
            self.camera_undo_stack.append(copy.deepcopy(snapshot))
            self.camera_redo_stack.clear()
            self.add_history_event(
                "camera_control",
                f"{self.undo_widget_history_name(widget)}: {old_text} -> {new_text}",
                ids=(f"Anchor {int(self.selected_camera_anchor_index) + 1}" if self.selected_camera_anchor_index is not None else ""),
                frames=str(int(self.current_frame)) if self.current_frame in self.camera_motion_keyframes else "",
            )
        self._undo_focus_snapshots[widget] = (kind, new_text, {})

    def manual_control_history_context(
        self,
        widget: QWidget,
        new_text: str,
        old_text: str = "",
    ) -> tuple[str, str]:
        """Return user-facing ID/range columns for Match control edits."""
        ids_widget = getattr(self, "match_bind_ids_edit", None)
        range_widget = getattr(self, "match_bind_range_edit", None)
        if widget not in {ids_widget, range_widget}:
            return "", ""
        ids = (
            (str(new_text).strip() or str(old_text).strip())
            if widget is ids_widget
            else str(ids_widget.text()).strip()
        )
        frames = (
            (str(new_text).strip() or str(old_text).strip())
            if widget is range_widget
            else str(range_widget.text()).strip()
        )
        if not frames:
            frames = str(int(self.current_frame))
        return ids, frames

    def undo_widget_history_name(self, widget: QWidget) -> str:
        names = {
            "match_capture_spin": "Capture frame",
            "match_trk_capture_spin": "Capture in trk",
            "match_trk_first_spin": "Start of trk",
            "match_trk_last_spin": "End of trk",
            "match_trk_fps_spin": "TRK FPS",
            "match_trk_reverse_check": "TRK reversed",
            "match_shift_spin": "Frame offset",
            "match_dx_spin": "X offset",
            "match_dy_spin": "Y offset",
            "match_bind_ids_edit": "Involved IDs",
            "match_bind_range_edit": "Bind range",
        }
        for attr, label in names.items():
            if getattr(self, attr, None) is widget:
                return label
        return widget.objectName() or widget.__class__.__name__

    def handle_native_video_event(self, event) -> bool:
        etype = event.type()
        if etype == QEvent.Type.Wheel:
            if (getattr(self, "_native_middle_drag", False)
                    or event.buttons() & Qt.MouseButton.MiddleButton):
                return True
            delta = (event.angleDelta().y() or event.angleDelta().x()
                     or event.pixelDelta().y() or event.pixelDelta().x())
            if delta == 0:
                return True
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                direction = 1 if delta > 0 else -1
                self.native_video_zoom_value = max(-4.0, min(4.0, float(self.native_video_zoom_value) + 0.12 * direction))
                self.mpv_command(["set_property", "video-zoom", float(self.native_video_zoom_value)], tries=2)
                self.canvas.zoom = math.pow(2.0, float(self.native_video_zoom_value))
                self.canvas.update()
            else:
                step = 10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
                self.step_frame(step if delta < 0 else -step)
            return True
        if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.MiddleButton:
            self._native_middle_drag = True
            self._native_last_mouse = event.position().toPoint()
            return True
        if etype == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.MiddleButton:
            self._native_middle_drag = False
            return True
        if etype == QEvent.Type.MouseMove and getattr(self, "_native_middle_drag", False):
            pos = event.position().toPoint()
            last = getattr(self, "_native_last_mouse", pos)
            delta = pos - last
            self._native_last_mouse = pos
            w = max(1, self.native_video_host.width())
            h = max(1, self.native_video_host.height())
            pan_gain = 0.8
            self.native_video_pan_x = max(-3.0, min(3.0, float(self.native_video_pan_x) + float(delta.x()) / float(w) * pan_gain))
            self.native_video_pan_y = max(-3.0, min(3.0, float(self.native_video_pan_y) + float(delta.y()) / float(h) * pan_gain))
            self.mpv_command(["set_property", "video-pan-x", float(self.native_video_pan_x)], tries=1)
            self.mpv_command(["set_property", "video-pan-y", float(self.native_video_pan_y)], tries=1)
            self.canvas.pan += delta
            return True
        return False

    def canvas_view_values_for_mpv(self, *, native_window: bool = False) -> tuple[float, float, float]:
        zoom_value = max(-4.0, min(4.0, math.log(max(0.05, float(self.canvas.zoom)), 2.0)))
        self.canvas._update_rects()
        if native_window:
            pan_x = float(self.canvas.pan.x()) / float(max(1, self.canvas.width())) * 1.6
            pan_y = float(self.canvas.pan.y()) / float(max(1, self.canvas.height())) * 1.6
        else:
            draw_w = max(1.0, float(self.canvas._draw_rect.width() or self.canvas.width() or 1))
            draw_h = max(1.0, float(self.canvas._draw_rect.height() or self.canvas.height() or 1))
            pan_x = float(self.canvas.pan.x()) / draw_w
            pan_y = float(self.canvas.pan.y()) / draw_h
        pan_x = max(-3.0, min(3.0, pan_x))
        pan_y = max(-3.0, min(3.0, pan_y))
        return zoom_value, pan_x, pan_y

    def sync_player_view_to_canvas(self) -> None:
        if not self.native_playback_enabled() or not self.mpv_available:
            return
        zoom_value, pan_x, pan_y = self.canvas_view_values_for_mpv(native_window=self.mpv_native_window_enabled())
        self.native_video_zoom_value = zoom_value
        self.native_video_pan_x = pan_x
        self.native_video_pan_y = pan_y
        if self.mpv_gl_playback_enabled() and self.mpv_gl_renderer is not None:
            try:
                self.mpv_gl_renderer.set_double_property("video-zoom", zoom_value)
                self.mpv_gl_renderer.set_double_property("video-pan-x", pan_x)
                self.mpv_gl_renderer.set_double_property("video-pan-y", pan_y)
                # Apply all mpv view properties before requesting a single
                # shared video/overlay paint. Rendering a staging FBO before
                # these properties arrived made the overlay visibly lead pan.
                self.canvas.request_mpv_direct_render_once()
            except Exception as exc:
                self.statusBar().showMessage(f"mpv_gl view sync failed: {exc}")
            return
        if self.mpv_native_window_enabled():
            self.mpv_command(["set_property", "video-zoom", float(zoom_value)], tries=1)
            self.mpv_command(["set_property", "video-pan-x", float(pan_x)], tries=1)
            self.mpv_command(["set_property", "video-pan-y", float(pan_y)], tries=1)

    def position_play_button(self) -> None:
        panel = getattr(self, '_transport_panel', None)
        row = getattr(self, '_transport_row', None)
        if panel is None or row is None or not isValid(panel) or not isValid(row):
            return
        left = row.itemAt(0).widget()
        transport = row.itemAt(1).widget()
        right = row.itemAt(2).widget()
        margins = panel.layout().contentsMargins()
        transport_width = transport.minimumSizeHint().width()
        available = panel.width() - margins.left() - margins.right() - 2 * row.spacing() - transport_width
        center = panel.width() / 2
        video = getattr(self, 'video_container', None)
        if video is not None and isValid(video):
            origin = panel.mapFromGlobal(video.mapToGlobal(video.rect().topLeft()))
            center = origin.x() + video.width() / 2
        # Clamp to the closest possible center while keeping both wings visible.
        left_width = round(center - margins.left() - row.spacing() - transport_width / 2)
        left_width = max(left.minimumSizeHint().width(), min(left_width, available - right.minimumSizeHint().width()))
        right_width = max(1, available - left_width)
        for index, width in ((0, max(1, left_width)), (2, right_width)):
            if row.stretch(index) != width:
                row.setStretch(index, width)

    def create_ids_section(self, title: str) -> tuple[QGroupBox, QTableWidget]:
        group = QGroupBox("")
        group.setObjectName(f"ids_section_{title.lower().replace(' ', '_')}")
        group.setStyleSheet("QGroupBox { border: 0px; margin-top: 0px; } QGroupBox::title { height: 0px; }")
        layout = QVBoxLayout(group)
        layout.setContentsMargins(0, 0, 0, 0)
        table = QTableWidget()
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.cellClicked.connect(lambda row, col, source=table: self.ids_table_clicked(row, col, source))
        table.itemSelectionChanged.connect(lambda source=table: self.ids_table_selection_changed(source))
        table.setStyleSheet("QTableWidget::item:selected { background: rgb(255, 230, 0); color: black; }")
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setDefaultSectionSize(96)
        table.setSizeAdjustPolicy(QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
        configure_table_headers(table)
        layout.addWidget(table)
        return group, table

    def cancel_pending_modes(self) -> None:
        if hasattr(self, "tracking_controller"):
            self.tracking_controller.pause()
        self.finalize_continuous_change()
        self.id_pick_mode = False
        self.id_pick_first = None
        self.setting_hive = False
        self.canvas.set_axis_preview_point(None)
        self.setting_identity_point = None
        self.setting_axis_origin = False
        self.setting_camera_motion_anchor = False
        self.clear_camera_anchor_selection(refresh=False)
        self.picking_avoid_color = False
        self.canvas.allow_outside_click = False
        if hasattr(self, "camera_motion_set_anchor_btn"):
            self.camera_motion_set_anchor_btn.blockSignals(True)
            self.camera_motion_set_anchor_btn.setChecked(False)
            self.camera_motion_set_anchor_btn.blockSignals(False)
        if hasattr(self, "hive_btn"):
            self.hive_btn.blockSignals(True)
            self.hive_btn.setChecked(False)
            self.hive_btn.blockSignals(False)
        for name in ("captor_point_btn", "victim_point_btn"):
            if hasattr(self, name):
                button = getattr(self, name)
                button.blockSignals(True)
                button.setChecked(False)
                button.blockSignals(False)
        for widget in [self.change_xy_check, self.change_wh_check, self.change_xywh_check, self.change_draw_check]:
            widget.blockSignals(True)
            widget.setChecked(False)
            widget.blockSignals(False)
        if hasattr(self, "apply_change_btn"):
            self.apply_change_btn.blockSignals(True)
            self.apply_change_btn.setChecked(False)
            self.apply_change_btn.setText("Change")
            self.apply_change_btn.blockSignals(False)
        if hasattr(self, "choose_range_btn"):
            self.choose_range_btn.blockSignals(True)
            self.choose_range_btn.setChecked(False)
            self.choose_range_btn.blockSignals(False)
        self.clear_pending_draw()
        self.sync_box_edit_modes()
        self.statusBar().showMessage("Operation canceled.")

    def apply_current_pending_operation(self) -> None:
        if self.change_continuous_check.isChecked() and self.apply_change_btn.isChecked():
            self.submit_change_edit("enter")
            return
        if self.selected_camera_anchor_index is not None:
            self.add_camera_motion_keyframe()
            return
        if self.setting_camera_motion_anchor:
            self.toggle_camera_motion_anchor_mode(False)
            return
        if self.pending_draw_context == "select_range":
            self.exit_box_range_select()
            self.statusBar().showMessage("Range selection canceled.")
            return
        if self.edit_tabs.currentWidget() is not None and self.edit_tabs.tabText(self.edit_tabs.currentIndex()) == "Box":
            if hasattr(self, "apply_change_btn") and self.apply_change_btn.isChecked():
                self.submit_change_edit("enter")

    def handle_canvas_confirm_requested(self) -> None:
        """Handle canvas right-click without conflating it with Enter."""
        if self.change_continuous_check.isChecked() and self.apply_change_btn.isChecked():
            self.submit_change_edit("right")
            return
        on_camera_panel = (
            hasattr(self, "camera_tab_widget")
            and hasattr(self, "command_mode_tabs")
            and self.command_mode_tabs.currentWidget() is self.camera_tab_widget
        )
        keyframes = sorted(int(frame) for frame in self.camera_motion_keyframes)
        if on_camera_panel and int(self.current_frame) in keyframes:
            if len(keyframes) > 1:
                current_pos = keyframes.index(int(self.current_frame))
                next_frame = keyframes[(current_pos + 1) % len(keyframes)]
                self.sync_video_to_frame(int(next_frame), update_panels=True)
            else:
                self.statusBar().showMessage("No other camera keyframe is available.")
            return
        self.apply_current_pending_operation()

    @browse_selection
    def move_selection(self, direction: str) -> None:
        if not self.active_uid:
            return
        uid = self.session.neighbor_uid(self.active_uid, direction, self.current_frame)
        if uid:
            self.release_id_input_user_ownership()
            row = self.session.row_by_uid(uid)
            if row is not None:
                tid = safe_int(row.get("track_id"), None)
                if tid is not None:
                    self.selected_track_ids = {tid}
                    self.active_track_id = tid
                    self.active_uid = uid
                    self.set_range_to_selected_all()
                    self.show_frame(self.current_frame, update_panels=True)

    @browse_selection
    def select_all_table(self, table) -> None:
        if table not in getattr(self, 'ids_tables', {}).values():
            table.selectAll()
            if table is self.manual_summary_table and table.rowCount():
                self.manual_summary_clicked(max(0, table.currentRow()), 0)
            return
        self._table_updating = True
        try:
            for source in self.ids_tables.values():
                if source is table:
                    source.selectAll()
                else:
                    source.clearSelection()
        finally:
            self._table_updating = False
        self.ids_table_selection_changed(table, all_frames=True)

    @browse_selection
    def select_all_current_frame(self) -> None:
        self.release_id_input_user_ownership()
        rows = self.session.frame_rows(self.current_frame, drawable_only=True)
        tracks = pd.to_numeric(rows.get("track_id"), errors="coerce").dropna().astype(int)
        self.selected_track_ids = set(tracks.tolist())
        self.selected_uids = set(str(uid) for uid in rows.get("_review_uid", pd.Series(dtype=str)).dropna().tolist())
        if self.selected_track_ids:
            active = rows.iloc[-1]
            self.active_track_id = safe_int(active.get("track_id"), sorted(self.selected_track_ids)[0])
            self.active_uid = str(active.get("_review_uid"))
        self.show_frame(self.current_frame, update_panels=True)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if getattr(self,'_active_document_load',None) is not None:
            event.ignore()
            return
        if not text_editor(QApplication.focusWidget()) and self.playback_shortcut(event):
            return
        key = event.key()
        mods = event.modifiers()
        if key == Qt.Key.Key_Escape and self.cancel_ids_selection():
            return
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active() and key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            return
        ctrl = self.tracking_controller
        if ctrl.curve_preview is not None and not isinstance(QApplication.focusWidget(), (QLineEdit, QAbstractSpinBox, QComboBox)):
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                ctrl.apply_curve(); return
            if key == Qt.Key.Key_Escape:
                ctrl.discard_curve(); return
            if key == Qt.Key.Key_Delete:
                ctrl.curve_anchor(remove=True); return
        if ctrl.buffer is not None and not isinstance(QApplication.focusWidget(), (QLineEdit, QAbstractSpinBox, QComboBox)):
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                ctrl.finish()
                return
            if key == Qt.Key.Key_Escape:
                ctrl.cancel()
                return
            if key == Qt.Key.Key_Delete:
                ctrl.delete_point()
                return
        if key == Qt.Key.Key_Delete and self.scale_edit_active and self.scale_selected_point is not None:
            if self.scale_delete_selected_point():
                return
        if key == Qt.Key.Key_Escape and self.scale_edit_active:
            if self.scale_angle_editor is not None:
                self.close_scale_angle_editor()
                self.refresh_scale_bar_overlay()
            elif self.scale_segment_editor is not None:
                self.close_scale_segment_editor()
            elif self.scale_selected_point is not None:
                self.scale_selected_point = None
                self.refresh_scale_bar_overlay()
            elif self.scale_selected_lines:
                self.scale_selected_lines = []
                self.close_scale_angle_editor()
                self.refresh_scale_bar_overlay()
            else:
                self.cancel_scale_edit()
            return
        if key in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and self.scale_angle_editor is not None:
            self.commit_scale_angle_editor()
            return
        if key in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and self.scale_segment_editor is not None:
            self.commit_scale_segment_editor()
            return
        if self.scale_edit_active and self.scale_selected_point is not None and key in {Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down} and not (mods & Qt.KeyboardModifier.ControlModifier):
            dx = -1 if key == Qt.Key.Key_Left else (1 if key == Qt.Key.Key_Right else 0)
            dy = -1 if key == Qt.Key.Key_Up else (1 if key == Qt.Key.Key_Down else 0)
            if self.nudge_selected_scale_point(dx, dy):
                return
        if self.selected_camera_anchor_index is not None and key in {Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down} and not (mods & Qt.KeyboardModifier.ControlModifier):
            points = self.normalise_camera_points(self.camera_motion_keyframes.get(int(self.current_frame)) or self.interpolated_camera_anchors(int(self.current_frame)))
            if not points or int(self.selected_camera_anchor_index) >= len(points):
                self.statusBar().showMessage("Set this camera anchor with a canvas click before moving it.")
                return
            idx = max(0, min(int(self.selected_camera_anchor_index), len(points) - 1))
            dx = -1 if key == Qt.Key.Key_Left else (1 if key == Qt.Key.Key_Right else 0)
            dy = -1 if key == Qt.Key.Key_Up else (1 if key == Qt.Key.Key_Down else 0)
            x, y = points[idx]
            self.set_camera_motion_anchor_at(float(x + dx), float(y + dy))
            return
        if (
            key == Qt.Key.Key_Delete
            and self.camera_page_active()
            and not self.camera_motion_table.hasFocus()
            and self.delete_camera_table_selection()
        ):
            return
        if key == Qt.Key.Key_Escape:
            self.cancel_pending_modes()
            self.clear_selection()
            return
        if key in {Qt.Key.Key_Return, Qt.Key.Key_Enter}:
            self.apply_current_pending_operation()
            return
        if key == Qt.Key.Key_A and mods & Qt.KeyboardModifier.ControlModifier:
            self.select_all_current_frame()
            return
        if key in (Qt.Key.Key_Left,Qt.Key.Key_Right) and mods & Qt.KeyboardModifier.AltModifier and not mods & Qt.KeyboardModifier.ShiftModifier:
            self.browse_history.browse(-1 if key==Qt.Key.Key_Left else 1,selection=bool(mods & Qt.KeyboardModifier.ControlModifier))
            return
        if key == Qt.Key.Key_Left or (key == Qt.Key.Key_D and not mods & Qt.KeyboardModifier.ControlModifier):
            if mods & Qt.KeyboardModifier.ControlModifier:
                self.move_selection("left")
            else:
                amount = 5 if mods & Qt.KeyboardModifier.ShiftModifier else 0
                self.step_frame(-max(1,int(round(self.session.fps*amount))) if amount else -1)
            return
        if key == Qt.Key.Key_Right or (key == Qt.Key.Key_F and not mods & Qt.KeyboardModifier.ControlModifier):
            if mods & Qt.KeyboardModifier.ControlModifier:
                self.move_selection("right")
            else:
                amount = 5 if mods & Qt.KeyboardModifier.ShiftModifier else 0
                self.step_frame(max(1,int(round(self.session.fps*amount))) if amount else 1)
            return
        if key == Qt.Key.Key_Up and mods & Qt.KeyboardModifier.ControlModifier:
            self.move_selection("up")
            return
        if key == Qt.Key.Key_Down and mods & Qt.KeyboardModifier.ControlModifier:
            self.move_selection("down")
            return
        if key == Qt.Key.Key_Delete and (self.active_track_id is not None or self.id_edit.text().strip()):
            self.command_delete()
            return
        if key == Qt.Key.Key_M and self.active_track_id is not None and self.id_edit_page_active():
            if not self.merge_target_edit.text().strip():
                self.merge_target_edit.setText(str(self.active_track_id))
            else:
                source_ids = self.parse_id_text(self.merge_source_edit.text())
                if int(self.active_track_id) != safe_int(self.merge_target_edit.text(), None):
                    source_ids.add(int(self.active_track_id))
                    self.merge_source_edit.setText(
                        ", ".join(display_track_id(value) for value in sorted(source_ids))
                    )
            return
        super().keyPressEvent(event)
