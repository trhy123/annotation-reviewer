from __future__ import annotations
from app.i18n import tr
from workers.annotation_edit import EditCancelled
from ui.help_text import help_message, set_help, WINDOW_HELP
from PySide6.QtCore import QPoint, QEventLoop, QEvent, QItemSelectionModel, QSignalBlocker
from PySide6.QtCore import QTimer
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtGui import QDoubleValidator
from PySide6.QtWidgets import QAbstractItemView
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QButtonGroup
from ui.widgets import QCheckBox
from ui.widgets import QDialog
from ui.widgets import QDialogButtonBox
from PySide6.QtWidgets import QFrame
from PySide6.QtWidgets import QGridLayout
from PySide6.QtWidgets import QHBoxLayout
from PySide6.QtWidgets import QHeaderView
from ui.widgets import QLabel
from PySide6.QtWidgets import QMessageBox
from ui.widgets import QPushButton
from PySide6.QtWidgets import QSizePolicy
from ui.widgets import QTableWidget
from ui.widgets import QTextEdit
from PySide6.QtWidgets import QVBoxLayout
from PySide6.QtWidgets import QWidget
from matching.manual_track_matching import manual_points_by_frame
from core.reviewer_core import EditCommand
from core.reviewer_core import bool_keep_mask
from core.reviewer_core import contiguous_ranges
from core.reviewer_core import display_track_id
from core.reviewer_core import normalize_frame_ranges
from core.reviewer_core import ranges_to_text
from core.reviewer_core import parse_frame_ranges, actual_frame_ranges
from core.reviewer_core import safe_float
from core.reviewer_core import safe_int
from typing import Any
from typing import Iterable
from media.video_timeline import capture_picture_refs
from media.video_timeline import get_video_timeline
import copy
import math
from bisect import bisect_left, bisect_right
import numpy as np
import pandas as pd
from ui.type_settings import show_event_types
from media.mpv import PlaybackState
from ui.widgets import ContentSizedTabs, CyclicTriStateCheckBox, QComboBox, QLineEdit


class EventTable(QTableWidget):
    """Events are columns; plain clicks toggle, wheel motion pans horizontally."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self._shared_column_width = 90
        self.horizontalHeader().setDefaultSectionSize(self._shared_column_width)
        self.horizontalHeader().sectionResized.connect(self.sync_column_widths)
        bar=self.horizontalScrollBar()
        bar.setStyleSheet(
            "QScrollBar:horizontal { height: 14px; background: palette(base); }"
            "QScrollBar::handle:horizontal { background: palette(mid); min-width: 24px; border-radius: 3px; margin: 2px 0; }"
            "QScrollBar::handle:horizontal:hover { background: palette(highlight); }"
            "QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0; }"
            "QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal { background: transparent; }")

    def sync_column_widths(self, _column, _old, width):
        header = self.horizontalHeader()
        self._shared_column_width = width
        with QSignalBlocker(header):
            header.setDefaultSectionSize(width)
            for column in range(self.columnCount()):
                header.resizeSection(column, width)

    def selectionCommand(self, index, event=None):
        if (index.isValid() and event is not None and event.type()==QEvent.Type.MouseButtonPress
                and event.button()==Qt.MouseButton.LeftButton
                and event.modifiers()==Qt.KeyboardModifier.NoModifier):
            selected=self.selectionModel().isColumnSelected(index.column(),self.rootIndex())
            action=QItemSelectionModel.SelectionFlag.Deselect if selected else QItemSelectionModel.SelectionFlag.ClearAndSelect
            return action | QItemSelectionModel.SelectionFlag.Columns
        return super().selectionCommand(index,event)

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape:
            self.clearSelection()
            event.accept()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event):
        bar=self.horizontalScrollBar()
        pixels=event.pixelDelta()
        angle=event.angleDelta()
        delta=(pixels.x() or pixels.y()) if not pixels.isNull() else (angle.x() or angle.y())/120*bar.singleStep()*3
        bar.setValue(bar.value()-round(delta))
        event.accept()


class OperationsEditMixin:
    def _build_edit_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(4, 1, 2, 0)
        layout.setSpacing(3)

        shared = QWidget()
        shared_layout = QVBoxLayout(shared)
        shared_layout.setContentsMargins(0, 0, 0, 0)
        shared_layout.setSpacing(2)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(4)
        grid.setVerticalSpacing(2)
        grid.setColumnStretch(1, 1)
        self.id_edit = QLineEdit()
        self.id_edit.setMinimumWidth(80)
        self.id_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.id_edit.returnPressed.connect(self.jump_select_id)
        self.id_edit.textEdited.connect(self.id_text_edited)
        self.id_edit.editingFinished.connect(self.normalize_id_edit_text)
        self.id_jump_btn = QPushButton(tr("S"))
        self.id_jump_btn.clicked.connect(self.jump_select_id)
        self.clear_id_btn = QPushButton(tr("C"))
        set_help(self.clear_id_btn, help_message('operations.edit.clear_id_btn'))
        self.clear_id_btn.clicked.connect(self.clear_selection)
        set_help(self.id_jump_btn, help_message('operations.edit.id_jump_btn'))
        self.all_ids_check = QCheckBox(tr("All IDs"))
        self.all_ids_check.stateChanged.connect(self.all_ids_changed)
        self.range_edit = QLineEdit()
        self.range_edit.setMinimumWidth(80)
        self.range_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.range_edit.textEdited.connect(self.range_text_edited)
        self.all_frames_check = QCheckBox(tr("All frames"))
        self.all_frames_check.stateChanged.connect(self.all_frames_changed)
        grid.addWidget(QLabel(tr("ID:")), 0, 0)
        grid.addWidget(self.id_edit, 0, 1, 1, 2)
        grid.addWidget(self.all_ids_check, 0, 3)
        self.range_current_btn = QPushButton(tr("Range:"))
        self.range_current_btn.setFlat(True)
        self.range_current_btn.setStyleSheet('QPushButton { padding: 0; border: none; background: transparent; text-align: left; }')
        self.range_current_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        set_help(self.range_current_btn, tr('Reset Range to the current frame.'))
        self.range_current_btn.clicked.connect(self.reset_range_to_current)
        grid.addWidget(self.range_current_btn, 1, 0)
        grid.addWidget(self.range_edit, 1, 1, 1, 2)
        grid.addWidget(self.all_frames_check, 1, 3)

        self.up_btn = QPushButton(tr("↑"))
        self.left_btn = QPushButton(tr("←"))
        self.right_btn = QPushButton(tr("→"))
        self.down_btn = QPushButton(tr("↓"))
        quick_button_size = (26, 24)
        for btn in [self.clear_id_btn, self.up_btn, self.left_btn, self.id_jump_btn, self.right_btn, self.down_btn]:
            btn.setFixedSize(*quick_button_size)
        self.up_btn.clicked.connect(lambda: self.move_selection("up"))
        self.left_btn.clicked.connect(lambda: self.move_selection("left"))
        self.right_btn.clicked.connect(lambda: self.move_selection("right"))
        self.down_btn.clicked.connect(lambda: self.move_selection("down"))
        grid.addWidget(self.clear_id_btn, 0, 4)
        grid.addWidget(self.up_btn, 0, 5)
        self.edit_delete_btn = QPushButton(tr("D"))
        self.edit_delete_btn.setFixedSize(*quick_button_size)
        self.edit_delete_btn.clicked.connect(self.command_delete)
        set_help(self.edit_delete_btn, help_message('operations.edit.quick_delete'))
        grid.addWidget(self.edit_delete_btn, 0, 6)
        grid.addWidget(self.left_btn, 1, 4)
        grid.addWidget(self.id_jump_btn, 1, 5)
        grid.addWidget(self.right_btn, 1, 6)
        grid.addWidget(self.down_btn, 2, 5)
        self.operation_stash_btn = QPushButton(tr('R'))
        self.operation_stash_btn.setFixedSize(*quick_button_size)
        self.operation_stash_btn.clicked.connect(self.open_operation_stash)
        set_help(self.operation_stash_btn,help_message('stash.open'))
        grid.addWidget(self.operation_stash_btn,2,6)

        xywh_widget = QWidget()
        xywh_row = QHBoxLayout(xywh_widget)
        xywh_row.setContentsMargins(0, 0, 0, 0)
        xywh_row.setSpacing(4)
        self.x_edit = QLineEdit()
        self.y_edit = QLineEdit()
        self.w_edit = QLineEdit()
        self.h_edit = QLineEdit()
        for widget in [self.x_edit, self.y_edit, self.w_edit, self.h_edit]:
            widget.setFixedWidth(40)
            widget.textEdited.connect(self.update_change_preview)
            widget.returnPressed.connect(
                lambda: self.submit_change_edit("enter")
            )
        for label, widget in [("x", self.x_edit), ("  y", self.y_edit), ("  w", self.w_edit), ("  h", self.h_edit)]:
            xywh_row.addWidget(QLabel(tr(label)))
            xywh_row.addWidget(widget)
        self.clear_xywh_btn = QPushButton(tr("Clear"))
        self.clear_xywh_btn.clicked.connect(self.clear_box_value_fields)
        self.clear_xywh_btn.setFixedWidth(50)
        xywh_row.addWidget(self.clear_xywh_btn)
        xywh_row.addStretch(1)
        grid.addWidget(xywh_widget, 2, 0, 1, 3)
        self.edit_link_selection_check = QCheckBox(tr("Link selection"))
        self.edit_link_selection_check.setChecked(True)
        self.edit_link_selection_check.toggled.connect(
            self.match_link_selection_changed
        )
        grid.addWidget(self.edit_link_selection_check, 2, 3, 1, 2)
        shared_layout.addLayout(grid)

        layout.addWidget(shared)
        layout.addSpacing(12)
        self.edit_tabs = ContentSizedTabs()
        self.edit_tabs.setMaximumHeight(160)
        self.edit_tabs.currentChanged.connect(self.edit_page_changed)
        layout.addWidget(self.edit_tabs)

        box_group = QWidget()
        bg = QGridLayout(box_group)
        bg.setContentsMargins(4, 3, 4, 3)
        bg.setHorizontalSpacing(5)
        bg.setVerticalSpacing(3)
        self.change_xy_check = QCheckBox(tr("X/Y"))
        self.change_wh_check = QCheckBox(tr("W/H"))
        self.change_xywh_check = QCheckBox(tr("X/Y/W/H"))
        self.change_draw_check = QCheckBox(tr("Draw"))
        for widget in [self.change_xy_check, self.change_wh_check, self.change_xywh_check, self.change_draw_check]:
            widget.hide()
        self.change_mode_combo = QComboBox()
        self.change_mode_combo.addItem("X/Y/W/H", "xywh")
        self.change_mode_combo.addItem("Draw", "draw_change")
        self.change_mode_combo.addItem("X/Y", "xy")
        self.change_mode_combo.addItem("W/H", "wh")
        self.change_mode_combo.currentIndexChanged.connect(self.change_mode_combo_changed)
        self.apply_change_btn = QPushButton(tr("Change"))
        self.apply_change_btn.setCheckable(True)
        for name, widget in [("xy", self.change_xy_check), ("wh", self.change_wh_check), ("xywh", self.change_xywh_check), ("draw_change", self.change_draw_check)]:
            widget.stateChanged.connect(lambda _state, mode=name: self.change_mode_changed(mode))
        self.apply_change_btn.clicked.connect(self.toggle_change_edit_mode)
        self.change_continuous_check = QCheckBox(tr("Continuous"))
        self.change_continuous_check.setChecked(False)
        self.change_continuous_check.toggled.connect(self.change_continuous_toggled)
        self.change_next_frame_check = QCheckBox(tr("Auto next"))
        self.change_next_frame_check.setChecked(False)
        self.change_next_frame_check.setEnabled(False)
        self.change_confirm_check = CyclicTriStateCheckBox(tr("Confirm"))
        self.change_confirm_check.setCheckState(Qt.CheckState.PartiallyChecked)
        set_help(self.change_confirm_check, help_message('operations.edit.change_confirm_check'))
        self.add_draw_check = QCheckBox(tr("Draw"))
        self.add_draw_check.hide()
        self.add_apply_btn = QPushButton(tr("Apply"))
        self.add_apply_btn.setEnabled(False)
        self.add_apply_btn.hide()
        self.add_draw_check.stateChanged.connect(self.add_draw_mode_changed)
        self.add_apply_btn.clicked.connect(self.command_add)
        self.add_class_combo = QComboBox()
        self.add_class_combo.setProperty('translateChoices',False)
        self.add_class_combo.setEditable(True)
        self.add_class_combo.lineEdit().setReadOnly(True)
        self.add_class_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.add_class_combo.addItems(self.class_names)
        from ui.class_catalog import set_class_choice_tips
        set_class_choice_tips(self,self.add_class_combo)
        set_help(self.add_class_combo, help_message('operations.edit.add_class_combo'))
        self.class_combo = self.add_class_combo
        self.delete_btn = QPushButton(tr("Delete"))
        self.class_btn = QPushButton(tr("Change"))
        self.delete_btn.clicked.connect(self.command_delete)
        self.class_btn.clicked.connect(self.command_class)
        self.choose_range_btn = QPushButton(tr("Select"))
        self.choose_range_btn.setCheckable(True)
        set_help(self.choose_range_btn, help_message('operations.edit.choose_range_btn'))
        self.choose_range_btn.clicked.connect(self.start_box_range_select)
        self.choose_range_mode_combo = QComboBox()
        self.choose_range_mode_combo.addItem("Center", "center")
        self.choose_range_mode_combo.addItem("Contained", "contained")
        self.choose_range_mode_combo.addItem("Intersects", "intersects")
        self.choose_range_add_check = QCheckBox(tr("Accumulate"))
        self.choose_range_over_time_check = QCheckBox(tr("Over time"))
        bg.addWidget(QLabel(tr("Choose range:")), 0, 0)
        bg.addWidget(self.choose_range_mode_combo, 0, 1)
        bg.addWidget(self.choose_range_btn, 0, 2)
        bg.addWidget(self.choose_range_add_check, 0, 3)
        bg.addWidget(self.choose_range_over_time_check, 0, 4)
        bg.addWidget(QLabel(tr("Change position:")), 1, 0)
        bg.addWidget(self.change_mode_combo, 1, 1)
        bg.addWidget(self.apply_change_btn, 1, 2)
        bg.addWidget(self.change_continuous_check, 1, 3)
        bg.addWidget(self.change_next_frame_check, 1, 4)
        self.clear_class_btn = QPushButton(tr("Change class:"))
        self.clear_class_btn.setFlat(True)
        self.clear_class_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clear_class_btn.setStyleSheet('QPushButton { padding: 0; border: none; background: transparent; text-align: left; }')
        self.clear_class_btn.clicked.connect(lambda: self.class_combo.setCurrentIndex(-1))
        bg.addWidget(self.clear_class_btn, 2, 0)
        bg.addWidget(self.class_combo, 2, 1)
        bg.addWidget(self.class_btn, 2, 2)
        bg.addWidget(self.change_confirm_check, 2, 3)
        bg.addWidget(self.delete_btn, 2, 4)
        set_help(self.apply_change_btn, help_message('operations.edit.apply_change_btn'))
        set_help(self.add_apply_btn, help_message('operations.edit.add_apply_btn'))
        self.edit_tabs.addTab(box_group, tr("Box"))

        merge_split = QWidget()
        ms = QGridLayout(merge_split)
        ms.setContentsMargins(4, 3, 4, 3)
        ms.setHorizontalSpacing(5)
        ms.setVerticalSpacing(3)
        self.id_interpolate_between_check = QCheckBox(tr("Interpolate between"))
        self.id_interpolate_between_check.setChecked(True)
        self.id_source_clear_btn = QPushButton(tr("Clear"))
        self.id_source_clear_btn.clicked.connect(self.clear_merge_source_field)
        self.id_pair_select_btn = QPushButton(tr("Select"))
        self.id_pair_select_btn.clicked.connect(self.start_id_pair_select)
        self.id_pair_clear_btn = QPushButton(tr("Clear all"))
        self.id_pair_clear_btn.clicked.connect(self.clear_id_pair_fields)
        self.merge_target_edit = QLineEdit()
        self.merge_source_edit = QLineEdit()
        self.merge_target_edit.textEdited.connect(lambda _text: self.update_slider_marks())
        self.merge_source_edit.textEdited.connect(lambda _text: self.update_slider_marks())
        self.merge_target_color_bar = QFrame()
        self.merge_target_color_bar.setFixedHeight(3)
        self.merge_target_color_bar.setStyleSheet("background: rgb(40, 120, 255);")
        self.merge_source_color_bar = QFrame()
        self.merge_source_color_bar.setFixedHeight(3)
        self.merge_source_color_bar.setStyleSheet("background: rgb(40, 190, 80);")
        self.merge_btn = QPushButton(tr("Merge"))
        self.merge_btn.clicked.connect(self.command_merge)
        self.split_new_id_edit = QLineEdit()
        self.split_btn = QPushButton(tr("Split"))
        set_help(self.split_btn, help_message('operations.edit.split_btn'))
        self.split_btn.clicked.connect(self.command_split)
        self.change_id_btn = QPushButton(tr("Change"))
        self.change_id_btn.clicked.connect(self.command_change_id)
        self.find_duplicate_id_btn = QPushButton(tr("Find"))
        self.find_duplicate_id_btn.clicked.connect(self.show_duplicate_ids)
        set_help(self.find_duplicate_id_btn, help_message('operations.edit.find_duplicate_id_btn'))
        self.id_tab_widget = merge_split
        def label_button(text, callback):
            button = QPushButton(tr(text))
            button.setFlat(True)
            button.setFocusPolicy(Qt.NoFocus)
            button.setStyleSheet('QPushButton { padding: 0; border: none; background: transparent; text-align: left; }')
            button.clicked.connect(callback)
            return button
        self.merge_label_btn = label_button('Merge ID:', self.swap_merge_fields)
        set_help(self.merge_label_btn, help_message('operations.merge.swap_fields'))
        self.merge_target_label_btn = label_button('Target:', lambda: self.select_merge_field(self.merge_target_edit))
        ms.addWidget(self.merge_label_btn, 0, 0)
        ms.addWidget(self.merge_target_label_btn, 0, 1, alignment=Qt.AlignCenter)
        ms.addWidget(self.merge_target_edit, 0, 2)
        self.merge_source_label_btn = label_button('Source:', lambda: self.select_merge_field(self.merge_source_edit))
        ms.addWidget(self.merge_source_label_btn, 0, 3, alignment=Qt.AlignCenter)
        ms.addWidget(self.merge_source_edit, 0, 4)
        ms.addWidget(self.merge_btn, 0, 5)
        ms.addWidget(self.merge_target_color_bar, 1, 1, 1, 2)
        ms.addWidget(self.merge_source_color_bar, 1, 3, 1, 2)
        self.merge_auto_btn = QPushButton(tr('Find'))
        self.merge_auto_btn.setFixedWidth(self.merge_auto_btn.fontMetrics().horizontalAdvance('Find')+18)
        self.merge_auto_btn.clicked.connect(lambda:self.identity_review.show_merge())
        ms.addWidget(self.merge_auto_btn, 2, 0, alignment=Qt.AlignRight)
        ms.addWidget(self.id_interpolate_between_check, 2, 1, 1, 2)
        ms.addWidget(self.id_pair_select_btn, 2, 3)
        ms.addWidget(self.id_source_clear_btn, 2, 4)
        ms.addWidget(self.id_pair_clear_btn, 2, 5)
        self.clear_change_id_btn = label_button('Change ID:', self.split_new_id_edit.clear)
        ms.addWidget(self.clear_change_id_btn, 3, 0)
        ms.addWidget(self.split_new_id_edit, 3, 1)
        ms.addWidget(self.change_id_btn, 3, 2, 1, 1)
        ms.addWidget(self.split_btn, 3, 3, 1, 1)
        ms.addWidget(QLabel(tr("Duplicate ID:")), 3, 4, alignment=Qt.AlignRight)
        ms.addWidget(self.find_duplicate_id_btn, 3, 5)
        self.edit_tabs.addTab(merge_split, tr("ID"))

        interp = QWidget()
        il = QGridLayout(interp)
        il.setContentsMargins(4, 3, 4, 3)
        il.setHorizontalSpacing(5)
        il.setVerticalSpacing(3)
        self.anchor_field_edits: dict[str, dict[str, QLineEdit]] = {}
        for which in ("a", "b"):
            fields: dict[str, QLineEdit] = {}
            for key, width in (("frame", 40), ("id", 40), ("x", 40), ("y", 40), ("w", 20), ("h", 20)):
                edit = QLineEdit()
                edit.setMinimumWidth(width)
                fields[key] = edit
            self.anchor_field_edits[which] = fields
            fields["frame"].textChanged.connect(lambda _text: self.update_slider_marks())
        self.use_a_btn = QPushButton(tr("Selected as A"))
        self.use_b_btn = QPushButton(tr("Selected as B"))
        self.clear_interpolate_btn = QPushButton(tr('C'))
        self.clear_interpolate_btn.setFixedSize(24,24)
        self.clear_interpolate_btn.clicked.connect(self.clear_interpolation_fields)
        set_help(self.clear_interpolate_btn,help_message('operations.interpolate.clear'))
        self.interpolate_btn = QPushButton(tr("Interpolate interval"))
        self.interpolate_delete_btn = QPushButton(tr("Delete"))
        self.interpolate_delete_btn.clicked.connect(self.command_delete_interpolation_interval)
        set_help(self.interpolate_delete_btn, help_message('operations.interpolate.delete_interval'))
        self.use_a_btn.clicked.connect(lambda: self.set_anchor("a"))
        self.use_b_btn.clicked.connect(lambda: self.set_anchor("b"))
        self.interpolate_btn.clicked.connect(self.command_interpolate)
        self.anchor_jump_buttons = {}
        for row, which in enumerate(("a", "b")):
            button = QPushButton(tr('{v0}:', v0=(which.upper())))
            button.clicked.connect(lambda _checked=False,which=which:self.navigate_edit_endpoint('interpolate',which))
            set_help(button,help_message('operations.interpolate.goto'))
            self.anchor_jump_buttons[which] = button
            il.addWidget(button, row, 0, alignment=Qt.AlignCenter)
            column = 1
            for key in ("frame", "id", "x", "y", "w", "h"):
                il.addWidget(QLabel(tr('{v0}:', v0=(key))), row, column, alignment=Qt.AlignRight)
                il.addWidget(self.anchor_field_edits[which][key], row, column + 1)
                column += 2
        il.addWidget(self.clear_interpolate_btn, 2, 0, 1, 1)
        il.addWidget(self.use_a_btn, 2, 1, 1, 3)
        il.addWidget(self.use_b_btn, 2, 4, 1, 3)
        il.addWidget(self.interpolate_btn, 2, 7, 1, 4)
        il.addWidget(self.interpolate_delete_btn, 2, 11, 1, 2)
        self.interpolate_tab_widget = interp
        self.edit_tabs.addTab(interp, tr("Interpolate"))

        swap = QWidget()
        sl = QGridLayout(swap)
        sl.setContentsMargins(4, 3, 4, 3)
        sl.setHorizontalSpacing(5)
        sl.setVerticalSpacing(3)
        from ui.identity_review import build_swap_panel
        build_swap_panel(self, sl)
        self.swap_tab_widget = swap
        self.edit_tabs.addTab(swap, tr("Swap"))
        self.trajectory_panel = self._build_trajectory_panel()
        self.edit_tabs.addTab(self.trajectory_panel, tr("Trajectory"))
        self.edit_tabs.optional_page = self.trajectory_panel

        # Dedicated Scale page.  It is placed immediately to the left of
        # Points so calibration controls no longer compete with point-review
        # controls for horizontal space.
        scale_page = QWidget()
        scl = QGridLayout(scale_page)
        scl.setContentsMargins(4, 3, 4, 3)
        scl.setHorizontalSpacing(5)
        scl.setVerticalSpacing(3)
        self.point_scale_edit = QLineEdit()
        self.point_scale_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.point_scale_edit.setValidator(QDoubleValidator(0.001, 1000000000.0, 12, self.point_scale_edit))
        self.point_scale_edit.setReadOnly(True)
        self.point_scale_edit.textEdited.connect(self.scale_text_edited)
        self.add_scale_bar_btn = QPushButton(tr("Add bar"))
        self.add_scale_bar_btn.setEnabled(False)
        self.add_scale_bar_btn.clicked.connect(self.add_scale_bar)
        self.pin_scale_bar_btn = QPushButton(tr("Pin bar"))
        self.pin_scale_bar_btn.setEnabled(False)
        self.pin_scale_bar_btn.clicked.connect(self.pin_scale_bar)
        self.apply_point_scale_btn = QPushButton(tr("Changes"))
        self.apply_point_scale_btn.setCheckable(True)
        self.apply_point_scale_btn.clicked.connect(self.apply_point_scale)
        self.scale_condition_label = QLabel(tr("Condition: —"))
        self.scale_condition_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.scale_metric_status_label = QLabel(tr("Scale metric: —"))
        self.scale_metric_status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.scale_need_label = QLabel(tr("Inputs: 0 lines · 0 lengths · 0 angles | Need: add an absolute length"))
        self.scale_need_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        scl.addWidget(QLabel(tr("Scale (px/cm):")), 0, 0, alignment=Qt.AlignRight)
        scl.addWidget(self.point_scale_edit, 0, 1)
        scl.addWidget(self.add_scale_bar_btn, 0, 2)
        scl.addWidget(self.pin_scale_bar_btn, 0, 3)
        scl.addWidget(self.apply_point_scale_btn, 0, 4)
        scl.addWidget(self.scale_condition_label, 0, 5)
        scl.addWidget(self.scale_metric_status_label, 1, 0, 1, 6)
        scl.addWidget(self.scale_need_label, 2, 0, 1, 6)
        scl.setColumnStretch(5, 1)
        self.scale_tab_widget = scale_page
        self.edit_tabs.addTab(scale_page, tr("Scale"))

        points = QWidget()
        pl = QGridLayout(points)
        pl.setContentsMargins(4, 3, 4, 3)
        pl.setHorizontalSpacing(5)
        pl.setVerticalSpacing(3)
        self.goto_point_check = QCheckBox(tr("goto point"))
        self.set_point_check = QCheckBox(tr("set point"))
        self.point_mode_group = QButtonGroup(self)
        self.point_mode_group.setExclusive(True)
        self.point_mode_group.addButton(self.goto_point_check)
        self.point_mode_group.addButton(self.set_point_check)
        self.goto_point_check.setChecked(True)
        self.goto_point_check.toggled.connect(lambda _checked: self.update_point_buttons())
        self.set_point_check.toggled.connect(lambda _checked: self.update_point_buttons())
        self.sync_points_to_boutlist_btn = QPushButton(tr("Sync to Boutlist"))
        self.sync_points_from_boutlist_btn = QPushButton(tr("Sync from Boutlist"))
        self.sync_points_from_boutlist_btn.clicked.connect(self.sync_points_from_boutlist)
        self.sync_points_to_boutlist_btn.clicked.connect(self.sync_points_to_boutlist)
        self.set_start_btn = QPushButton(tr("Start【"))
        self.set_end_btn = QPushButton(tr("End 】"))
        self.capture_btn = QPushButton(tr("Capture ↑"))
        self.hive_btn = QPushButton(tr("Hive▲"))
        self.hive_btn.setCheckable(True)
        self.captor_point_btn = QPushButton(tr("Captor"))
        self.victim_point_btn = QPushButton(tr("Victim"))
        self.captor_point_btn.setCheckable(True)
        self.victim_point_btn.setCheckable(True)
        self.set_start_btn.clicked.connect(lambda: self.handle_named_point("start"))
        self.set_end_btn.clicked.connect(lambda: self.handle_named_point("end"))
        self.capture_btn.clicked.connect(lambda: self.handle_named_point("capture"))
        self.hive_btn.clicked.connect(self.handle_hive_button)
        self.captor_point_btn.clicked.connect(
            lambda: self.handle_identity_point("captor_id_at_capture")
        )
        self.victim_point_btn.clicked.connect(
            lambda: self.handle_identity_point("victim_id_at_capture")
        )
        self.point_value_labels = {}

        def point_field(name, text, row, column):
            button = getattr(self, name)
            label = QLabel(tr(text))
            label.setBuddy(button)
            set_help(label, WINDOW_HELP[name])
            button.setProperty('valueTooltip', True)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setMinimumWidth(0)
            set_help(button, WINDOW_HELP[name])
            pl.addWidget(label, row, column)
            pl.addWidget(button, row, column + 1)
            self.point_value_labels[name] = label

        pl.addWidget(self.goto_point_check, 0, 0, 1, 2, alignment=Qt.AlignRight)
        pl.addWidget(self.set_point_check, 0, 2, 1, 2, alignment=Qt.AlignRight)
        pl.addWidget(self.sync_points_to_boutlist_btn, 0, 4, 1, 2)
        pl.addWidget(self.sync_points_from_boutlist_btn, 0, 6, 1, 2)
        point_field('set_start_btn', 'Start【:', 1, 0)
        point_field('set_end_btn', 'End 】:', 1, 2)
        point_field('capture_btn', 'Capture ↑:', 1, 4)
        point_field('hive_btn', 'Hive▲:', 1, 6)
        point_field('captor_point_btn', 'Captor:', 0, 8)
        point_field('victim_point_btn', 'Victim:', 1, 8)
        self.compact_save_check = CyclicTriStateCheckBox(tr('Compact save'))
        self.compact_save_check.setCheckState(Qt.CheckState.Unchecked)
        set_help(self.compact_save_check, tr('Unchecked keeps Undo/Redo for a complete SQLite result. Partly checked keeps the edit log and audit. Checked saves only required data. CSV is always compact.'))
        self.save_target_only_check = QCheckBox(tr('Target only'))
        self.save_target_only_check.setChecked(bool(self.save_target_only))
        set_help(self.save_target_only_check, help_message('operations.metadata.target_only'))
        self.save_target_only_check.toggled.connect(lambda checked: setattr(self, 'save_target_only', bool(checked)))
        pl.addWidget(self.compact_save_check, 2, 0, 1, 2)
        pl.addWidget(self.save_target_only_check, 2, 2, 1, 2)
        self.review_notes_edit = QLineEdit()
        self.review_notes_edit.setPlaceholderText(tr("Optional review notes"))
        self.review_notes_edit.editingFinished.connect(self.commit_review_notes)
        pl.addWidget(QLabel(tr("Notes:")), 2, 6, alignment=Qt.AlignRight)
        pl.addWidget(self.review_notes_edit, 2, 7, 1, 3)
        self.info_event_verify_btn = QPushButton(tr('Verify'))
        set_help(self.info_event_verify_btn, help_message('types.verify'))
        self.info_event_verify_btn.clicked.connect(lambda: self.show_review_verification_dialog())
        pl.addWidget(self.info_event_verify_btn, 2, 4, 1, 2)
        for column in (1, 3, 5, 7, 9):
            pl.setColumnStretch(column, 2 if column == 7 else 1)
        self.point_scale_edit.setMinimumWidth(95)
        self.points_tab_widget = points
        self.update_point_buttons()
        self.edit_tabs.addTab(points, tr("Points"))

        events = QWidget()
        el = QGridLayout(events)
        el.setContentsMargins(4, 3, 4, 3)
        el.setHorizontalSpacing(5)
        el.setVerticalSpacing(3)
        self.info_event_type_combo = QComboBox()
        self.info_event_type_combo.setProperty('translateChoices', False)
        for definition in self.event_types:
            if definition['enabled']:
                self.info_event_type_combo.addItem(definition['name'], definition['key'])
                self.info_event_type_combo.setItemData(self.info_event_type_combo.count()-1, QColor(definition['color']), Qt.ItemDataRole.ForegroundRole)
                self.info_event_type_combo.setItemData(self.info_event_type_combo.count()-1,definition.get('tip',''),Qt.ItemDataRole.ToolTipRole)
        self.info_event_type_combo.currentIndexChanged.connect(self.info_event_type_changed)
        self.info_event_start_btn = QPushButton(tr("Start"))
        self.info_event_end_btn = QPushButton(tr("End"))
        self.info_event_start_btn.setEnabled(self.info_event_type_combo.count()>0)
        self.info_event_end_btn.setEnabled(self.info_event_type_combo.count()>0)
        self.info_event_delete_btn = QPushButton(tr("Delete"))
        self.info_event_types_btn = QPushButton(tr('Types'))
        set_help(self.info_event_types_btn, help_message('types.event_types'))
        self.info_event_types_btn.clicked.connect(lambda: show_event_types(self))
        self.info_event_start_btn.clicked.connect(lambda: self.set_selected_info_event_boundary("start"))
        self.info_event_end_btn.clicked.connect(lambda: self.set_selected_info_event_boundary("end"))
        self.info_event_delete_btn.clicked.connect(self.delete_selected_info_events)
        self.info_events_table = EventTable(2, 0)
        self.info_events_table.setVerticalHeaderLabels(["Event", "Frame"])
        self.info_events_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.info_events_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectColumns)
        self.info_events_table.setStyleSheet("QTableWidget::item:selected { background: rgb(255, 230, 0); color: black; }")
        self.info_events_table.setEditTriggers(QAbstractItemView.EditTrigger.EditKeyPressed)
        self.info_events_table.setSortingEnabled(False)
        self.info_events_table.setHorizontalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        event_header = self.info_events_table.horizontalHeader()
        event_header.setSectionsClickable(True)
        event_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        event_header.setMinimumSectionSize(36)
        event_header.setFixedHeight(19)
        event_vertical_header = self.info_events_table.verticalHeader()
        event_vertical_header.setSectionsClickable(True)
        event_vertical_header.setMinimumSectionSize(16)
        event_vertical_header.setDefaultSectionSize(18)
        self.info_events_table.setRowHeight(0, 26)
        self.info_events_table.setRowHeight(1, 26)
        self.info_events_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.info_events_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        scroll_height=self.info_events_table.horizontalScrollBar().sizeHint().height()
        self.info_events_table.setMinimumHeight(19 + (2 * 26) + scroll_height + 2*self.info_events_table.frameWidth())
        self._info_event_bold_columns: tuple[int, ...] = ()
        self._info_event_center_key: tuple[Any, ...] | None = None
        self.info_events_table.cellClicked.connect(self.info_event_cell_clicked)
        self.info_events_table.cellDoubleClicked.connect(self.info_event_cell_double_clicked)
        self.info_events_table.itemChanged.connect(self.info_event_item_changed)
        self.info_events_table.itemSelectionChanged.connect(self.info_event_selection_changed)
        event_header.sectionClicked.connect(lambda _column:self.info_events_table.clearSelection())
        event_vertical_header.sectionClicked.connect(lambda _row:self.info_events_table.clearSelection())
        el.addWidget(self.info_event_type_combo, 0, 0, 1, 2)
        el.addWidget(self.info_event_start_btn, 1, 0)
        el.addWidget(self.info_event_end_btn, 1, 1)
        el.addWidget(self.info_event_delete_btn, 2, 0)
        el.addWidget(self.info_event_types_btn, 2, 1)
        el.addWidget(self.info_events_table, 0, 2, 3, 6)
        el.setColumnStretch(2, 1)
        self.events_tab_widget = events
        self.edit_tabs.addTab(events, tr("Events"))
        self.update_info_events_table()
        QApplication.instance().focusChanged.connect(self.remember_stash_source)

        return panel

    def clear_id_pair_fields(self) -> None:
        if hasattr(self, "merge_target_edit"):
            self.merge_target_edit.clear()
        if hasattr(self, "merge_source_edit"):
            self.merge_source_edit.clear()
        self.id_pick_mode = False
        self.id_pick_first = None
        self.update_slider_marks()
        self.statusBar().showMessage(tr("Merge ID Select cleared."))

    def clear_merge_source_field(self) -> None:
        self.merge_source_edit.clear()
        self.id_pick_mode = False
        self.id_pick_first = None
        self.update_slider_marks()
        self.statusBar().showMessage(tr("Merge source ID Select cleared."))

    def select_merge_field(self, field):
        if field.text().strip():
            self.id_edit.setText(field.text())
            self.jump_select_id()

    def swap_merge_fields(self):
        target, source = self.merge_target_edit.text(), self.merge_source_edit.text()
        self.merge_target_edit.setText(source)
        self.merge_source_edit.setText(target)
        self.update_slider_marks()

    def start_id_pair_select(self) -> None:
        selected_ids = sorted(int(value) for value in self.selected_track_ids)
        if self.active_track_id is not None and int(self.active_track_id) not in selected_ids:
            selected_ids.append(int(self.active_track_id))
        if selected_ids:
            for track_id in selected_ids:
                self.fill_id_pair_pick(track_id, int(self.current_frame))
            self.id_pick_mode = False
            self.statusBar().showMessage(tr("ID Select: selected IDs appended to Target/Source."))
            return
        self.id_pick_mode = True
        self.id_pick_first = None
        self.statusBar().showMessage(tr("ID Select: click a target/source box."))

    def fill_id_pair_pick(self, track_id: int, frame_id: int) -> None:
        target_id = safe_int(self.merge_target_edit.text(), None)
        source_ids = self.parse_id_text(self.merge_source_edit.text())
        if target_id is None:
            self.merge_target_edit.setText(str(track_id))
            self.update_slider_marks()
            return
        if int(track_id) != int(target_id):
            source_ids.add(int(track_id))
            self.merge_source_edit.setText(
                ", ".join(display_track_id(value) for value in sorted(source_ids))
            )
        self.id_pick_mode = False
        self.id_pick_first = None
        self.update_slider_marks()

    def merge_endpoint_anchor(
        self,
        track_id: int,
        frame_id: int,
    ) -> dict[str, float] | None:
        rows = self.session.track_rows(int(track_id), kept_only=True)
        if rows.empty:
            return None
        frame_values = pd.to_numeric(rows.get("frame"), errors="coerce").round().astype("Int64")
        candidates = rows.loc[frame_values.eq(int(frame_id)).fillna(False)].copy()
        if candidates.empty:
            return None
        if "detected" in candidates.columns:
            candidates["_endpoint_detected"] = pd.to_numeric(candidates["detected"], errors="coerce").fillna(0)
        else:
            candidates["_endpoint_detected"] = 0
        if "confidence" in candidates.columns:
            candidates["_endpoint_confidence"] = pd.to_numeric(candidates["confidence"], errors="coerce").fillna(-1)
        else:
            candidates["_endpoint_confidence"] = -1
        candidates["_endpoint_interpolated"] = candidates.apply(
            lambda row: int(
                bool(safe_int(row.get("interpolated"), 0) or safe_int(row.get("is_interpolated"), 0))
                or "interp" in str(row.get("source", "")).strip().lower()
                or "interp" in str(row.get("state", "")).strip().lower()
            ),
            axis=1,
        )
        candidates = candidates.sort_values(
            ["_endpoint_interpolated", "_endpoint_detected", "_endpoint_confidence"],
            ascending=[True, False, False],
            kind="stable",
        )
        row = candidates.iloc[0]
        anchor = {"frame": int(frame_id)}
        for column in ["x", "y", "w", "h"]:
            value = safe_float(row.get(column), math.nan)
            if not math.isfinite(value):
                return None
            anchor[column] = float(value)
        return anchor

    def merge_interpolation_plan(
        self,
        target_id: int,
        source_ids: Iterable[int],
        ranges: list[tuple[int, int]],
        *, winners=None, source_ranges=None,
    ) -> tuple[list[dict[str, float]], list[tuple[int, int]]]:
        """Plan gaps in the resulting Target using each endpoint's original ID."""
        if not getattr(self, "id_interpolate_between_check", None) or not self.id_interpolate_between_check.isChecked():
            return [], []
        target_id = int(target_id)
        source_ids = list(
            dict.fromkeys(
                int(value)
                for value in source_ids
                if int(value) != target_id
            )
        )
        ids = [target_id, *source_ids]
        frames_by_id = {}
        for track_id in ids:
            frames = set(self.session.track_frames(track_id, kept_only=True))
            if track_id != target_id:
                scope = (source_ranges or {}).get(track_id, ranges)
                ordered = sorted(frames)
                frames = {frame for first, last in normalize_frame_ranges(scope)
                          for frame in ordered[bisect_left(ordered, first):bisect_right(ordered, last)]}
            if winners:
                frames = {frame for frame in frames if frame not in winners or winners[frame] == track_id}
            frames_by_id[track_id] = frames
        occupied_frames = sorted(set().union(*frames_by_id.values())) if frames_by_id else []
        components = contiguous_ranges(occupied_frames)
        if len(components) < 2:
            return [], []

        def endpoint_is_source(frame_id: int) -> bool:
            if winners and frame_id in winners:
                return winners[frame_id] in source_ids
            return any(
                int(frame_id) in frames_by_id.get(track_id, set())
                for track_id in source_ids
            )

        def anchor_for_frame(
            frame_id: int,
            *,
            prefer_source: bool,
        ) -> dict[str, float] | None:
            ordered_ids = (
                [*source_ids, target_id]
                if prefer_source
                else [target_id, *source_ids]
            )
            if winners and frame_id in winners:
                ordered_ids = [winners[frame_id]]
            for track_id in ordered_ids:
                if int(frame_id) not in frames_by_id.get(track_id, set()):
                    continue
                anchor = self.merge_endpoint_anchor(track_id, int(frame_id))
                if anchor is not None:
                    return anchor
            return None

        anchors: list[dict[str, float]] = []
        gap_ranges: list[tuple[int, int]] = []
        for (_left_start, left_frame), (right_frame, _right_end) in zip(
            components[:-1], components[1:]
        ):
            if int(right_frame) <= int(left_frame) + 1:
                continue
            left_is_source = endpoint_is_source(int(left_frame))
            right_is_source = endpoint_is_source(int(right_frame))
            if not left_is_source and not right_is_source:
                continue
            left_anchor = anchor_for_frame(
                int(left_frame),
                prefer_source=left_is_source,
            )
            right_anchor = anchor_for_frame(
                int(right_frame),
                prefer_source=right_is_source,
            )
            if left_anchor is None or right_anchor is None:
                continue
            anchors.extend([left_anchor, right_anchor])
            gap_ranges.append((int(left_frame) + 1, int(right_frame) - 1))
        return anchors, gap_ranges

    def command_ranges_for_track(self, track_id: int | None, *, default_all: bool = False) -> list[tuple[int, int]]:
        return self.current_ranges(default_all=default_all)

    def jump_select_id(self) -> None:
        self.release_binding_table_field_source()
        raw_text = self.id_edit.text()
        ids = self.parse_id_text(raw_text)
        ids &= self.all_track_ids()
        manual_names = self.parse_manual_id_text(raw_text)
        if not ids and not manual_names:
            self.clear_selection()
            return
        if manual_names:
            self.begin_loading("Selecting manual track...")
        try:
            self.selected_track_ids = set(int(tid) for tid in ids)
            self.selected_manual_keys = set()
            self.selected_manual_whole_track_names = set()
            if manual_names:
                rows = self.manual_track_rows()
                if not rows.empty:
                    selected = rows[rows["manual_track_name"].astype(str).isin(manual_names)]
                    self.selected_manual_keys = {self.manual_point_key(row) for _, row in selected.iterrows()}
                    self.selected_manual_whole_track_names = set(manual_names)
                    if not selected.empty:
                        first_manual = selected.sort_values(["manual_frame_aligned", "manual_track_name", "point_order"], na_position="last").iloc[0]
                        self.active_manual_track_name = str(first_manual.get("manual_track_name", ""))
                        self.active_manual_frame = safe_int(first_manual.get("manual_frame_aligned"), None)
            self.active_track_id = min(self.selected_track_ids) if self.selected_track_ids else None
            self.active_uid = None
            self.selection_indicator_prefer_manual = bool(self.selected_manual_keys and not self.selected_track_ids)
            self.hive_selected = False
            if hasattr(self, "hive_btn"):
                self.hive_btn.setChecked(False)
            self._id_input_user_owned = False
            self.set_selection_id_edit_text(force=True)
            frames = self.selected_selection_frames()
            if frames:
                if self.all_frames_check.isChecked():
                    self.set_range_to_selected_all()
                target = self.current_frame if self.current_frame in frames else (self.nearest_frame_value(frames, self.current_frame) or self.current_frame)
                self.selected_uids = self.selected_uids_for_frame(target)
                self.schedule_selection_indicator(target)
                self.sync_video_to_frame(target, update_panels=True)
                self.tabs.setCurrentWidget(self.track_table_widget)
        finally:
            if manual_names:
                self.end_loading()

    def current_ranges_quiet(self, *, default_all: bool = False) -> list[tuple[int, int]]:
        if self.all_frames_check.isChecked():
            return self.all_frame_edit_ranges()
        try:
            return self.session.make_ranges(self.range_edit.text(), current_frame=self.current_frame, default_all=default_all)
        except Exception:
            return [(self.current_frame, self.current_frame)]

    def explicit_multi_frame_ranges(self) -> list[tuple[int, int]]:
        text = self.range_edit.text().strip()
        if self.all_frames_check.isChecked() or not text:
            return []
        try:
            ranges = normalize_frame_ranges(parse_frame_ranges(text, min_frame=1, max_frame=self.session.max_frame))
        except ValueError:
            return []
        return ranges if ranges[0][0] < ranges[-1][1] else []

    def current_ranges(self, *, default_all: bool = False) -> list[tuple[int, int]]:
        if self.all_frames_check.isChecked():
            return self.all_frame_edit_ranges()
        try:
            return self.session.make_ranges(self.range_edit.text(), current_frame=self.current_frame, default_all=default_all)
        except ValueError as exc:
            QMessageBox.warning(self, tr("Invalid Range"), tr('{v0}\n\nUsing current frame only.', v0=(exc)))
            self.set_range_to_current()
            return [(self.current_frame, self.current_frame)]

    def all_frame_edit_ranges(self, track_ids: Iterable[int] | None = None) -> list[tuple[int, int]]:
        """Return the maximum useful edit span without rewriting Range text."""
        frames: set[int] = set()
        ids = set(int(value) for value in (track_ids or self.selected_or_field_ids()))
        if ids == self.selected_track_ids:
            frames.update(self._selected_auto_frame_data(kept_only=True)[0])
        else:
            for track_id in ids:
                frames.update(int(frame) for frame in self.session.track_frames(track_id, kept_only=True))
        if track_ids is None:
            frames.update(int(frame) for frame in self.selected_selection_frames())
        if frames:
            return [(min(frames), max(frames))]
        return [(int(self.session.min_frame), int(self.session.max_frame))]

    def edit_scope_text(self, ranges: Iterable[tuple[int, int]], *, all_frames: bool | None = None) -> str:
        text = ranges_to_text(list(ranges))
        enabled = self.all_frames_check.isChecked() if all_frames is None else bool(all_frames)
        return tr('All frame ({v0})',v0=text) if enabled else text

    def selected_edit_scope_text(self, ranges, *, all_frames=None):
        command=EditCommand("delete",dict(track_ids=sorted(self.selected_or_field_ids()),ranges=ranges))
        self.mark_command_scope(command,all_frames=all_frames)
        frames=set(self.session._frames_from_index(self.session.affected_index(command)))
        if self.manual_bundle is not None and self.manual_selection_names_for_edit():
            for track in self.manual_bundle.tracks:
                mask=self.manual_track_edit_mask(track,ranges)
                frames.update(self.manual_aligned_frames_for_track(track).loc[mask].dropna().round().astype(int))
        actual,count=actual_frame_ranges(ranges,frames)
        scope=self.edit_scope_text(actual,all_frames=all_frames) if actual else tr("none")
        return tr('{v0} ({v1} frame(s))',v0=scope,v1=count)

    def mark_command_scope(self, command: EditCommand, *, all_frames: bool | None = None) -> None:
        enabled = self.all_frames_check.isChecked() if all_frames is None else bool(all_frames)
        if not enabled:
            scope = self.local_box_selection_scope()
            if (scope and not command.params.get('_all_frames_scope')
                    and not command.params.get("_directional_split")
                    and command.op in {'delete','class','set_id','update_box'} and 'target_uids' not in command.params):
                command.params['target_uids'] = list(scope['uids'])
            return
        command.params["_all_frames_scope"] = True
        for child in command.params.get("commands", []) or []:
            if isinstance(child, dict):
                child.setdefault("params", {})["_all_frames_scope"] = True

    def local_box_selection_scope(self):
        scope = getattr(self, '_local_box_selection', None)
        if (scope and not self.all_frames_check.isChecked()
                and scope['revision'] == self.session.navigation_revision
                and scope['ids'] == self.selected_track_ids
                and self.parse_id_text(self.id_edit.text()) == scope['ids']
                and scope['text'] == self.range_edit.text()):
            return scope
        return None

    def selected_or_field_id(self) -> int | None:
        ids = self.selected_or_field_ids()
        return next(iter(ids)) if len(ids) == 1 else None

    def selected_or_field_ids(self) -> set[int]:
        if self.all_ids_check.isChecked():
            return set(self.all_track_ids())
        text = self.id_edit.text() if hasattr(self, "id_edit") else ""
        known = self.all_track_ids()
        return {
            int(track_id)
            for track_id in self.parse_id_text(text)
            if int(track_id) in known
        }

    def edit_selection_remap_for_command(self, command: EditCommand) -> dict[int, int]:
        """Return ID replacements that should follow a successful Edit command.

        Most edits retain the same identity.  Commands that explicitly replace
        one ID with another should move the selection to the resulting ID rather
        than leave a selected ID that no longer exists.
        """
        op = str(getattr(command, "op", "") or "").strip().lower()
        params = dict(getattr(command, "params", {}) or {})
        if op == "set_id":
            source = safe_int(params.get("track_id"), None)
            target = safe_int(params.get("new_id"), None)
            if 'track_ids' in params and target is not None:
                return {int(tid):int(target) for tid in params['track_ids']}
            if source is not None and target is not None:
                return {int(source): int(target)}
        if op == "merge":
            source = safe_int(params.get("source_id"), None)
            target = safe_int(params.get("target_id"), None)
            if source is not None and target is not None:
                return {int(source): int(target)}
        if op in {"batch_edit", "change_position"}:
            remap: dict[int, int] = {}
            for child in list(params.get("commands", []) or []):
                if not isinstance(child, dict) or str(child.get("op", "")).lower() != "merge":
                    continue
                child_params = dict(child.get("params", {}) or {})
                source = safe_int(child_params.get("source_id"), None)
                target = safe_int(child_params.get("target_id"), None)
                if source is not None and target is not None:
                    remap[int(source)] = int(target)
            return remap
        return {}

    def capture_edit_selection_state(self) -> dict[str, Any]:
        """Capture the user's Edit selection before refreshing the model/UI.

        The working dataframe is rebuilt after an Edit command, which can change
        row UIDs and cause table refreshes to clear the ID field.  Track IDs are
        the stable user intent, so preserve them independently of row UIDs.
        """
        raw_id_text = self.id_edit.text() if hasattr(self, "id_edit") else ""
        track_ids = {
            int(tid)
            for tid in getattr(self, "selected_track_ids", set())
            if safe_int(tid, None) is not None
        }
        # Edit commands may be invoked from a typed ID even when no table/canvas
        # row is currently selected.  Treat that field as the intended selection.
        if not track_ids and str(raw_id_text).strip():
            track_ids.update(int(tid) for tid in self.parse_id_text(raw_id_text))
        active_track_id = safe_int(getattr(self, "active_track_id", None), None)
        if active_track_id is None and track_ids:
            active_track_id = min(track_ids)
        return {
            "track_ids": track_ids,
            "selected_manual_keys": set(getattr(self, "selected_manual_keys", set())),
            "selected_manual_whole_track_names": set(
                getattr(self, "selected_manual_whole_track_names", set())
            ),
            "active_track_id": active_track_id,
            "active_manual_track_name": getattr(self, "active_manual_track_name", None),
            "active_manual_frame": getattr(self, "active_manual_frame", None),
            "selection_indicator_prefer_manual": bool(
                getattr(self, "selection_indicator_prefer_manual", False)
            ),
            "id_text": str(raw_id_text),
        }

    def restore_edit_selection_state(
        self,
        state: dict[str, Any],
        *,
        id_remap: dict[int, int] | None = None,
    ) -> None:
        """Restore stable selection state after an Edit and dataframe rebuild."""
        remap = {int(old): int(new) for old, new in dict(id_remap or {}).items()}
        track_ids = {
            remap.get(int(tid), int(tid))
            for tid in set(state.get("track_ids", set()))
            if safe_int(tid, None) is not None
        }
        active_track_id = safe_int(state.get("active_track_id"), None)
        if active_track_id is not None:
            active_track_id = remap.get(int(active_track_id), int(active_track_id))
        if active_track_id is None and track_ids:
            active_track_id = min(track_ids)

        self.selected_track_ids = set(track_ids)
        self.selected_uids = self.selected_uids_for_frame(self.current_frame)
        self.active_track_id = active_track_id
        self.active_uid = None
        if self.active_track_id is not None:
            row = self.row_for_track_frame(int(self.active_track_id), int(self.current_frame))
            if row is not None:
                self.active_uid = str(row.get("_review_uid", "")) or None
        if self.active_uid is None and self.selected_uids:
            self.active_uid = next(iter(sorted(self.selected_uids)))

        self.selected_manual_keys = set(state.get("selected_manual_keys", set()))
        self.selected_manual_whole_track_names = set(
            state.get("selected_manual_whole_track_names", set())
        )
        self.active_manual_track_name = state.get("active_manual_track_name")
        self.active_manual_frame = state.get("active_manual_frame")
        self.selection_indicator_prefer_manual = bool(
            state.get("selection_indicator_prefer_manual", False)
        )
        self.track_table_dirty = True

        if self.selected_track_ids or self.selected_manual_keys:
            self.set_selection_id_edit_text()
        elif hasattr(self, "id_edit") and str(state.get("id_text", "")).strip():
            self._id_text_guard = True
            self.id_edit.blockSignals(True)
            self.id_edit.setText(str(state.get("id_text", "")))
            self.id_edit.blockSignals(False)
            self._id_text_guard = False

    def command_delete(self, force_all: bool = False) -> None:
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.command('delete')
        if getattr(self,'filter_edit_rows',None) is not None and self.apply_filter_edit('delete'):
            return
        all_scope = bool(force_all or self.all_frames_check.isChecked())
        ranges = self.all_frame_edit_ranges() if all_scope else self.current_ranges(default_all=False)
        ids = self.selected_or_field_ids()
        manual_names = sorted(self.manual_selection_names_for_edit())
        manual_count = self.manual_selected_row_count(ranges)
        if not ids and not manual_count:
            QMessageBox.warning(self, tr("Missing ID"), tr("Select a box or enter an ID."))
            return
        parts = []
        if ids:
            parts.append(tr('{count} auto ID(s): {ids}',count=len(ids),ids=self.format_id_set(ids)))
        if manual_count:
            parts.append(
                tr('{count} manual point(s) from {names}',count=manual_count,
                   names=", ".join(manual_names) if manual_names else tr("the selected manual track"))
            )
        preview = tr('Delete {v0}\nframes={v1}', v0=('; '.join(parts)), v1=(self.selected_edit_scope_text(ranges,all_frames=all_scope)))
        decision = 'apply' if force_all else self.confirm_edit_scope(preview, 'delete', all_scope)
        if decision == 'all':
            return self.command_delete(force_all=True)
        if decision == 'range':
            ranges=self.use_range_scope();all_scope=False;decision='apply'
            manual_count=self.manual_selected_row_count(ranges)
        if decision != 'apply':
            return
        if not self.prepare_for_annotation_edit():
            return
        saved_id_text = self.id_edit.text()
        saved_manual_names = set(manual_names)
        delete_command = EditCommand("delete", {
            "ranges":ranges,"track_ids":sorted(ids),
            **({"track_id":next(iter(ids))} if len(ids)==1 else {}),
        },note=f"frames={self.edit_scope_text(ranges)}")
        self.mark_command_scope(delete_command,all_frames=all_scope)
        indexes = self.session.affected_index(delete_command) if ids else pd.Index([],dtype='int64')
        columns = [name for name in ('track_id','_review_uid') if name in self.session.working_df]
        before_rows = self.session.working_df.loc[indexes,columns]
        counts = before_rows['track_id'].value_counts() if 'track_id' in before_rows else pd.Series(dtype=int)
        auto_rows_before = {int(tid):int(counts.get(tid,0)) for tid in ids}
        source_uids_before = set(before_rows.get('_review_uid',pd.Series(dtype=str)).dropna().astype(str))
        delete_command.params['target_uids'] = sorted(source_uids_before)
        try:
            self.begin_processing()
            changed_manual = self.apply_manual_delete(ranges) if manual_count else 0
            if ids:
                self.session.add_command(delete_command)
            if ids or changed_manual:
                delete_context = EditCommand(
                    "delete",
                    {
                        "track_id": min(ids) if ids else None,
                        "track_ids": sorted(int(value) for value in ids),
                        "ranges": list(ranges),
                        "source_uids": sorted(source_uids_before),
                        "manual_track_names": sorted(saved_manual_names),
                    },
                    note=f"frames={self.edit_scope_text(ranges)}",
                )
                self.mark_command_scope(delete_context, all_frames=all_scope)
                self.after_model_changed(
                    (
                        f"delete: auto IDs={self.format_id_set(ids)} "
                        f"frames={self.edit_scope_text(ranges)}"
                        if ids
                        else (
                            f"manual delete: {changed_manual} point(s), "
                            f"frames={self.edit_scope_text(ranges)}"
                        )
                    ),
                    command=delete_context,
                )
            # Deletion changes rows, not the user's ID intent. Keep the selected
            # IDs visible even when the selected range removed every row.
            self.selected_track_ids = {int(tid) for tid in ids}
            self.selected_uids = set()
            self.selected_manual_keys = set()
            self.selected_manual_whole_track_names = set(saved_manual_names)
            self.active_track_id = min(ids) if ids else None
            self.active_uid = None
            self.id_edit.blockSignals(True)
            self.id_edit.setText(saved_id_text)
            self.id_edit.blockSignals(False)
            self.update_selected_info()
            self.update_slider_marks()
            self.show_frame(self.current_frame, update_panels=True)
            status_parts: list[str] = []
            if ids:
                counts = ", ".join(
                    f"{display_track_id(tid)} ({auto_rows_before.get(int(tid), 0)} row(s))"
                    for tid in sorted(ids)
                )
                status_parts.append(f"auto IDs={counts}")
            if changed_manual:
                status_parts.append(
                    f"manual IDs={', '.join(manual_names) or '-'} ({changed_manual} point(s))"
                )
            self.statusBar().showMessage(
                tr('delete: {v0} frames={v1}', v0=('; '.join(status_parts)), v1=(self.edit_scope_text(ranges))),
                8000,
            )
        except EditCancelled:
            self.handle_edit_cancelled()
            return False
        except Exception as exc:
            QMessageBox.critical(self, tr("Edit failed"), tr(str(exc)))
        finally:
            self.end_processing()

    def command_class(self, force_all: bool = False) -> None:
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.command('class')
        if getattr(self,'filter_edit_rows',None) is not None:
            new_class = self.class_combo.currentText()
            if new_class not in self.class_names:
                QMessageBox.warning(self,tr('Choose class'),tr('Choose a single class before applying.'))
                return
            self.apply_filter_edit('class',class_name=new_class)
            return
        all_scope = bool(force_all or self.all_frames_check.isChecked())
        ranges = self.all_frame_edit_ranges() if all_scope else self.current_ranges(default_all=False)
        ids = self.selected_or_field_ids()
        manual_count = self.manual_selected_row_count(ranges)
        if not ids and not manual_count:
            QMessageBox.warning(self, tr("Missing ID"), tr("Select a box or enter an ID."))
            return
        new_class = self.class_combo.currentText()
        if new_class not in self.class_names:
            QMessageBox.warning(self, tr("Choose class"), tr("Choose a configured class before applying."))
            return
        parts = []
        if ids:
            parts.append(tr('{count} auto ID(s): {ids}',count=len(ids),ids=self.format_id_set(ids)))
        if manual_count:
            parts.append(tr('{count} manual point(s)',count=manual_count))
        preview = tr('Change class for {v0}\nclass={v1}\nframes={v2}', v0=('; '.join(parts)), v1=(new_class), v2=(self.selected_edit_scope_text(ranges,all_frames=all_scope)))
        decision = 'apply' if force_all else self.confirm_edit_scope(preview, 'class', all_scope)
        if decision == 'all':
            return self.command_class(force_all=True)
        if decision == 'range':
            ranges=self.use_range_scope();all_scope=False;decision='apply'
            manual_count=self.manual_selected_row_count(ranges)
        if decision != 'apply':
            return
        if len(ids) == 1 and not manual_count:
            command = EditCommand('class', dict(track_id=next(iter(ids)), ranges=ranges, **{'class': new_class}))
            self.mark_command_scope(command, all_frames=all_scope)
            self.confirm_and_apply(command, confirm=False)
            return
        if not self.prepare_for_annotation_edit():
            return
        try:
            self.begin_processing()
            changed_manual = self.apply_manual_class(ranges, new_class) if manual_count else 0
            if ids:
                class_command = EditCommand(
                    "class",
                    {"track_ids": sorted(ids), "ranges": ranges, "class": new_class},
                )
                self.mark_command_scope(class_command, all_frames=all_scope)
                self.session.add_command(class_command)
            if ids:
                context = EditCommand(
                    "class",
                    {
                        "track_ids": sorted(int(value) for value in ids),
                        "ranges": list(ranges),
                        "class": new_class,
                    },
                )
                self.mark_command_scope(context, all_frames=all_scope)
                self.after_model_changed(
                    f"class {new_class}: IDs {self.format_id_set(ids)} frames={self.edit_scope_text(ranges)}",
                    command=context,
                )
            elif changed_manual:
                self.update_selected_info()
                self.update_slider_marks()
                self.show_frame(self.current_frame, update_panels=True)
        except EditCancelled:
            self.handle_edit_cancelled()
            return False
        except Exception as exc:
            QMessageBox.critical(self, tr("Edit failed"), tr(str(exc)))
        finally:
            self.end_processing()

    def resolve_change_id_overlaps(self, command: EditCommand, *, session=None) -> EditCommand | None:
        """Resolve conflicts on the final chosen scope before changing any rows."""
        session = self.session if session is None else session
        data = session.working_df
        if data.empty:
            return command
        target = int(command.params['new_id'])
        affected_index = getattr(session, 'affected_index', None)
        affected = affected_index(command) if affected_index is not None else session._affected_mask(data, command)
        source = data.loc[affected, ['frame', 'track_id', '_review_uid']]
        if source.empty:
            return command
        repeated = source.duplicated(['frame', 'track_id'], keep=False)
        skipped = set(source.loc[repeated, 'frame'].astype(int))
        if skipped and QMessageBox.question(self, tr('Duplicate ID'),
                tr('A selected ID already has multiple boxes on {v0}. Skip these frames? Choose No to cancel.',
                   v0=ranges_to_text(contiguous_ranges(skipped))),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return None
        source = source.loc[~source['frame'].isin(skipped)]
        target_rows = (session._index_for_track(target) if affected_index is not None
                       else data['track_id'].eq(target))
        destination = data.loc[target_rows, source.columns]
        destination = destination.loc[destination['frame'].isin(source['frame'])]
        rows = pd.concat([source, destination]) if not destination.empty else source
        from core.identity_review import merge_overlap_intervals
        overlaps = merge_overlap_intervals({int(tid): set(group['frame'].astype(int))
                                            for tid, group in rows.groupby('track_id', sort=False)})
        document = self.session
        revision = self._annotation_revision
        dropped = set()
        total = sum(len(ids) - 1 for _, _, ids in overlaps)
        number = 0
        for first, last, ids in overlaps:
            winner = target if target in ids else ids[0]
            others = [tid for tid in ids if tid != winner]
            for index, other in enumerate(others):
                number += 1
                answer = self.confirm_merge_overlap(winner, other, (first, last),
                                                    index=number, total=total, change_id=True)
                if document is not self.session or revision != self._annotation_revision:
                    self.statusBar().showMessage(tr('Annotations changed. Change ID was canceled.'), 8000)
                    return None
                if answer == QMessageBox.StandardButton.Ignore:
                    skipped.update(range(first, last + 1))
                    number += len(others) - index - 1
                    break
                if answer == QMessageBox.StandardButton.No:
                    winner = other
                elif answer != QMessageBox.StandardButton.Yes:
                    return None
            else:
                losers = rows['track_id'].isin(set(ids) - {winner})
                dropped.update(rows.loc[losers & rows['frame'].between(first, last), '_review_uid'].astype(str))
        if skipped:
            remaining = set(source['frame'].astype(int)) - skipped
            if not remaining:
                self.statusBar().showMessage(tr('All overlapping ranges were skipped; annotations unchanged.'), 6000)
                return None
            command.params['ranges'] = contiguous_ranges(remaining)
        if dropped:
            command.params['remove_uids'] = sorted(dropped)
        return command

    def duplicate_id_frames(self) -> dict[int, list[int]]:
        """Return IDs mapped to frames where that ID has multiple rows."""
        df = self.session.working_df
        if df.empty or "frame" not in df.columns or "track_id" not in df.columns:
            return {}
        work = pd.DataFrame(
            {
                "frame": pd.to_numeric(df["frame"], errors="coerce"),
                "track_id": pd.to_numeric(df["track_id"], errors="coerce"),
            }
        ).dropna()
        if work.empty:
            return {}
        work["frame"] = work["frame"].round().astype(int)
        work["track_id"] = work["track_id"].round().astype(int)
        counts = work.groupby(["track_id", "frame"], sort=True).size()
        duplicate_pairs = counts[counts > 1]
        result: dict[int, list[int]] = {}
        for track_id, frame in duplicate_pairs.index.tolist():
            result.setdefault(int(track_id), []).append(int(frame))
        return {track_id: sorted(set(frames)) for track_id, frames in sorted(result.items())}

    def show_duplicate_ids(self) -> None:
        duplicates = self.duplicate_id_frames()
        if not duplicates:
            QMessageBox.information(self, tr("Duplicate ID"), tr("No duplicate IDs were found."))
            return
        lines = [
            f"{display_track_id(track_id)} ({ranges_to_text(contiguous_ranges(frames))})"
            for track_id, frames in duplicates.items()
        ]
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Duplicate ID"))
        dialog.resize(520, 420)
        layout = QVBoxLayout(dialog)
        note = QLabel(tr("IDs appearing more than once in a single frame:"))
        layout.addWidget(note)
        output = QTextEdit()
        output.setReadOnly(True)
        output.setPlainText("\n".join(lines))
        layout.addWidget(output)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def command_merge(self, force_all: bool = False) -> None:
        if getattr(self, '_merge_overlap_dialog', None) is not None:
            self._merge_overlap_dialog.raise_()
            return
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.native_command('command_merge', force_all=force_all)
        target_id = safe_int(self.merge_target_edit.text(), None)
        source_ids = sorted(self.parse_id_text(self.merge_source_edit.text()))
        source_ids = [source_id for source_id in source_ids if source_id != target_id]
        if target_id is None or not source_ids:
            QMessageBox.warning(self, tr("Missing IDs"), tr("Enter both merge target and source IDs."))
            return
        if not getattr(self, '_preview_native_edit', False) and not self.prepare_for_annotation_edit():
            return
        interpolate_enabled = bool(
            getattr(self, "id_interpolate_between_check", None)
            and self.id_interpolate_between_check.isChecked()
        )
        all_scope = bool(force_all or self.all_frames_check.isChecked())
        participating_ids = [int(target_id), *(int(value) for value in source_ids)]
        revision = (self.session, self._annotation_revision, getattr(self.session, '_document_generation', 0))
        def ranges_for_scope():
            return self.all_frame_edit_ranges(participating_ids) if all_scope else self.current_ranges(default_all=True)
        def summary(ranges):
            lines = [tr('Merge ID {v0} into {v1} on {v2}.', v0=(display_track_id(source_id)), v1=(display_track_id(target_id)), v2=(self.edit_scope_text(ranges, all_frames=all_scope))) for source_id in source_ids]
            if interpolate_enabled:lines.append(tr('Interpolate bounded gaps between the merged segments.'))
            return '\n'.join(lines)
        merge_ranges = ranges_for_scope()
        decision = self.ask_confirm_edit(summary(merge_ranges),allow_range=True) if all_scope else self.confirm_partial_merge(summary(merge_ranges))
        if decision == 'cancel':return
        if decision == 'all':
            all_scope = True
            merge_ranges = ranges_for_scope()
        if decision == 'range':
            merge_ranges=self.use_range_scope();all_scope=False
        if revision != (self.session, self._annotation_revision, getattr(self.session, '_document_generation', 0)):
            self.statusBar().showMessage(help_message('operations.merge.changed'), 8000)
            return
        child_commands: list[dict[str, Any]] = []
        local=self.local_box_selection_scope()
        source_scopes=(local.get('merge_ranges',{}) if local and not all_scope
                       and local.get('merge_target')==target_id and set(local.get('merge_ranges',{}))==set(source_ids) else {})
        in_scope = lambda frame: any(a <= frame <= b for a, b in merge_ranges)
        frames_by_id = {tid:{int(frame) for frame in self.session.track_frames(tid, kept_only=True) if in_scope(frame)
                             and any(a<=frame<=b for a,b in source_scopes.get(tid,merge_ranges))}
                        for tid in participating_ids}
        winners = {}
        for tid,frames in frames_by_id.items():
            for frame in frames:winners.setdefault(frame,tid)
        from core.identity_review import merge_overlap_intervals
        overlaps = merge_overlap_intervals(frames_by_id)
        skipped = []
        total = sum(len(ids)-1 for _start,_end,ids in overlaps)
        index = 0
        for start,end,ids in overlaps:
            winner = int(target_id) if target_id in ids else ids[0]
            others = [tid for tid in ids if tid != winner]
            resolved = []
            skip = False
            for other_index,other in enumerate(others):
                index += 1
                answer = self.confirm_merge_overlap(winner, other, (start,end), index=index, total=total)
                if answer not in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No, QMessageBox.StandardButton.Ignore):return
                if revision != (self.session, self._annotation_revision, getattr(self.session, '_document_generation', 0)):
                    self.statusBar().showMessage(help_message('operations.merge.changed'), 8000)
                    return
                if answer == QMessageBox.StandardButton.Ignore:
                    skipped.append((start,end));skip=True
                    index+=len(others)-other_index-1
                    break
                loser = other if answer == QMessageBox.StandardButton.Yes else winner
                resolved.append(dict(op='delete',params=dict(track_id=int(loser),ranges=[(start,end)]),note='resolve merge overlap'))
                if answer == QMessageBox.StandardButton.No:winner = other
            if skip:continue
            child_commands.extend(resolved)
            for frame in range(start,end+1):winners[frame] = winner

        def excluding_skipped(ranges):
            remaining=[]
            for start,end in ranges:
                cursor=start
                for first,last in skipped:
                    if last<cursor:continue
                    if first>end:break
                    if cursor<first:remaining.append((cursor,first-1))
                    cursor=max(cursor,last+1)
                if cursor<=end:remaining.append((cursor,end))
            return remaining

        effective_ranges=excluding_skipped(merge_ranges)
        for source_id in source_ids:
            if not effective_ranges:break
            params: dict[str, Any] = {
                "target_id": int(target_id),
                "source_id": int(source_id),
                "ranges": excluding_skipped(source_scopes.get(source_id,merge_ranges)),
            }
            child_commands.append({"op": "merge", "params": params})
        actual_source_ranges = {source_id: excluding_skipped(source_scopes.get(source_id, merge_ranges))
                                for source_id in source_ids}
        interpolate_anchors, interpolate_gap_ranges = self.merge_interpolation_plan(
            int(target_id), source_ids, merge_ranges, winners=winners, source_ranges=actual_source_ranges)
        interpolate_gap_ranges=excluding_skipped(interpolate_gap_ranges)
        if interpolate_enabled and interpolate_anchors and interpolate_gap_ranges:
            child_commands.append(
                {
                    "op": "interpolate",
                    "params": {
                        "track_id": int(target_id),
                        "anchors": interpolate_anchors,
                        "gap_ranges": interpolate_gap_ranges,
                        "override_existing": False,
                    },
                    "note": "interpolate between merged ID segments",
                }
            )
        if not child_commands:
            self.statusBar().showMessage(tr('All overlapping ranges were skipped; annotations unchanged.'),6000)
            return
        command = EditCommand(
            "batch_edit",
            {"commands": child_commands},
            note=f"Merge {len(source_ids)} source ID(s) into {display_track_id(target_id)}"+(f'; skipped {ranges_to_text(skipped)}' if skipped else ''),
        )
        self.mark_command_scope(command, all_frames=all_scope)
        self.confirm_and_apply(command, confirm=False, preview_override=summary(merge_ranges))

    def confirm_merge_overlap(self, first_id, second_id, interval, *, index=1, total=1, change_id=False):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('Duplicate ID' if change_id else 'IDs overlap'))
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel(help_message('operations.merge.overlap',index=index,total=total,frames=ranges_to_text([interval]))))
        buttons = QDialogButtonBox()
        goto = buttons.addButton(tr('Goto range'),QDialogButtonBox.ButtonRole.ActionRole)
        first = dialog.keep_first_btn = buttons.addButton(tr('Keep ID {v0}', v0=(display_track_id(first_id))),QDialogButtonBox.ButtonRole.ActionRole)
        second = dialog.keep_second_btn = buttons.addButton(tr('Keep ID {v0}', v0=(display_track_id(second_id))),QDialogButtonBox.ButtonRole.ActionRole)
        skip = buttons.addButton(tr('Skip range'),QDialogButtonBox.ButtonRole.ActionRole)
        cancel = buttons.addButton(tr('Cancel change' if change_id else 'Cancel merge'),QDialogButtonBox.ButtonRole.RejectRole)
        cancel.setDefault(True);layout.addWidget(buttons)
        answer = {'value': QMessageBox.StandardButton.Cancel if change_id else QMessageBox.StandardButton.Ignore}
        goto.clicked.connect(lambda:self.seek_frame(interval[0]))
        set_help(goto, tr('Go to the first frame of this overlap.') if change_id else help_message('operations.merge.goto_overlap'))
        first.clicked.connect(lambda:(answer.update(value=QMessageBox.StandardButton.Yes),dialog.accept()))
        second.clicked.connect(lambda:(answer.update(value=QMessageBox.StandardButton.No),dialog.accept()))
        skip.clicked.connect(lambda: (answer.update(value=QMessageBox.StandardButton.Ignore), dialog.accept()))
        cancel.clicked.connect(lambda:(answer.update(value=QMessageBox.StandardButton.Cancel),dialog.reject()))
        dialog.setWindowModality(Qt.WindowModality.NonModal)
        dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        loop = QEventLoop(self)
        dialog.finished.connect(loop.quit)
        def abort():answer.update(value=QMessageBox.StandardButton.Cancel);loop.quit()
        QApplication.instance().aboutToQuit.connect(abort)
        self._merge_overlap_dialog = dialog
        dialog.show()
        try:
            loop.exec()
            return answer['value']
        finally:
            QApplication.instance().aboutToQuit.disconnect(abort)
            self._merge_overlap_dialog = None
            dialog.deleteLater()
            loop.deleteLater()

    def confirm_edit_scope(self, preview, operation, all_frames):
        if not self.edit_confirmation_required(operation):
            return 'apply'
        if not all_frames:
            return self.confirm_partial_merge(preview)
        return self.ask_confirm_edit(preview,allow_range=True)

    def confirm_partial_merge(self, preview: str) -> str:
        return self.ask_confirm_edit(preview, allow_all=True)

    def command_split(self) -> None:
        self.command_change_id_with_scope(split=True)

    def command_change_id(self) -> None:
        self.command_change_id_with_scope(split=False)

    def split_id_ranges(self, ranges, last_frame):
        if not self.range_edit.text().strip().isdigit():
            return ranges
        pivot = ranges[0][0]
        return [(1, pivot)] if self.reverse_play_check.isChecked() else [(pivot, max(pivot, last_frame))]

    def command_change_id_with_scope(self, *, split: bool) -> None:
        if self.annotation_commit_busy():
            return
        if getattr(self, '_merge_overlap_dialog', None) is not None:
            self._merge_overlap_dialog.raise_()
            return
        from ui.preview_editing import editor
        effective_all = self.all_frames_check.isChecked()
        if (preview := editor(self)) is not None:
            return preview.command('set_id', all_frames=effective_all, split=split)
        if not self.prepare_for_annotation_edit():
            return
        ids = self.selected_or_field_ids()
        raw_new = self.split_new_id_edit.text().strip()
        new_id = safe_int(raw_new, None) if raw_new else None
        if ids and new_id is None:
            if raw_new:
                QMessageBox.warning(self, tr("Invalid new ID"), tr("New ID must be numeric."))
                return
            new_id = self.session.next_available_track_id()
            raw_new = str(new_id)
        if ids and ids == {new_id}:
            QMessageBox.information(self, tr("No ID change"), tr("New ID is the same as the current ID."))
            return
        sources = ids - {new_id}
        scope = {'track_id': next(iter(sources))} if len(sources) == 1 else {'track_ids': sorted(sources)}

        def requested_ranges(all_frames):
            if all_frames:
                return self.all_frame_edit_ranges(ids or None)
            ranges = self.current_ranges(default_all=False)
            return self.split_id_ranges(ranges, self.session.max_frame) if split else ranges

        def new_command(ranges, all_frames):
            params = {**scope, 'ranges': ranges, 'new_id': new_id}
            if split and not all_frames and self.range_edit.text().strip().isdigit():
                params['_directional_split'] = True
            command = EditCommand('set_id', params)
            self.mark_command_scope(command, all_frames=all_frames)
            return command

        ranges = requested_ranges(effective_all)
        manual_count = self.manual_selected_row_count(ranges)
        if not ids and not self.manual_selection_names_for_edit():
            QMessageBox.warning(self, tr("Missing ID"), tr("Select the ID to change first."))
            return
        if not raw_new:
            QMessageBox.warning(self, tr("Missing new ID"), tr("Enter the target manual ID/name in the New ID box."))
            return
        command = new_command(ranges, effective_all)
        if manual_count:
            frame_text = self.selected_edit_scope_text(ranges, all_frames=effective_all)
            if ids:
                preview = tr('Change auto IDs {v0} to {v1} and rename {v2} manual point(s) to {v3}\nframes={v4}',
                             v0=self.format_id_set(sources), v1=display_track_id(new_id), v2=manual_count, v3=raw_new, v4=frame_text)
            else:
                preview = tr('Rename {v0} manual point(s) to {v1}\nframes={v2}',
                             v0=manual_count, v1=raw_new, v2=frame_text)
        else:
            preview = self.session.preview_command(command, translate=tr)
        decision = self.ask_confirm_edit(preview, allow_all=not effective_all, allow_range=effective_all,
                                         default_yes=True)
        if decision == 'range':
            self.use_range_scope()
            effective_all = False
        elif decision == 'all':
            effective_all = True
        elif decision != 'apply':
            return
        if decision in ('range', 'all'):
            ranges = requested_ranges(effective_all)
            command = new_command(ranges, effective_all)
        if ids:
            command = self.resolve_change_id_overlaps(command)
            if command is None:
                return
            ranges = command.params['ranges']
        if not self.manual_selected_row_count(ranges):
            if ids:
                self.confirm_and_apply(command, confirm=False)
            return
        if not self.prepare_for_annotation_edit():
            return
        self.begin_processing()
        try:
            self.processing_checkpoint()
            self.apply_manual_rename(raw_new, ranges)
            if ids:
                self.session.add_command(command)
                self.after_model_changed(command.describe(), command=command,
                                         selection_remap={source: new_id for source in sources})
            else:
                self.update_selected_info()
                self.show_frame(self.current_frame, update_panels=True)
        except EditCancelled:
            self.handle_edit_cancelled()
        except Exception as exc:
            QMessageBox.critical(self, tr("Edit failed"), tr(str(exc)))
        finally:
            self.end_processing()

    def box_values(self, keys: list[str] | None = None) -> dict[str, float] | None:
        widgets = {"x": self.x_edit, "y": self.y_edit, "w": self.w_edit, "h": self.h_edit}
        keys = keys or ["x", "y", "w", "h"]
        values: dict[str, float] = {}
        for key in keys:
            value = safe_float(widgets[key].text(), math.nan)
            if not math.isfinite(value):
                QMessageBox.warning(self, tr("Invalid box"), tr('{v0} must be numeric.', v0=(key)))
                return None
            values[key] = value
        return values

    def box_values_no_warning(self, keys: list[str] | None = None) -> dict[str, float] | None:
        widgets = {"x": self.x_edit, "y": self.y_edit, "w": self.w_edit, "h": self.h_edit}
        keys = keys or ["x", "y", "w", "h"]
        values: dict[str, float] = {}
        for key in keys:
            value = safe_float(widgets[key].text(), math.nan)
            if not math.isfinite(value):
                return None
            values[key] = value
        return values

    def change_box_values(self, keys: list[str] | None = None) -> dict[str, float] | None:
        """Read Change-position fields, defaulting an empty W/H to 30 px.

        The defaults are applied only to the pending edit/preview.  The line
        edits remain empty so an absent size is still visually distinguishable
        from a size the user explicitly entered.
        """
        widgets = {"x": self.x_edit, "y": self.y_edit, "w": self.w_edit, "h": self.h_edit}
        keys = keys or ["x", "y", "w", "h"]
        values: dict[str, float] = {}
        for key in keys:
            value = safe_float(widgets[key].text(), math.nan)
            if key in {"w", "h"} and (not math.isfinite(value) or value <= 0):
                value = 30.0
            if not math.isfinite(value):
                return None
            values[key] = float(value)
        return values

    def box_text(self, box: dict[str, Any]) -> str:
        parts: list[str] = []
        for key in ["x", "y", "w", "h"]:
            value = safe_float(box.get(key), math.nan)
            if math.isfinite(value):
                parts.append(f"{key}={value:.0f}")
        return " ".join(parts)

    def clear_pending_draw(self) -> None:
        self.clear_linear_change_preview()
        self.pending_draw_box = None
        self.pending_draw_context = None
        self._pending_draw_frame = None
        if hasattr(self, "canvas"):
            self.canvas.set_pending_box(None)

    def current_preview_base_box(self) -> dict[str, float] | None:
        row = self.current_active_row()
        if row is None:
            x = safe_float(self.x_edit.text(), math.nan)
            y = safe_float(self.y_edit.text(), math.nan)
            w = safe_float(self.w_edit.text(), math.nan)
            h = safe_float(self.h_edit.text(), math.nan)
            if not (math.isfinite(x) and math.isfinite(y)):
                return None
            if not math.isfinite(w) or w <= 0:
                w = 30.0
            if not math.isfinite(h) or h <= 0:
                h = 30.0
            return {"x": float(x), "y": float(y), "w": float(w), "h": float(h)}
        box = {key: safe_float(row.get(key), math.nan) for key in ["x", "y", "w", "h"]}
        if not (math.isfinite(box["x"]) and math.isfinite(box["y"])):
            return None
        if not math.isfinite(box["w"]) or box["w"] <= 0:
            box["w"] = 30.0
        if not math.isfinite(box["h"]) or box["h"] <= 0:
            box["h"] = 30.0
        return box

    def update_change_preview(self, *_args) -> None:
        if not hasattr(self, "change_xy_check"):
            return
        if self.add_draw_check.isChecked() or self.change_draw_check.isChecked():
            return
        keys = self.active_change_keys()
        if not keys:
            self.clear_linear_change_preview()
            if self.pending_draw_context is None:
                self.canvas.set_pending_box(None)
            return
        values = self.change_box_values(keys)
        if values is None:
            self.clear_linear_change_preview()
            return
        if len(keys) == 4:
            preview = values
        else:
            base = self.current_preview_base_box()
            if base is None:
                self.clear_linear_change_preview()
                return
            preview = dict(base)
            preview.update(values)
        handles = bool(self.change_wh_check.isChecked() or self.change_xywh_check.isChecked())
        resize_mode = "wh" if self.change_wh_check.isChecked() else "xywh"
        self.canvas.set_pending_box(preview, color=QColor(255, 230, 0), handles=handles, resize_mode=resize_mode)
        self.queue_linear_change_preview(preview)

    def queue_linear_change_preview(self, box):
        """Coalesce pointer/field changes without staging annotation edits."""
        if not (self.apply_change_btn.isChecked() and self.change_continuous_check.isChecked()):
            self.clear_linear_change_preview()
            return
        from ui.preview_editing import editor
        if editor(self) is not None:
            self.clear_linear_change_preview()
            return
        self._linear_change_preview_box = dict(box)
        self._linear_change_preview_frame = int(self.current_frame)
        timer = getattr(self, '_linear_change_preview_timer', None)
        if timer is None:
            timer = self._linear_change_preview_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self.flush_linear_change_preview)
        if not timer.isActive():timer.start(16)

    def clear_linear_change_preview(self):
        """Restore the trail from the retained local rows, including prior staged edits."""
        timer = getattr(self, '_linear_change_preview_timer', None)
        if timer is not None:timer.stop()
        self._linear_change_preview_box = None
        self._linear_change_preview_frame = None
        state = getattr(self, '_linear_change_preview', None)
        self._linear_change_preview = None
        if state and state.get('base') is not None and state['key'][:2] == (id(self.session.working_df), self._annotation_revision):
            self.update_continuous_trails(dict(rows=state['shown'], manual=[]), dict(rows=state['base'], manual=[]))

    def flush_linear_change_preview(self):
        """Reuse one anchor plan and patch only this pending edit's linear spans."""
        box = getattr(self, '_linear_change_preview_box', None)
        if box is None:return
        tid = self.selected_or_field_id()
        key = (id(self.session.working_df), self._annotation_revision, int(self.current_frame), tid,
               len(self._continuous_change_commands))
        state = getattr(self, '_linear_change_preview', None)
        if state is None or state['key'] != key:
            self.clear_linear_change_preview()
            state = self._linear_change_preview = dict(key=key, base=None)
            self._linear_change_preview_frame = key[2]
            if tid is None:return
            index = self.session.affected_index(EditCommand('update_box', dict(track_id=tid, ranges=[(key[2], key[2])], box={})))
            pieces = self.session._linear_edit_segments(self.session.working_df, index)
            if not pieces:return
            context = index
            for left, right, inside in pieces:context = context.union(inside).union(pd.Index([left, right]))
            columns = [column for column in ('track_id', 'frame', 'x', 'y', 'analysis_keep') if column in self.session.working_df]
            base = self.session.working_df.loc[context, columns].copy().astype({'x':float, 'y':float})
            state.update(base=base, shown=base, index=index, pieces=[(left, right, inside,
                (base.loc[inside, 'frame'].to_numpy(float)-base.at[left, 'frame'])/(base.at[right, 'frame']-base.at[left, 'frame']))
                for left, right, inside in pieces])
        if state['base'] is None:return
        rows = state['base'].copy()
        for column in ('x', 'y'):
            rows.loc[state['index'], column] = float(box[column])
            for left, right, inside, ratio in state['pieces']:
                a, b = rows.at[left, column], rows.at[right, column]
                rows.loc[inside, column] = a+(b-a)*ratio
        self.update_continuous_trails(dict(rows=state['shown'], manual=[]), dict(rows=rows, manual=[]))
        state['shown'] = rows

    def set_box_fields_from_box(self, box: dict[str, Any]) -> None:
        for key, widget in [("x", self.x_edit), ("y", self.y_edit), ("w", self.w_edit), ("h", self.h_edit)]:
            widget.blockSignals(True)
            widget.setText(str(int(round(safe_float(box.get(key), 0.0)))))
            widget.blockSignals(False)

    def handle_adjusted_box(self, box: dict) -> None:
        self.pending_draw_box = {key: float(safe_float(box.get(key), 0.0)) for key in ["x", "y", "w", "h"]}
        self.set_box_fields_from_box(box)
        self.queue_linear_change_preview(box)

    def command_add(self) -> bool:
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.command('add')
        box = self.box_values(["x", "y", "w", "h"])
        if box is None:
            return False
        ranges = self.current_ranges(default_all=False)
        tid = safe_int(self.id_edit.text(), None)
        manual_names = self.manual_selection_names_for_edit()
        if tid is None and manual_names:
            name = sorted(manual_names)[0]
            frame_count = sum(int(end) - int(start) + 1 for start, end in ranges)
            preview = (
                tr('Add {v0} manual point(s) to {v1} class={v2} frames={v3}\nposition: x={v4:.0f} y={v5:.0f}', v0=(frame_count), v1=(name), v2=(self.add_class_combo.currentText()), v3=(self.edit_scope_text(ranges)), v4=(safe_float(box.get('x'), math.nan)), v5=(safe_float(box.get('y'), math.nan)))
            )
            decision=self.ask_confirm_edit(preview,allow_range=self.all_frames_check.isChecked())
            if decision=='range':ranges=self.use_range_scope()
            elif decision != 'apply':
                return False
            if not self.prepare_for_annotation_edit():
                return False
            self.begin_processing()
            try:
                ok = bool(self.apply_manual_add_points(name, ranges, box, self.add_class_combo.currentText()))
                if ok and self.pending_draw_context == "add":
                    self.clear_pending_draw()
                    self.add_draw_check.setChecked(False)
                self.update_selected_info()
                self.show_frame(self.current_frame, update_panels=True)
                return ok
            except EditCancelled:
                self.handle_edit_cancelled()
                return False
            finally:
                self.end_processing()
        if tid is None:
            tid = self.session.next_available_track_id()
        frame_count = sum(int(end) - int(start) + 1 for start, end in ranges)
        preview = (
            tr('Add {v0} row(s) as ID {v1} class={v2} frames={v3}\nbox: {v4}', v0=(frame_count), v1=(display_track_id(tid)), v2=(self.add_class_combo.currentText()), v3=(self.edit_scope_text(ranges)), v4=(self.box_text(box)))
        )
        ok = self.confirm_and_apply(
            EditCommand("add", {"track_id": tid, "ranges": ranges, "class": self.add_class_combo.currentText(), "box": box}),
            preview_override=preview,
        )
        if ok and self.pending_draw_context == "add":
            self.clear_pending_draw()
            self.add_draw_check.setChecked(False)
        return ok

    def command_update_box(self, keys: list[str], *, preview_override: str | None = None) -> bool:
        self.clear_linear_change_preview()
        from ui.preview_editing import editor
        if (preview := editor(self)) is not None:
            return preview.command('update_box', keys=keys)
        if getattr(self,'filter_edit_rows',None) is not None and self.filter_edit_guard():
            return False
        box = self.change_box_values(keys)
        if box is None:
            missing = [
                key
                for key, widget in {"x": self.x_edit, "y": self.y_edit, "w": self.w_edit, "h": self.h_edit}.items()
                if key in keys
                and key in {"x", "y"}
                and not math.isfinite(safe_float(widget.text(), math.nan))
            ]
            detail = ", ".join(missing) if missing else "/".join(keys)
            self.statusBar().showMessage(tr('No position change: numeric {v0} required.', v0=(detail)), 5000)
            return False
        # Change position is intentionally frame-local. All frames controls the
        # other Edit operations, but must never replicate one box position over
        # a whole track.
        ranges = [(int(self.current_frame), int(self.current_frame))]
        manual_count = self.manual_selected_row_count(ranges)
        manual_names = sorted(self.manual_selection_names_for_edit())
        manual_xy_keys = [key for key in keys if key in {"x", "y"}]
        typed_ids = self.parse_id_text(self.id_edit.text())
        tid = next(iter(typed_ids)) if len(typed_ids) == 1 else self.selected_or_field_id()
        if tid is None and not self.id_edit.text().strip() and self.change_continuous_check.isChecked():
            tid = self._continuous_change_track_id
        auto_target = tid is not None or not manual_count
        if manual_count and not manual_xy_keys and not auto_target:
            self.statusBar().showMessage(tr("No position change: manual points only store x/y; w/h were ignored."), 5000)
            return False
        if tid is None and auto_target:
            tid = self.session.next_available_track_id()
        target_frames = set(self.frames_from_ranges(ranges))
        existing_frames = set(self.session.track_frames(int(tid), kept_only=False)) & target_frames if tid is not None else set()
        missing_frames = target_frames - existing_frames if auto_target else set()
        full_box: dict[str, float] | None = None
        if auto_target and (missing_frames or not existing_frames):
            base_row = self.current_active_row()
            if base_row is None and tid is not None:
                track_rows = self.session.track_rows(int(tid), kept_only=False)
                if not track_rows.empty:
                    base_row = track_rows.iloc[0]
            full_box = {}
            for key in ["x", "y", "w", "h"]:
                value = box.get(key, math.nan)
                if not math.isfinite(safe_float(value, math.nan)) and base_row is not None:
                    value = safe_float(base_row.get(key), math.nan)
                if not math.isfinite(safe_float(value, math.nan)):
                    widget = {"x": self.x_edit, "y": self.y_edit, "w": self.w_edit, "h": self.h_edit}[key]
                    value = safe_float(widget.text(), math.nan)
                if key in {"w", "h"} and (
                    not math.isfinite(safe_float(value, math.nan))
                    or safe_float(value, math.nan) <= 0
                ):
                    value = 30.0
                if not math.isfinite(safe_float(value, math.nan)):
                    self.statusBar().showMessage(
                        tr('No position change: {v0} is required to add a box in missing frame(s) {v1}.', v0=(key), v1=(ranges_to_text(contiguous_ranges(missing_frames) or ranges))),
                        6000,
                    )
                    return False
                full_box[key] = float(value)
        commands: list[EditCommand] = []
        if auto_target and existing_frames:
            commands.append(EditCommand("update_box", {"track_id": tid, "ranges": contiguous_ranges(existing_frames), "box": box}))
        if auto_target and missing_frames:
            commands.append(EditCommand("add", {"track_id": tid, "ranges": contiguous_ranges(missing_frames), "class": self.add_class_combo.currentText(), "box": full_box}))
        if auto_target and not commands:
            commands.append(EditCommand("add", {"track_id": tid, "ranges": ranges, "class": self.add_class_combo.currentText(), "box": full_box}))
        if preview_override is None:
            parts = []
            if auto_target:
                parts.append(
                    tr('Apply box as ID {v0} frames={v1}\nupdate existing rows: {v2} frame(s); add missing rows: {v3} frame(s)', v0=(display_track_id(tid)), v1=(self.edit_scope_text(ranges, all_frames=False)), v2=(len(existing_frames)), v3=(len(missing_frames)))
                )
            if manual_count and manual_xy_keys:
                parts.append(tr('Update {v0} manual point(s): {v1}', v0=(manual_count), v1=(', '.join(manual_xy_keys))))
            preview_box = full_box if full_box is not None else box
            preview_override = "\n".join(parts) + tr('\nbox fields: {v0}', v0=(self.box_text(preview_box)))
        if self.edit_confirmation_required("change_position"):
            if self.ask_confirm_edit(preview_override) != 'apply':
                return False
        if not self.prepare_for_annotation_edit():
            return False
        # Continuous controls staging.  Auto next only controls navigation and
        # must not select a different commit path.
        continuous_batch = bool(self.change_continuous_check.isChecked())
        if continuous_batch:
            self.set_background_progress('position', 'Processing edit...')
            self.processing_label.repaint()
            self.processing_bar.repaint()
        else:
            self.begin_processing()
        try:
            local_before = self.continuous_snapshot(tid, ranges, auto_target) if continuous_batch else None
            old_auto_rows = pd.DataFrame()
            if auto_target and existing_frames:
                old_index = self.session.affected_index(
                    EditCommand(
                        "update_box",
                        {
                            "track_id": int(tid),
                            "ranges": contiguous_ranges(existing_frames),
                            "box": {},
                        },
                    )
                )
                if not old_index.empty:
                    old_auto_rows = self.session.working_df.loc[old_index].copy()
            if continuous_batch and not old_auto_rows.empty:
                changed_existing_frames: set[int] = set()
                for _, old_row in old_auto_rows.iterrows():
                    frame_value = safe_int(old_row.get("frame"), None)
                    if frame_value is None:
                        continue
                    if any(
                        not math.isclose(
                            safe_float(old_row.get(key), math.nan),
                            float(box[key]),
                            rel_tol=0.0,
                            abs_tol=1e-9,
                        )
                        for key in keys
                    ):
                        changed_existing_frames.add(int(frame_value))
                filtered_commands: list[EditCommand] = []
                for command in commands:
                    if command.op != "update_box":
                        filtered_commands.append(command)
                        continue
                    if changed_existing_frames:
                        command.params["ranges"] = contiguous_ranges(
                            changed_existing_frames
                        )
                        filtered_commands.append(command)
                commands = filtered_commands
            old_manual_values: dict[str, list[float]] = {}
            if manual_count and manual_xy_keys and self.manual_bundle is not None:
                for key in manual_xy_keys:
                    source_col = f"{key}_px"
                    values: list[float] = []
                    for track in self.manual_bundle.tracks:
                        mask = self.manual_track_edit_mask(track, ranges)
                        if mask.any() and source_col in track.columns:
                            alignment_offset = (
                                float(self.current_manual_alignment().dx_px)
                                if key == "x"
                                else float(self.current_manual_alignment().dy_px)
                            )
                            values.extend(
                                (
                                    pd.to_numeric(track.loc[mask, source_col], errors="coerce")
                                    + alignment_offset
                                ).dropna().astype(float).tolist()
                            )
                    old_manual_values[key] = values
            changed_manual = 0
            changed_manual_frames: set[int] = set()
            if manual_count and manual_xy_keys:
                if (
                    continuous_batch
                    and not self._continuous_change_manual_snapshot_saved
                ):
                    self.push_manual_undo()
                    self._continuous_change_manual_snapshot_saved = True
                changed_manual = self.apply_manual_update_points(
                    ranges,
                    {key: box[key] for key in manual_xy_keys},
                    record_undo=not continuous_batch,
                    refresh=not continuous_batch,
                    affected_frames_out=changed_manual_frames,
                )
            if continuous_batch:
                for command in commands:
                    if command.op == "update_box" and not old_auto_rows.empty:
                        command_frames = set(
                            self.frames_from_ranges(
                                command.params.get("ranges", []) or []
                            )
                        )
                        old_frames = pd.to_numeric(
                            old_auto_rows.get(
                                "frame",
                                pd.Series(
                                    np.nan,
                                    index=old_auto_rows.index,
                                ),
                            ),
                            errors="coerce",
                        ).round().astype("Int64")
                        stage_index = old_auto_rows.index[
                            old_frames.isin(sorted(command_frames))
                        ]
                        applied = self.session.stage_position_index(
                            stage_index,
                            command.params.get("box", {}),
                            command=command,
                        )
                    else:
                        applied = (
                            self.session.stage_position_command(command)
                            if command.op == "update_box"
                            else self.session.apply_incremental(command)
                        )
                    if not applied:
                        raise RuntimeError(
                            f"Continuous edit cannot stage {command.op}."
                        )
                    capture_picture_refs(command.params, get_video_timeline(self.session.video_path))
                    self._continuous_change_commands.append(command)
                if commands:
                    self._continuous_change_track_id = tid
                    self.session.dirty = True
            else:
                if commands:
                    self.session.add_command(
                        self.combined_change_command(
                            commands,
                            manual_names=set(manual_names),
                            manual_frames=target_frames if changed_manual else set(),
                        )
                    )
            status_parts: list[str] = []
            if commands:
                changed_fields: list[str] = []
                for key in keys:
                    old_values = (
                        pd.to_numeric(old_auto_rows.get(key, pd.Series(dtype=float)), errors="coerce")
                        .dropna()
                        .astype(float)
                        .unique()
                        .tolist()
                    )
                    old_text = "/".join(f"{value:g}" for value in old_values[:3]) if old_values else "-"
                    if len(old_values) > 3:
                        old_text += "/..."
                    changed_fields.append(f"{key}:{old_text}->{float(box[key]):g}")
                if missing_frames and full_box is not None:
                    changed_fields.append(
                        "added "
                        + ranges_to_text(contiguous_ranges(missing_frames))
                        + " xywh=("
                        + ",".join(f"{full_box[key]:g}" for key in ["x", "y", "w", "h"])
                        + ")"
                    )
                status_parts.append(
                    f"box_apply: ID {display_track_id(tid)} frames={self.edit_scope_text(ranges, all_frames=False)} "
                    + "; ".join(changed_fields)
                )
            elif not continuous_batch:
                self.update_selected_info()
                self.show_frame(self.current_frame, update_panels=True)
            if changed_manual:
                manual_fields: list[str] = []
                for key in manual_xy_keys:
                    values = sorted(set(round(float(value), 6) for value in old_manual_values.get(key, [])))
                    old_text = "/".join(f"{value:g}" for value in values[:3]) if values else "-"
                    if len(values) > 3:
                        old_text += "/..."
                    manual_fields.append(f"{key}:{old_text}->{float(box[key]):g}")
                status_parts.append(
                    f"manual position: IDs={', '.join(manual_names) or '-'} "
                    f"frames={self.edit_scope_text(ranges, all_frames=False)} points={changed_manual} "
                    + "; ".join(manual_fields)
                )
            if status_parts:
                if continuous_batch:
                    self._continuous_steps.append(dict(before=local_before,
                        after=self.continuous_snapshot(tid, ranges, auto_target),
                        commands=list(commands), manual=bool(changed_manual), frame=self.current_frame,
                        added_frames=list(missing_frames)))
                    self._continuous_redo_steps.clear()
                    self._continuous_change_manual_changed |= bool(
                        changed_manual
                    )
                    self._continuous_change_manual_names.update(manual_names)
                    self._continuous_change_frames.update(changed_manual_frames)
                    self._continuous_change_messages.append(
                        " | ".join(status_parts)
                    )
                    self.update_continuous_trails(local_before,self._continuous_steps[-1]['after'],manual_frames=changed_manual_frames)
                    self.filter_controller.invalidate()
                    self.update_slider_marks()
                    if not (
                        self.change_next_frame_check.isChecked()
                        and 1 <= self.current_frame + (-1 if self.reverse_play_check.isChecked() else 1) <= self.session.max_frame
                    ):
                        self.refresh_continuous_change_preview()
                elif commands:
                    self._change_added_frames = set(missing_frames)
                    combined = self.combined_change_command(
                        commands,
                        manual_names=set(manual_names),
                        manual_frames=target_frames if changed_manual else set(),
                    )
                    self.after_model_changed(
                        " | ".join(status_parts),
                        command=combined,
                    )
                    self._change_added_revision = self._annotation_revision
                    self.update_slider_marks()
                self.statusBar().showMessage(tr(" | ".join(status_parts)), 8000)
                return True
            self.statusBar().showMessage(tr("No position change: no selected annotation was affected."), 5000)
            return False
        except EditCancelled:
            self.handle_edit_cancelled()
            return False
        except Exception as exc:
            QMessageBox.critical(self, tr("Edit failed"), tr(str(exc)))
            return False
        finally:
            if continuous_batch:
                self.set_background_progress('position')
            else:
                self.end_processing()

    def frames_from_ranges(self, ranges: list[tuple[int, int]]) -> list[int]:
        frames: list[int] = []
        for start, end in ranges:
            a, b = sorted([int(start), int(end)])
            frames.extend(range(max(1, a), min(int(self.session.max_frame), b) + 1))
        return frames

    def change_mode_changed(self, mode: str) -> None:
        if not hasattr(self, "change_xy_check"):
            return
        checks = {
            "xy": self.change_xy_check,
            "wh": self.change_wh_check,
            "xywh": self.change_xywh_check,
            "draw_change": self.change_draw_check,
        }
        changed = checks.get(mode)
        if changed is not None and changed.isChecked():
            for key, widget in checks.items():
                if key != mode:
                    widget.blockSignals(True)
                    widget.setChecked(False)
                    widget.blockSignals(False)
            if self.add_draw_check.isChecked():
                self.add_draw_check.blockSignals(True)
                self.add_draw_check.setChecked(False)
                self.add_draw_check.blockSignals(False)
        self.sync_box_edit_modes()

    def change_mode_combo_changed(self, _index: int = -1) -> None:
        if self.apply_change_btn.isChecked():
            self.set_change_edit_active(True)

    def clear_box_value_fields(self) -> None:
        for widget in (self.x_edit, self.y_edit, self.w_edit, self.h_edit):
            widget.clear()
        self.update_change_preview()

    @staticmethod
    def serialized_edit_command(command: EditCommand) -> dict[str, Any]:
        return {
            "op": str(command.op),
            "params": copy.deepcopy(command.params),
            "created_at": str(command.created_at),
            "note": str(command.note or ""),
        }

    def combined_change_command(
        self,
        commands: list[EditCommand],
        *,
        manual_names: set[str] | None = None,
        manual_frames: set[int] | None = None,
    ) -> EditCommand:
        def collected_ranges(values: Any) -> list[tuple[int,int]]:
            ranges: list[tuple[int,int]] = []

            def visit(value: Any) -> None:
                if isinstance(value, (list, tuple)):
                    if len(value) == 2:
                        start = safe_int(value[0], None)
                        end = safe_int(value[1], None)
                        if start is not None and end is not None:
                            lo, hi = sorted((int(start), int(end)))
                            ranges.append((lo,hi))
                            return
                    for nested in value:
                        visit(nested)
                    return
                if isinstance(value, (set, frozenset)):
                    for nested in value:
                        visit(nested)
                    return
                scalar = safe_int(value, None)
                if scalar is not None:
                    ranges.append((int(scalar),int(scalar)))

            visit(values)
            return ranges

        ranges = collected_ranges(manual_frames or set())
        track_ids: set[int] = set()
        source_uids: set[str] = set()
        for child in commands:
            ranges.extend(collected_ranges(child.params.get("ranges", []) or []))
            for key in ("track_id", "source_track_id"):
                value = safe_int(child.params.get(key), None)
                if value is not None:
                    track_ids.add(int(value))
            uid = str(child.params.get("uid", "") or "").strip()
            if uid:
                source_uids.add(uid)
        combined = EditCommand(
            "change_position",
            {
                "commands": [
                    self.serialized_edit_command(child)
                    for child in commands
                ],
                "ranges": normalize_frame_ranges(ranges),
                "track_ids": sorted(track_ids),
                "source_uids": sorted(source_uids),
                "manual_track_names": sorted(manual_names or set()),
            },
            note="change position",
        )
        return combined

    def refresh_continuous_change_preview(self) -> None:
        """Refresh staged geometry without compiling global snapshots."""
        self.show_frame(self.current_frame,update_panels=False)
        self.update_change_preview()
        self.restore_continuous_draw_preview()
        self.update_slider_marks()

    def restore_continuous_draw_preview(self) -> None:
        """Restore the staged Draw rectangle when revisiting its frame."""
        if not (
            hasattr(self, "change_continuous_check")
            and hasattr(self, "change_draw_check")
            and hasattr(self, "apply_change_btn")
            and
            self.change_continuous_check.isChecked()
            and self.change_draw_check.isChecked()
            and self.apply_change_btn.isChecked()
        ):
            return
        box = self._continuous_draw_preview_by_frame.get(int(self.current_frame))
        if box is None:
            if self._pending_draw_frame == int(self.current_frame):
                return
            self.pending_draw_box = None
            self.pending_draw_context = "change"
            self._pending_draw_frame = None
            self.canvas.set_pending_box(None)
            return
        self.pending_draw_context = "change"
        self.pending_draw_box = dict(box)
        self._pending_draw_frame = int(self.current_frame)
        self.set_box_fields_from_box(box)
        self.canvas.set_pending_box(
            self.pending_draw_box,
            color=QColor(255, 230, 0),
            handles=True,
            resize_mode="xywh",
        )

    def continuous_snapshot(self, track_id, ranges, auto_target):
        # Only touched rows/coordinates are retained, never the full annotation file.
        rows = pd.DataFrame()
        if auto_target:
            index = self.session.affected_index(EditCommand('update_box',
                dict(track_id=track_id, ranges=ranges, box={})))
            index=self.session.linear_edit_index(index)
            rows = self.session.working_df.loc[index].copy()
        manual = []
        if self.manual_bundle is not None:
            for index, track in enumerate(self.manual_bundle.tracks):
                mask = self.manual_track_edit_mask(track, ranges)
                if mask.any():
                    columns = [c for c in ('x_px', 'y_px') if c in track]
                    manual.append((index, track.loc[mask, columns].copy()))
        return dict(rows=rows, manual=manual, dirty=self.session.dirty)

    def undo_continuous_step(self, redo=False):
        self.clear_linear_change_preview()
        source, target = (self._continuous_redo_steps, self._continuous_steps) if redo else (self._continuous_steps, self._continuous_redo_steps)
        if not source:
            return bool(target)
        step = source.pop()
        saved, replaced = (step['after'], step['before']) if redo else (step['before'], step['after'])
        rows, other = saved['rows'], replaced['rows']
        saved_ids = set(rows['_review_uid'].astype(str)) if not rows.empty else set()
        other_ids = set(other['_review_uid'].astype(str)) if not other.empty else set()
        removed = other_ids - saved_ids
        if removed:
            self.session.working_df.drop(index=[self.session.uid_index[u] for u in removed if u in self.session.uid_index], inplace=True)
        additions = []
        for _, row in rows.iterrows():
            uid = str(row['_review_uid'])
            index = self.session.uid_index.get(uid)
            if index is None or uid not in other_ids:
                additions.append(row)
            else:
                self.session.working_df.loc[index, row.index] = row
        if additions:
            self.session.working_df = pd.concat((self.session.working_df, pd.DataFrame(additions)), ignore_index=True)
        if removed or additions:
            self.session.rebuild_indexes()
        for index, values in saved['manual']:
            self.manual_bundle.tracks[index].loc[values.index, values.columns] = values
        if saved['manual']:
            self.refresh_manual_points_for_frames(self._continuous_change_frames)
            self._manual_rows_cache_key = None
        if redo:
            self._continuous_change_commands.extend(step['commands'])
        elif step['commands']:
            del self._continuous_change_commands[-len(step['commands']):]
        target.append(step)
        self._continuous_change_manual_changed = any(item['manual'] for item in self._continuous_steps)
        self.session.dirty = saved['dirty'] if not self._continuous_steps else True
        self.filter_controller.invalidate()
        self._continuous_draw_preview_by_frame.pop(step['frame'], None)
        self._vector_trails_frame_cache_key = None
        self.update_continuous_trails(replaced,saved,manual_frames=self._continuous_change_frames if saved['manual'] else ())
        # Rendering/navigation is deferred; the coordinate journal itself is tiny.
        self.update_slider_marks()
        QTimer.singleShot(0, lambda: self.seek_frame(step['frame'], browse=False))
        self.statusBar().showMessage(tr('Redo position step' if redo else 'Undo position step'), 3000)
        return True

    def finalize_continuous_change(self) -> None:
        commands = list(self._continuous_change_commands)
        manual_changed = bool(self._continuous_change_manual_changed)
        manual_names = set(self._continuous_change_manual_names)
        manual_frames = set(self._continuous_change_frames)
        messages = list(self._continuous_change_messages)
        if not commands and not manual_changed:
            self.clear_linear_change_preview()
            self._continuous_change_track_id = None
            self._continuous_steps.clear()
            self._continuous_redo_steps.clear()
            if self._continuous_change_manual_snapshot_saved and self.manual_undo_stack:
                self.manual_undo_stack.pop()
            self._continuous_change_manual_snapshot_saved = False
            self._continuous_change_manual_names.clear()
            self._continuous_change_frames.clear()
            self._continuous_change_messages.clear()
            self._continuous_draw_preview_by_frame.clear()
            return
        combined = self.combined_change_command(
            commands,
            manual_names=manual_names,
            manual_frames=manual_frames,
        )
        self.begin_processing()
        try:
            if commands:
                self.session.finalize_staged_position_commands(commands)
                self.session.commit_materialized_command(combined)
            self.clear_linear_change_preview()
            self._continuous_change_track_id = None
            self._continuous_steps.clear()
            self._continuous_redo_steps.clear()
            self._continuous_change_commands = []
            self._continuous_change_manual_snapshot_saved = False
            self._continuous_change_manual_changed = False
            self._continuous_change_manual_names.clear()
            self._continuous_change_frames.clear()
            self._continuous_change_messages.clear()
            self._continuous_draw_preview_by_frame.clear()
            message = (
                f"continuous position: {len(messages)} edit(s), "
                f"frames={self.edit_scope_text(combined.params.get('ranges', []), all_frames=False)}"
            )
            if manual_changed and self.manual_bundle is not None:
                # Per-frame staging keeps only the touched point buckets current.
                # Materialize the complete manual data once here, then let the
                # normal model-change path perform one coordinated Match/table/
                # overlay refresh. Calling rebuild_manual_track_views followed by
                # after_model_changed duplicated every expensive refresh.
                self.manual_bundle.tracks = [
                    track.reset_index(drop=True)
                    for track in self.manual_bundle.tracks
                    if not track.empty
                ]
                self.manual_bundle.raw_df = (
                    pd.concat(self.manual_bundle.tracks, ignore_index=True)
                    if self.manual_bundle.tracks
                    else pd.DataFrame()
                )
                self.manual_points_by_frame = manual_points_by_frame(
                    self.manual_bundle.tracks,
                    self.current_manual_alignment(),
                )
                self.invalidate_manual_overlay_caches(
                    refresh=False,
                    schedule=False,
                )
            if commands or manual_changed:
                self.after_model_changed(message, command=combined)
            else:
                self.statusBar().showMessage(tr(message), 8000)
        except EditCancelled:
            self.handle_edit_cancelled()
            return False
        finally:
            self.end_processing()

    def change_continuous_toggled(self, checked: bool) -> None:
        if hasattr(self, "apply_change_btn") and self.apply_change_btn.isChecked():
            self.set_change_edit_active(False)
        self.change_next_frame_check.setEnabled(bool(checked))
        if not checked:
            self.change_next_frame_check.setChecked(False)

    def change_edit_has_input(self) -> bool:
        if self.change_draw_check.isChecked():
            return self.pending_draw_box is not None
        keys = self.active_change_keys()
        return bool(keys and self.change_box_values(keys) is not None)

    def set_change_edit_active(self, active: bool) -> None:
        if not active and self.finalize_continuous_change() is False:
            return False
        mode = str(self.change_mode_combo.currentData() or "xy")
        checks = {
            "xy": self.change_xy_check,
            "wh": self.change_wh_check,
            "xywh": self.change_xywh_check,
            "draw_change": self.change_draw_check,
        }
        for key, widget in checks.items():
            widget.blockSignals(True)
            widget.setChecked(bool(active and key == mode))
            widget.blockSignals(False)
        self.apply_change_btn.blockSignals(True)
        self.apply_change_btn.setChecked(bool(active))
        self.apply_change_btn.setText(tr("Apply" if active else "Change"))
        self.apply_change_btn.blockSignals(False)
        self.sync_box_edit_modes()

    def toggle_change_edit_mode(self, checked: bool = False) -> None:
        if checked:
            self.set_change_edit_active(True)
            return
        self.submit_change_edit("apply")

    def submit_change_edit(self, trigger: str = "enter") -> bool:
        trigger_name = str(trigger or "enter").strip().lower()
        continuous = bool(self.change_continuous_check.isChecked())
        if not self.change_edit_has_input():
            mode = str(self.change_mode_combo.currentText() or "position")
            self.statusBar().showMessage(tr('No position change: {v0} input is incomplete.', v0=(mode)), 5000)
            if trigger_name == "apply" or not continuous:
                self.set_change_edit_active(False)
            return False
        ok = bool(self.command_apply_change())
        if ok and continuous:
            if (
                self.change_next_frame_check.isChecked()
                and trigger_name not in {'apply', 'enter'}
            ):
                self.step_continuous_change_frame()
            if trigger_name in {"apply", "enter"}:
                if self.finalize_continuous_change() is False:
                    self.set_change_edit_active(True)
                    return False
            if trigger_name == "apply":
                self.set_change_edit_active(False)
            else:
                self.set_change_edit_active(True)
        else:
            self.set_change_edit_active(False)
        return ok

    def step_continuous_change_frame(self) -> None:
        """Advance Continuous box editing without rebuilding every sidebar."""
        target = max(
            1,
            min(int(self.current_frame) + (-1 if self.reverse_play_check.isChecked() else 1), int(self.session.max_frame)),
        )
        if target == int(self.current_frame):
            return
        if self.timer.isActive():
            self.timer.stop()
            self.stop_decode_worker()
            self.set_playback_state(PlaybackState.PAUSED)
        if self.native_playback_enabled():
            self.native_set_paused(True)
        self.sync_video_to_frame(target, update_panels=False)
        self.schedule_continuous_change_fields(target)

    def schedule_continuous_change_fields(
        self,
        frame: int,
        *,
        attempts_left: int = 30,
    ) -> None:
        """Refresh only xywh fields after the lightweight frame commit."""
        frame_i = int(frame)
        if int(self.current_frame) != frame_i:
            if (
                attempts_left > 0
                and self.mpv_gl_pending_frame is not None
                and int(self.mpv_gl_pending_frame) == frame_i
            ):
                QTimer.singleShot(
                    20,
                    lambda: self.schedule_continuous_change_fields(
                        frame_i,
                        attempts_left=attempts_left - 1,
                    ),
                )
            return
        row = self.row_for_track_frame(self.active_track_id, frame_i)
        if row is None:
            return
        self.set_box_fields_from_box(
            {
                key: safe_float(row.get(key), 0.0)
                for key in ("x", "y", "w", "h")
            }
        )
        self.update_change_preview()

    def add_draw_mode_changed(self) -> None:
        if self.add_draw_check.isChecked():
            for widget in [self.change_xy_check, self.change_wh_check, self.change_xywh_check, self.change_draw_check]:
                widget.blockSignals(True)
                widget.setChecked(False)
                widget.blockSignals(False)
        self.sync_box_edit_modes()

    def sync_box_edit_modes(self) -> None:
        change_enabled = any(widget.isChecked() for widget in [self.change_xy_check, self.change_wh_check, self.change_xywh_check, self.change_draw_check])
        draw_context = None
        if self.change_draw_check.isChecked():
            draw_context = "change"
        elif self.add_draw_check.isChecked():
            draw_context = "add"
        if self.pending_draw_context != draw_context:
            self.clear_pending_draw()
        self.pending_draw_context = draw_context
        self.canvas.set_draw_mode(draw_context is not None)
        self.apply_change_btn.setEnabled(True)
        self.add_apply_btn.setEnabled(self.add_draw_check.isChecked())
        if change_enabled:
            self.update_change_preview()
        elif self.pending_draw_context is None:
            self.canvas.set_pending_box(None)
        self.canvas.setCursor(Qt.CursorShape.CrossCursor if change_enabled or self.add_draw_check.isChecked() else Qt.CursorShape.ArrowCursor)

    def exit_box_range_select(self) -> None:
        self._box_select_scope = None
        if hasattr(self, "choose_range_btn"):
            self.choose_range_btn.blockSignals(True)
            self.choose_range_btn.setChecked(False)
            self.choose_range_btn.blockSignals(False)
        if self.pending_draw_context == "select_range":
            self.pending_draw_context = None
        self.canvas.set_draw_mode(False)
        self.canvas.setCursor(Qt.CursorShape.ArrowCursor)

    def start_box_range_select(self, *_args) -> None:
        if self.pending_draw_context == "select_range" and not self.choose_range_btn.isChecked():
            self.exit_box_range_select()
            self.statusBar().showMessage(tr("Range selection canceled."))
            return
        self.choose_range_btn.setChecked(True)
        if self.set_change_edit_active(False) is False:
            self.choose_range_btn.setChecked(False)
            return
        for widget in [self.change_xy_check, self.change_wh_check, self.change_xywh_check, self.change_draw_check, self.add_draw_check]:
            widget.blockSignals(True)
            widget.setChecked(False)
            widget.blockSignals(False)
        self.clear_pending_draw()
        ids = self.selected_or_field_ids() or set(self.selected_track_ids)
        names = set(self.manual_selection_names_for_edit())
        restricted = not self.all_ids_check.isChecked() and bool(ids or names)
        frames = None
        if self.choose_range_over_time_check.isChecked() and not self.all_frames_check.isChecked():
            try:
                parsed = parse_frame_ranges(self.range_edit.text(), min_frame=1, max_frame=self.session.max_frame,
                    default_start=self.current_frame, default_end=self.current_frame)
            except ValueError as exc:
                QMessageBox.warning(self, tr('Invalid range'), tr(str(exc)))
                self.exit_box_range_select()
                return
            if any(a != b for a,b in parsed):
                frames = parsed
        self._box_select_scope = dict(ids=ids if restricted else None,
                                     names=names if restricted else None, frames=frames)
        self.pending_draw_context = "select_range"
        self.canvas.set_draw_mode(True)
        self.canvas.setCursor(Qt.CursorShape.CrossCursor)
        mode = str(self.choose_range_mode_combo.currentText())
        scope = (ranges_to_text(frames) if frames else 'all frames') if self.choose_range_over_time_check.isChecked() else 'the current frame'
        if restricted:
            scope += '; targets=' + ', '.join([self.format_id_set(ids), *sorted(names)]).strip(', ')
        self.statusBar().showMessage(tr('Draw a selection rectangle; mode={v0}, scope={v1}.', v0=(mode), v1=(scope)))

    def select_boxes_in_video_rect(self, box: dict[str, Any]) -> None:
        from ui.preview_editing import editor
        accumulate = self.choose_range_add_check.isChecked()
        subtract = accumulate and bool(box.get('shift'))
        if (preview := editor(self)) is not None:
            preview.select_rectangle(box, subtract=subtract)
            return
        self.release_binding_table_field_source()
        self.release_id_input_user_ownership()
        previous_scope = self.local_box_selection_scope()
        previous_ranges = list(previous_scope['ranges']) if previous_scope else []
        x = safe_float(box.get("x"), math.nan)
        y = safe_float(box.get("y"), math.nan)
        w = safe_float(box.get("w"), math.nan)
        h = safe_float(box.get("h"), math.nan)
        if not all(math.isfinite(v) for v in [x, y, w, h]) or w <= 0 or h <= 0:
            self.statusBar().showMessage(tr('Selection failed: draw a rectangle with a nonzero width and height. Selection unchanged.'), 5000)
            return
        left = float(x) - float(w) / 2.0
        right = float(x) + float(w) / 2.0
        top = float(y) - float(h) / 2.0
        bottom = float(y) + float(h) / 2.0
        over_time = bool(self.choose_range_over_time_check.isChecked())
        mode = str(self.choose_range_mode_combo.currentData() or "contained")
        if over_time:
            rows = self.session.working_df
            rows = rows[bool_keep_mask(rows)]
            if "_review_keep" in rows.columns:
                rows = rows[rows["_review_keep"].fillna(False).astype(bool)]
        else:
            rows = self.session.frame_rows(self.current_frame, drawable_only=True)
        scope = getattr(self, '_box_select_scope', None) or {}
        if over_time and scope.get('ids') is not None:
            rows = rows[pd.to_numeric(rows['track_id'], errors='coerce').isin(scope['ids'])]
        if over_time and scope.get('frames'):
            mask = pd.Series(False, index=rows.index)
            values = pd.to_numeric(rows['frame'], errors='coerce')
            for a,b in scope['frames']:
                mask |= values.between(a,b)
            rows = rows[mask]
        new_tids: set[int] = set()
        new_uids: set[str] = set()
        new_manual_keys: set[tuple[str, int | None, int | None]] = set()
        active_tid: int | None = None
        active_uid: str | None = None
        active_manual_key: tuple[str, int | None, int | None] | None = None
        if not rows.empty:
            numeric = rows.reindex(columns=['x','y','w','h']).apply(pd.to_numeric, errors='coerce')
            rx,ry,rw,rh = (numeric[key] for key in ('x','y','w','h'))
            if mode == 'center':
                matched = rx.between(left,right) & ry.between(top,bottom)
            elif mode == 'contained':
                matched = (rx-rw/2).ge(left) & (rx+rw/2).le(right) & (ry-rh/2).ge(top) & (ry+rh/2).le(bottom)
            else:
                matched = (rx+rw/2).ge(left) & (rx-rw/2).le(right) & (ry+rh/2).ge(top) & (ry-rh/2).le(bottom)
            rows = rows[matched & np.isfinite(numeric).all(axis=1)]
            tids = pd.to_numeric(rows['track_id'],errors='coerce')
            uids = rows.get('_review_uid',pd.Series('',index=rows.index)).astype(str)
            valid = np.isfinite(tids) & uids.ne('')
            rows = rows[valid]
            new_tids = set(tids[valid].astype(int))
            new_uids = set(uids[valid])
            if not rows.empty:
                active_tid = int(tids[valid].iloc[-1])
                active_uid = str(uids[valid].iloc[-1])
        manual_points = (
            [point for frame_points in self.manual_points_by_frame.values() for point in frame_points]
            if over_time
            else self.manual_points_by_frame.get(int(self.current_frame), [])
        )
        new_manual_names: set[str] = set()
        for point in manual_points:
            if over_time:
                name = str(point.get('name', point.get('manual_track_name', ''))).strip()
                frame = safe_int(point.get('frame'), None)
                if scope.get('names') is not None and name not in scope['names']:
                    continue
                if scope.get('frames') and (frame is None or not any(a <= frame <= b for a,b in scope['frames'])):
                    continue
            px = safe_float(point.get("x"), math.nan)
            py = safe_float(point.get("y"), math.nan)
            if math.isfinite(px) and math.isfinite(py) and left <= px <= right and top <= py <= bottom:
                active_manual_key = self.manual_point_key(point)
                new_manual_keys.add(active_manual_key)
                name = str(point.get("name", point.get("manual_track_name", ""))).strip()
                if name:
                    new_manual_names.add(name)
        local_range = over_time and not self.all_frames_check.isChecked()
        if subtract:
            self.subtract_box_selection(new_tids, new_uids, new_manual_keys, local_range, previous_scope)
            return
        if not new_tids and not new_manual_keys:
            self.statusBar().showMessage(tr('No matching boxes or points in this region. Selection unchanged.'), 5000)
            return
        if not accumulate:
            self.selected_track_ids = set()
            self.selected_uids = set()
            self.selected_manual_keys = set()
            self.selected_manual_whole_track_names = set()
        self.selected_track_ids.update(new_tids)
        self.selected_uids.update(new_uids)
        self.selected_manual_keys.update(new_manual_keys)
        if over_time and self.all_frames_check.isChecked():
            self.selected_manual_whole_track_names.update(new_manual_names)
        if active_tid is not None:
            self.active_track_id = active_tid
            self.active_uid = active_uid
        elif new_manual_keys:
            first_key = active_manual_key or sorted(new_manual_keys, key=lambda item: (str(item[0]), -1 if item[1] is None else int(item[1]), -1 if item[2] is None else int(item[2])))[0]
            self.active_manual_track_name = first_key[0] or None
            self.active_manual_frame = first_key[1] or self.current_frame
        elif not self.selected_track_ids:
            self.active_track_id = None
            self.active_uid = None
        if local_range:
            frames = set(pd.to_numeric(rows.get('frame',pd.Series(dtype=float)),errors='coerce').dropna().astype(int))
            frames.update(int(key[1]) for key in new_manual_keys if key[1] is not None)
            ranges = contiguous_ranges(frames)
            self.set_local_box_selection(normalize_frame_ranges(ranges + previous_ranges) if accumulate else ranges)
        elif self.selected_track_ids:
            self.selection_indicator_prefer_manual = False
            self.sync_range_after_id_selection(preserve_all_frames=True)
        elif self.selected_manual_keys:
            self.selection_indicator_prefer_manual = True
            self.set_selection_id_edit_text()
            self.set_range_to_selected_manual(preserve_all_frames=True)
        else:
            self.selection_indicator_prefer_manual = False
            self.sync_range_after_id_selection(preserve_all_frames=True)
        self.update_id_color_button()
        self.update_slider_marks()
        indicator_target = self.selection_indicator_target_for_uid(active_uid) if active_uid else None
        if indicator_target is None and active_manual_key is not None:
            indicator_target = self.selection_indicator_target_for_manual_key(active_manual_key)
        self.request_selection_indicator(self.current_frame, target=indicator_target)
        self.show_frame(self.current_frame, update_panels=True)
        manual_count_text = f"{len(new_manual_names)} manual ID(s)" if over_time else f"{len(new_manual_keys)} manual point(s)"
        self.statusBar().showMessage(tr('Range selected {v0} auto ID(s), {v1}.', v0=(len(new_tids)), v1=(manual_count_text)))

    def set_local_box_selection(self, ranges):
        self._box_selected_ranges = ranges
        self.sync_tracking_selection()
        self.set_selection_id_edit_text()
        self._range_guard = True
        self.range_edit.setText(ranges_to_text(ranges))
        self.range_edit.setModified(False)
        self._range_guard = False
        self._local_box_selection = dict(revision=self.session.navigation_revision, ids=set(self.selected_track_ids),
            text=self.range_edit.text(), ranges=list(ranges), uids=set(self.selected_uids),
            over_time=True, manual_keys=frozenset(self.selected_manual_keys))

    def subtract_box_selection(self, ids, uids, manual_keys, local_range, previous_scope):
        frames = set()
        if local_range:
            index_by_uid = self.session.uid_index
            if previous_scope:
                selected_uids = previous_scope['uids']
            elif self.selected_track_ids and (ranges := self.explicit_multi_frame_ranges()):
                index = self.session.affected_index(EditCommand('delete', dict(
                    track_ids=self.selected_track_ids, ranges=ranges)))
                selected_uids = self.session._uids_at(index)
            else:
                selected_uids = self.selected_uids
            removed = bool(selected_uids & uids)
            remaining_uids = {uid for uid in selected_uids - uids if uid in index_by_uid}
            indexes = [index_by_uid[uid] for uid in remaining_uids]
            remaining_ids = set()
            if indexes:
                rows = self.session.working_df.loc[indexes, ['frame', 'track_id']]
                remaining_ids = set(rows['track_id'].astype(int))
                frames = set(rows['frame'].astype(int))
        else:
            removed = bool(self.selected_track_ids & ids)
            remaining_ids = self.selected_track_ids - ids
        removed_names = {key[0] for key in manual_keys}
        if self.all_frames_check.isChecked():
            manual_keys = {key for key in self.selected_manual_keys if key[0] in removed_names}
        removed_manual = self.selected_manual_keys & manual_keys
        if not (removed or removed_manual):
            self.statusBar().showMessage(tr('No selected boxes or points in this region. Selection unchanged.'), 5000)
            return
        self.selected_track_ids = remaining_ids
        self.selected_uids = remaining_uids if local_range else self.selected_uids_for_frame(self.current_frame)
        self.selected_manual_keys.difference_update(removed_manual)
        self.selected_manual_whole_track_names.difference_update(key[0] for key in removed_manual)
        if self.active_track_id not in remaining_ids:
            self.active_track_id = min(remaining_ids, default=None)
        if self.active_uid not in self.selected_uids:
            self.active_uid = None
        if not any(key[0] == self.active_manual_track_name and key[1] == self.active_manual_frame
                   for key in self.selected_manual_keys):
            active = min(self.selected_manual_keys, key=lambda key: (key[0], abs((key[1] or 0)-self.current_frame)),
                         default=(None, None, None))
            self.active_manual_track_name, self.active_manual_frame = active[:2]
        self.selection_indicator_prefer_manual = bool(self.selected_manual_keys and not remaining_ids)
        if local_range:
            frames.update(self.selected_manual_frames())
            self.set_local_box_selection(contiguous_ranges(frames))
        else:
            self._local_box_selection = None
            self.sync_range_after_id_selection(preserve_all_frames=True)
            if self.selection_indicator_prefer_manual:
                self.set_range_to_selected_manual(preserve_all_frames=True)
            elif not remaining_ids:
                self.range_edit.clear()
        self.clear_selection_indicator()
        self.update_id_color_button()
        self.update_slider_marks()
        self.show_frame(self.current_frame, update_panels=True)
        self.statusBar().showMessage(tr('Selection reduced.'), 5000)

    def command_apply_change(self) -> bool:
        keys = ["x", "y", "w", "h"] if self.change_draw_check.isChecked() else self.active_change_keys()
        if not keys:
            self.statusBar().showMessage(tr("No position change: no edit mode is active."), 5000)
            return False
        preview = None
        row = self.current_active_row()
        if self.change_draw_check.isChecked():
            if self.pending_draw_box is None:
                self.statusBar().showMessage(tr("No position change: draw a replacement box first."), 5000)
                return False
            if row is not None:
                old_box = {key: safe_float(row.get(key), math.nan) for key in ["x", "y", "w", "h"]}
                tid = safe_int(row.get("track_id"), self.selected_or_field_id())
                preview = (
                    tr('Update ID {v0} frames={v1}\nold box: {v2}\nnew box: {v3}', v0=(display_track_id(tid)), v1=(int(self.current_frame)), v2=(self.box_text(old_box)), v3=(self.box_text(self.pending_draw_box)))
                )
            drawn_box = dict(self.pending_draw_box)
        else:
            drawn_box = None
        preview_frame = int(self.current_frame)
        continuous_draw = bool(
            self.change_draw_check.isChecked()
            and self.change_continuous_check.isChecked()
            and drawn_box is not None
        )
        previous_draw_preview = self._continuous_draw_preview_by_frame.get(
            preview_frame
        )
        if continuous_draw:
            # Register the rectangle before command_update_box refreshes the
            # local preview. This keeps Draw and numeric XYWH staging identical.
            self._continuous_draw_preview_by_frame[preview_frame] = dict(
                drawn_box
            )
        ok = self.command_update_box(keys, preview_override=preview)
        if not ok and continuous_draw:
            if previous_draw_preview is None:
                self._continuous_draw_preview_by_frame.pop(preview_frame, None)
            else:
                self._continuous_draw_preview_by_frame[preview_frame] = dict(
                    previous_draw_preview
                )
        if ok and self.change_draw_check.isChecked():
            self.clear_pending_draw()
            self.sync_box_edit_modes()
            if self.change_continuous_check.isChecked():
                self.restore_continuous_draw_preview()
        return bool(ok)

    def command_set_window(self, *, start: int | None, end: int | None) -> None:
        self.confirm_and_apply(EditCommand("set_window", {"start_frame": start, "end_frame": end}))
        self.update_point_buttons()

    def apply_point_scale(self) -> None:
        if self.scale_edit_active:
            self.apply_scale_edit()
        else:
            self.begin_scale_edit()

    def handle_drawn_box(self, box: dict) -> None:
        lab = getattr(getattr(self, 'detection_ui', None), 'lab', None)
        if lab is not None and lab.active():
            if self.pending_draw_context == 'select_range':
                self.select_boxes_in_video_rect(box)
                if not self.choose_range_add_check.isChecked():
                    self.exit_box_range_select()
                return
            self.pending_draw_box = {key: float(box[key]) for key in ('x','y','w','h')}
            self._pending_draw_frame = int(self.current_frame)
            self.set_box_fields_from_box(box)
            self.canvas.set_pending_box(self.pending_draw_box, color=QColor(255,230,0), handles=True, resize_mode='xywh')
            return
        context = self.pending_draw_context or "change"
        if context == 'tracking_background':
            self.set_tracking_background(box)
            return
        if context == "select_range":
            self.select_boxes_in_video_rect(box)
            if not self.choose_range_add_check.isChecked():
                self.exit_box_range_select()
            else:
                self.pending_draw_context = "select_range"
                self.canvas.set_draw_mode(True)
                self.canvas.setCursor(Qt.CursorShape.CrossCursor)
            return
        self.pending_draw_context = context
        self.pending_draw_box = {key: float(safe_float(box.get(key), 0.0)) for key in ["x", "y", "w", "h"]}
        self._pending_draw_frame = int(self.current_frame)
        self.set_box_fields_from_box(box)
        color = QColor(255, 230, 0)
        self.canvas.set_pending_box(self.pending_draw_box, color=color, handles=(context == "change"), resize_mode="xywh")
        if context == 'change':self.queue_linear_change_preview(self.pending_draw_box)
        self.statusBar().showMessage(tr("Drawn box captured. Press Apply to confirm."))

    def start_set_hive(self) -> None:
        self.setting_identity_point = None
        self.captor_point_btn.setChecked(False)
        self.victim_point_btn.setChecked(False)
        self._hive_point_draft = self.hive_point_in_reference() or (None, None)
        self._hive_reference_frame_draft = self.hive_reference_frame()
        self._hive_preview_cursor = None
        self._hive_preview_fixed = False
        self.setting_hive = True
        self.canvas.allow_outside_click = True
        self.refresh_hive_axis_preview()
        self.statusBar().showMessage(help_message('points.hive_pick'))

    def center_view_on_video_point(self, x: float, y: float) -> None:
        if not math.isfinite(float(x)) or not math.isfinite(float(y)):
            return
        target = self.canvas.video_to_widget_float(*self.canvas.source_to_display_float(float(x), float(y)))
        center = self.canvas.rect().center()
        self.canvas.pan += QPoint(int(center.x() - target.x()), int(center.y() - target.y()))
        self.canvas.viewChanged.emit()
        self.canvas.update()
        self.statusBar().showMessage(tr('Centered view on x={v0:.1f}, y={v1:.1f}.', v0=(float(x)), v1=(float(y))))

    def handle_named_point(self, point: str) -> None:
        if self.set_point_check.isChecked():
            if point == "start":
                params = {'start_frame': self.current_frame}
                self.confirm_point_edit(EditCommand('set_window', params),
                    EditCommand('set_window', dict(params, start_frame=None), note='Clear Start'))
            elif point == "end":
                params = {'end_frame': self.current_frame}
                self.confirm_point_edit(EditCommand('set_window', params),
                    EditCommand('set_window', dict(params, end_frame=None), note='Clear End'))
            elif point == "capture":
                if self.confirm_point_edit(EditCommand('set_capture', {'capture_frame': self.current_frame}),
                        EditCommand('set_capture', {'capture_frame': None}, note='Clear Capture')):
                    self.set_manual_metadata_controls({**self.manual_metadata, 'capture_frame': self.session.working_capture_frame})
            self.update_point_buttons()
            return
        if point == "start":
            target = self.session.working_analysis_start_frame
        elif point == "end":
            target = self.session.effective_analysis_end()
        else:
            target = self.session.working_capture_frame
        if target is None:
            QMessageBox.information(self, tr("Point not set"), tr('{v0} is not set.', v0=(point)))
            return
        self.sync_video_to_frame(int(target), update_panels=True)

    def handle_hive_button(self) -> None:
        if self.setting_hive:
            self.setting_hive = False
            self.canvas.allow_outside_click = False
            self.hive_btn.setChecked(False)
            self.refresh_hive_axis_preview()
            draft = getattr(self, '_hive_point_draft', None)
            x, y = draft if draft is not None else (None, None)
            frame = getattr(self, '_hive_reference_frame_draft', self.current_frame)
            if ((x, y, frame) == (self.session.working_hive_x_px, self.session.working_hive_y_px, self.hive_reference_frame())
                    and not self.session.working_info_points.get('axis_origin')):
                self.update_point_buttons()
                return
            if self.confirm_and_apply(EditCommand('set_hive', {'x': x, 'y': y, 'frame': frame}, note='Set Hive'), confirm=False):
                self.axis_origin_x_px, self.axis_origin_y_px = x, y
                self.axis_origin_reference_frame = frame
            self.update_point_buttons()
            return
        if not self.set_point_check.isChecked():
            hx = safe_float(self.session.working_hive_x_px, math.nan)
            hy = safe_float(self.session.working_hive_y_px, math.nan)
            self.hive_btn.setChecked(False)
            if not (math.isfinite(hx) and math.isfinite(hy)):
                QMessageBox.information(self, tr("Hive not set"), tr("Hive point is not set yet. Enable Set point, then click Hive and choose a point."))
                return
            mapped = self.camera_canvas_transform_point(
                self.camera_reference_matrix(self.hive_reference_frame(), expanded=False), hx, hy)
            if mapped is not None:
                self.center_view_on_video_point(*mapped)
            return
        self.hive_selected = True
        self.clear_selection()
        self.hive_btn.setChecked(True)
        self.update_selected_info()
        self.start_set_hive()
