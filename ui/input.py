from __future__ import annotations
from app.i18n import tr
from ui.browse_history import browse_selection
from PySide6.QtCore import QEvent, QObject
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QLineEdit as QtLineEdit, QTextEdit, QPlainTextEdit
from PySide6.QtWidgets import QAbstractScrollArea
from PySide6.QtWidgets import QAbstractSpinBox
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QCheckBox
from ui.widgets import QGroupBox
from PySide6.QtWidgets import QHeaderView
from ui.widgets import QTableWidget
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
        if (kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease)
                and getattr(w, '_suggested_bar', None)
                and (kind == QEvent.Type.MouseButtonPress or getattr(w, '_suggestion_drag', None) is not None)
                and isinstance(obj, QWidget) and (obj.window() in (w, w.canvas) or w.isAncestorOf(obj))
                and w.handle_bar_suggestion(obj, event)):
            return True
        if kind not in (QEvent.Type.MouseButtonPress,QEvent.Type.KeyPress,QEvent.Type.ShortcutOverride):
            return False
        # One application filter also covers modal dialogs, where main-window actions are inactive.
        if (kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) and isinstance(obj, QWidget)
                and event.modifiers() == Qt.KeyboardModifier.AltModifier
                and event.key() in (Qt.Key.Key_L, Qt.Key.Key_T) and obj.window() is not w
                and not getattr(w, '_closing', False) and w.isVisible()
                and (w.isAncestorOf(obj) or QApplication.activeWindow() is obj.window())):
            event.accept()
            if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
                (w.cycle_ui_language if event.key() == Qt.Key.Key_L else w.cycle_ui_theme)()
            return True
        if not isinstance(obj,QWidget) or obj.window() not in (w,w.canvas):
            return False
        if playback_input_popup(obj):
            return False
        if kind in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride) and event.key() == Qt.Key.Key_Escape:
            if kind == QEvent.Type.ShortcutOverride:
                if w.manual_worker_running() or w.manual_local_match_running():
                    event.accept()
                    return True
            elif w.cancel_manual_tasks():
                return True
            elif (api := getattr(w,'reviewer_api',None)) is not None and not getattr(w,'pending_draw_box',None):
                for task, callback in reversed(list(api.tasks.values())):
                    if (callback and task['status']=='running' and task['kind'] in
                            ('roi_fit','pose_import','pack_sleap','inference','inference_replay','video','csv','save')):
                        api._cancel_job(task['job_id'])
                        return True
                return False
        if kind==QEvent.Type.MouseButtonPress:
            current=obj
            while current is not None:
                if text_editor(current) or isinstance(current,QAbstractItemView):
                    return False
                current=current.parentWidget()
            w.focus_playback()
        if kind==QEvent.Type.KeyPress and not text_editor(QApplication.focusWidget()):
            if w.playback_shortcut(event):
                return True
        return False


class InputMixin:
    def focus_playback(self):
        if getattr(self,'_closing',False) or not isValid(self):return
        if QApplication.activeModalWidget() is None and QApplication.activePopupWidget() is None:
            for popup_name,edit_name in (('scale_segment_editor','scale_segment_length_edit'),('scale_angle_editor','scale_angle_edit')):
                popup=getattr(self,popup_name,None)
                if popup is not None and popup.isVisible():
                    getattr(self,edit_name).setFocus(Qt.FocusReason.OtherFocusReason)
                    return
            focus=QApplication.focusWidget()
            if focus is None or focus.window() in (self,self.canvas):
                self.canvas.setFocus(Qt.FocusReason.MouseFocusReason)

    def playback_shortcut(self,event):
        if playback_input_popup(QApplication.focusWidget()):
            return False
        key,mods=event.key(),event.modifiers()
        if mods == Qt.KeyboardModifier.NoModifier:
            if key == Qt.Key.Key_Comma:
                self.first_btn.click()
                return True
            if key == Qt.Key.Key_Period:
                self.last_btn.click()
                return True
        if not mods and key in (Qt.Key.Key_BracketLeft, Qt.Key.Key_BracketRight):
            if self.active_track_id is not None:
                (self.seg_first_btn if key == Qt.Key.Key_BracketLeft else self.seg_last_btn).click()
            return True
        ctrl=self.tracking_controller
        tracking_page=self.command_mode_tabs.currentWidget() is ctrl.panel
        if mods==Qt.KeyboardModifier.NoModifier and key==Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                if ctrl.buffer is not None and ctrl.buffer.mode=='Auto' and ctrl.engine is not None:
                    ctrl.start_auto(from_keyboard=True)
                else:
                    self.toggle_play()
            return True
        if not mods and key == Qt.Key.Key_R:
            if not event.isAutoRepeat():
                self.reverse_play_check.setChecked(not self.reverse_play_check.isChecked())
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

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is getattr(self, 'main_splitter', None) and event.type() == QEvent.Type.Resize:
            QTimer.singleShot(0, self.apply_right_panel_width)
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
                if kind == "match":
                    snapshot = self.match_metadata_undo_snapshot()
                elif kind == "manual":
                    snapshot = self.manual_state_snapshot()
                else:
                    snapshot = self.camera_state_snapshot(include_session_df=False)
                self._undo_focus_snapshots[obj] = (kind, self.undo_widget_text(obj), snapshot)
            elif event.type() == QEvent.Type.FocusOut:
                self.commit_focus_undo_if_changed(obj)
        return super().eventFilter(obj, event)

    def undo_widget_text(self, widget: QWidget) -> str:
        if isinstance(widget, QLineEdit):
            return widget.text()
        if isinstance(widget, QComboBox):
            return widget.currentText()
        if isinstance(widget, QCheckBox):
            if widget.isTristate():
                return str(widget.checkState().value)
            return "1" if widget.isChecked() else "0"
        return ""

    def register_focus_undo_widget(self, widget: QWidget, kind: str) -> None:
        if kind not in {"manual", "camera", "match"}:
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
        if kind == "match" and (self.session.annotation_path or not self.session.working_df.empty):
            if snapshot["_match_metadata"] == self.current_manual_boutlist_fields():
                return
            self.manual_undo_stack.append(snapshot)
            self.manual_redo_stack.clear()
            self.add_history_event("match_metadata", f"{self.undo_widget_history_name(widget)}: {old_text} → {new_text}")
            self.update_window_title()
        elif kind == "manual" and self.manual_bundle is not None:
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
            "match_trk_capture_spin": "Calibration frame in trk",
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

    def canvas_view_values_for_mpv(self) -> tuple[float, float, float]:
        if self.canvas.mpv_source_size:
            # The retained source texture is unscaled. The shared draw rect
            # applies pan and zoom exactly once to the picture and overlays.
            return 0., 0., 0.
        zoom_value = max(-4.0, min(4.0, math.log(max(0.05, float(self.canvas.zoom)), 2.0)))
        self.canvas._update_rects()
        draw_w = max(1.0, float(self.canvas._draw_rect.width() or self.canvas.width() or 1))
        draw_h = max(1.0, float(self.canvas._draw_rect.height() or self.canvas.height() or 1))
        pan_x = float(self.canvas.pan.x()) / draw_w
        pan_y = float(self.canvas.pan.y()) / draw_h
        pan_x = max(-3.0, min(3.0, pan_x))
        pan_y = max(-3.0, min(3.0, pan_y))
        return zoom_value, pan_x, pan_y

    def sync_player_view_to_canvas(self) -> None:
        if not self.mpv_gl_playback_enabled() or not self.mpv_available:
            return
        zoom_value, pan_x, pan_y = self.canvas_view_values_for_mpv()
        if self.mpv_gl_playback_enabled() and self.mpv_gl_renderer is not None:
            try:
                self.mpv_gl_renderer.set_double_property("video-zoom", zoom_value)
                self.mpv_gl_renderer.set_double_property("video-pan-x", pan_x)
                self.mpv_gl_renderer.set_double_property("video-pan-y", pan_y)
                # Apply all mpv view properties before requesting a single
                # shared video/overlay paint. Rendering a staging FBO before
                # these properties arrived made the overlay visibly lead pan.
                if not self.reverse_playback_active():self.canvas.request_mpv_direct_render_once()
            except Exception as exc:
                self.statusBar().showMessage(tr('mpv_gl view sync failed: {v0}', v0=(exc)))
            return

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
        group = QGroupBox(tr(""))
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
        table.cellDoubleClicked.connect(lambda row, col, source=table: self.edit_ids_table_label(row, col, source))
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
        if self.finalize_continuous_change() is False:
            return False
        self.id_pick_mode = False
        self.id_pick_first = None
        self.end_canvas_pick()
        self.clear_marker_draft()
        self.setting_camera_motion_anchor = False
        self.clear_camera_anchor_selection(refresh=False)
        self.picking_avoid_color = False
        self.canvas.allow_outside_click = False
        if hasattr(self, "camera_motion_set_anchor_btn"):
            self.camera_motion_set_anchor_btn.blockSignals(True)
            self.camera_motion_set_anchor_btn.setChecked(False)
            self.camera_motion_set_anchor_btn.blockSignals(False)
        for widget in [self.change_xy_check, self.change_wh_check, self.change_xywh_check, self.change_draw_check]:
            widget.blockSignals(True)
            widget.setChecked(False)
            widget.blockSignals(False)
        if hasattr(self, "apply_change_btn"):
            self.apply_change_btn.blockSignals(True)
            self.apply_change_btn.setChecked(False)
            self.apply_change_btn.setText(tr("Change"))
            self.apply_change_btn.blockSignals(False)
        if hasattr(self, "choose_range_btn"):
            self.choose_range_btn.blockSignals(True)
            self.choose_range_btn.setChecked(False)
            self.choose_range_btn.blockSignals(False)
        self.clear_pending_draw()
        self.sync_box_edit_modes()
        self.statusBar().showMessage(tr("Operation canceled."))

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
            self.statusBar().showMessage(tr("Range selection canceled."))
            return
        if self.edit_tabs.currentWidget() is not None and self.edit_tabs.tabText(self.edit_tabs.currentIndex()) == tr("Box"):
            if hasattr(self, "apply_change_btn") and self.apply_change_btn.isChecked():
                self.submit_change_edit("enter")

    def handle_canvas_confirm_requested(self) -> None:
        """Handle canvas right-click without conflating it with Enter."""
        if self.change_continuous_check.isChecked() and self.apply_change_btn.isChecked():
            self.submit_change_edit("right")
            return
        on_camera_panel = self.camera_page_active()
        keyframes = sorted(int(frame) for frame in self.camera_motion_keyframes)
        if on_camera_panel and int(self.current_frame) in keyframes:
            if len(keyframes) > 1:
                current_pos = keyframes.index(int(self.current_frame))
                next_frame = keyframes[(current_pos + 1) % len(keyframes)]
                self.sync_video_to_frame(int(next_frame), update_panels=True)
            else:
                self.statusBar().showMessage(tr("No other camera keyframe is available."))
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
        if not text_editor(QApplication.focusWidget()) and self.playback_shortcut(event):
            return
        key = event.key()
        mods = event.modifiers()
        if self.scale_edit_active and self.scale_calibration_page_visible():
            if key == Qt.Key.Key_Escape:
                if self.scale_draw_btn.isChecked():
                    self.scale_draw_btn.setChecked(False)
                elif self.scale_angle_editor is not None:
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
            if key == Qt.Key.Key_Delete:
                if text_editor(QApplication.focusWidget()):
                    super().keyPressEvent(event)
                else:
                    self.scale_delete_selection()
                    event.accept()
                return
        if key == Qt.Key.Key_Escape and (self.cancel_manual_tasks() or self.cancel_ids_selection()):
            return
        lab = getattr(getattr(self, 'inference_ui', None), 'lab', None)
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
        if key in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and self.scale_angle_editor is not None:
            self.commit_scale_angle_editor()
            return
        if key in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and self.scale_segment_editor is not None:
            self.commit_scale_segment_editor()
            return
        if (key in {Qt.Key.Key_Return, Qt.Key.Key_Enter} and self.scale_edit_active
                and self.scale_calibration_page_visible() and not text_editor(QApplication.focusWidget())):
            if self.apply_point_scale_btn.isEnabled():
                self.apply_scale_edit()
            event.accept()
            return
        if (self.scale_edit_active and self.scale_calibration_page_visible() and self.scale_selected_point is not None
                and key in {Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down}
                and not (mods & Qt.KeyboardModifier.ControlModifier)):
            dx = -1 if key == Qt.Key.Key_Left else (1 if key == Qt.Key.Key_Right else 0)
            dy = -1 if key == Qt.Key.Key_Up else (1 if key == Qt.Key.Key_Down else 0)
            if self.nudge_selected_scale_point(dx, dy):
                return
        if (self.selected_camera_anchor_index is not None and self.camera_page_active()
                and key in {Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down}
                and not (mods & Qt.KeyboardModifier.ControlModifier)):
            frame = int(self.current_frame)
            points = (self.camera_point_slots(self.camera_motion_keyframes[frame]) if frame in self.camera_motion_keyframes
                      else self.interpolated_camera_anchor_slots(frame))
            idx = int(self.selected_camera_anchor_index)
            if not points or idx >= len(points) or points[idx] is None:
                self.statusBar().showMessage(tr("Set this camera anchor with a canvas click before moving it."))
                return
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
            self.info_events_table.clearSelection()
            self.marker_table.clearSelection()
            if self.cancel_pending_modes() is not False:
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
        if key in (Qt.Key.Key_M,Qt.Key.Key_N) and self.active_track_id is not None and self.command_mode_tabs.currentWidget() is self.edit_tab_widget:
            if not mods and not event.isAutoRepeat():
                tid = int(self.active_track_id)
                sources = self.parse_id_text(self.merge_source_edit.text())
                rows = self.session.frame_rows(self.current_frame)
                present = not rows.empty and pd.to_numeric(rows['track_id'],errors='coerce').eq(tid).any()
                if key == Qt.Key.Key_N and tid in sources and tid in self.selected_track_ids and present:
                    sources.remove(tid)
                    self.merge_source_edit.setText(', '.join(display_track_id(value) for value in sorted(sources)))
                    self.update_slider_marks()
                elif key == Qt.Key.Key_M:
                    self.fill_id_pair_pick(tid, int(self.current_frame))
            return
        super().keyPressEvent(event)
