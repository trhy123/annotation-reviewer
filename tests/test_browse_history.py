import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QTableWidgetItem
import pandas as pd

from ui.browse_history import BrowseEntry, BrowseStack
from media.mpv import PlaybackState
from test_annotation_store import rows
import test_settings_roundtrip as window_support


class BrowseStackTests(unittest.TestCase):
    def test_back_forward_and_branch(self):
        stack = BrowseStack()
        a, b, c, d = (BrowseEntry(f) for f in (1, 10, 20, 30))
        stack.record(a, b)
        stack.record(b, c)
        self.assertEqual(stack.move(-1, c), b)
        self.assertEqual(stack.move(1, b), c)
        stack.move(-1, c)
        stack.record(b, d)
        self.assertIsNone(stack.move(1, d))
        self.assertEqual([e.frame for e in stack.entries], [1, 10, 30])

    def test_step_coalescing_duplicates_and_bound(self):
        stack = BrowseStack()
        for frame in range(1, 5):
            stack.record(BrowseEntry(frame), BrowseEntry(frame+1), step=True, now=frame*.1)
        self.assertEqual([e.frame for e in stack.entries], [1, 5])
        stack.record(BrowseEntry(5), BrowseEntry(6), step=True, now=2.)
        self.assertEqual([e.frame for e in stack.entries], [1, 5, 6])
        stack.record(BrowseEntry(6), BrowseEntry(6))
        self.assertEqual(len(stack.entries), 3)
        for frame in range(6, 610):
            stack.record(BrowseEntry(frame), BrowseEntry(frame+1))
        self.assertEqual(len(stack.entries), 500)


class BrowseWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.context = window_support.SettingsRoundtripTests.window(self, Path(self.temp.name)/'settings.ini')
        self.window = self.context.__enter__()
        self.addCleanup(self.context.__exit__, None, None, None)
        self.window.session.base_df = rows()
        self.window.session.working_df = rows()
        self.window.session.rebuild_indexes()
        self.window.session.total_frames = 100
        self.window.refresh_bounds()

    def test_seek_scrub_and_auto_frame_exclusion(self):
        window, history = self.window, self.window.browse_history
        window.seek_frame(10)
        window.begin_timeline_seek()
        window.seek_frame(12)
        window.seek_frame(20)
        window.commit_timeline_seek(30)
        self.assertEqual([e.frame for e in history.positions.entries], [1, 10, 30])
        window.show_frame(35)
        window.seek_frame(36, browse=False)
        self.assertEqual([e.frame for e in history.positions.entries], [1, 10, 30])
        history.browse(-1)
        self.assertEqual(window.current_frame, 30)
        history.browse(-1)
        self.assertEqual(window.current_frame, 10)

    def test_timeline_band_click_records_once_and_blank_click_records_nothing(self):
        slider = self.window.slider
        slider.resize(1020, 52)
        slider.set_marks(id_ranges=[], analysis_start=None, analysis_end=None,
                         capture_frame=None, target_ranges=[(20, 40)])
        def event(kind, frame, y):
            point = QPointF(slider.x_for_frame(frame), y)
            QApplication.sendEvent(slider, QMouseEvent(kind, point, point, Qt.MouseButton.LeftButton,
                Qt.MouseButton.LeftButton if kind == QEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier))
        event(QEvent.Type.MouseButtonPress, 30, 36)
        event(QEvent.Type.MouseButtonRelease, 90, 36)
        self.assertEqual(self.window.current_frame, 30)
        self.assertEqual([e.frame for e in self.window.browse_history.positions.entries], [1, 30])
        event(QEvent.Type.MouseButtonPress, 80, 36)
        event(QEvent.Type.MouseButtonRelease, 90, 5)
        self.assertEqual(self.window.current_frame, 30)
        self.assertEqual([e.frame for e in self.window.browse_history.positions.entries], [1, 30])

    def test_timeline_upper_drag_records_only_origin_and_final_frame(self):
        slider = self.window.slider
        slider.resize(1020, 52)
        for kind, frame, y in [(QEvent.Type.MouseButtonPress, 10, 5),
                               (QEvent.Type.MouseMove, 20, 40),
                               (QEvent.Type.MouseButtonRelease, 30, 50)]:
            point = QPointF(slider.x_for_frame(frame), y)
            QApplication.sendEvent(slider, QMouseEvent(kind, point, point,
                Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else Qt.MouseButton.LeftButton,
                Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else Qt.MouseButton.LeftButton,
                Qt.KeyboardModifier.NoModifier))
        self.assertEqual(self.window.current_frame, 30)
        self.assertEqual([e.frame for e in self.window.browse_history.positions.entries], [1, 30])

    def test_lower_mark_uses_native_exact_seek_and_keeps_playing_intent(self):
        window, slider = self.window, self.window.slider
        slider.resize(1020, 52)
        slider.set_marks(id_ranges=[], analysis_start=None, analysis_end=None,
                         capture_frame=None, target_ranges=[(20, 40)])
        window.mpv_available = True
        window.set_playback_state(PlaybackState.PLAYING)
        def begin_exact(frame, **kwargs):
            window.exact_paused_pending_frame = frame
            window.exact_paused_return_state = kwargs['return_state']
            window.set_playback_state(PlaybackState.SEEKING)
        with patch.object(window, 'mpv_gl_playback_enabled', return_value=True), \
             patch.object(window, 'request_exact_paused_frame', side_effect=begin_exact) as exact, \
             patch.object(window, 'native_set_paused'):
            for kind, frame in [(QEvent.Type.MouseButtonPress, 30), (QEvent.Type.MouseButtonRelease, 90)]:
                point = QPointF(slider.x_for_frame(frame), 36)
                QApplication.sendEvent(slider, QMouseEvent(kind, point, point, Qt.MouseButton.LeftButton,
                    Qt.MouseButton.LeftButton if kind == QEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier))
        self.assertEqual(exact.call_args.args[0], 30)
        exact.assert_called_once()
        self.assertEqual(window.exact_paused_return_state, PlaybackState.PLAYING)
        self.assertEqual([e.frame for e in window.browse_history.positions.entries], [1, 30])

    def test_canvas_clicks_restore_previous_and_next_selection(self):
        window, history = self.window, self.window.browse_history
        window.session.working_df.loc[2, 'track_id'] = 2
        window.session.rebuild_indexes()
        with patch.object(window, 'require_video_index', return_value=True):
            window.seek_frame(1)
            window.handle_canvas_click(11, 20, False, False)
            self.assertEqual(window.active_track_id, 1)
            window.seek_frame(2)
            # Displaying another frame follows ID 1 without selecting another box.
            self.assertEqual(window.current_active_row()['_review_uid'], 'orig:2')
            window.seek_frame(3)
            window.handle_canvas_click(13, 20, False, False)
            self.assertEqual(window.active_track_id, 2)
        history.browse(-1, selection=True)
        self.assertEqual((window.current_frame, window.active_track_id), (1, 1))
        history.browse(1, selection=True)
        self.assertEqual((window.current_frame, window.active_track_id), (3, 2))
        self.assertFalse(window.session.commands)

    def test_selection_restore_and_deleted_uid(self):
        window, history = self.window, self.window.browse_history
        window.select_uid('orig:1')
        window.select_uid('orig:3')
        self.assertEqual(len(history.selections.entries), 3)
        history.browse(-1, selection=True)
        self.assertEqual(window.current_frame, 1)
        self.assertEqual(window.active_uid, 'orig:1')
        history.browse(1, selection=True)
        self.assertEqual(window.current_frame, 3)
        self.assertEqual(window.active_uid, 'orig:3')
        window.session.working_df = window.session.working_df.iloc[1:].copy()
        window.session.rebuild_indexes()
        history.browse(-1, selection=True)
        self.assertNotIn('orig:1', window.selected_uids)
        self.assertEqual(len(window.session.working_df), 2)

    def test_selection_browse_refreshes_only_visible_sidebar_once(self):
        window, history = self.window, self.window.browse_history
        window.select_uid('orig:1')
        window.select_uid('orig:3')
        with patch.object(window, 'update_frame_table', wraps=window.update_frame_table) as frames, \
             patch.object(window, 'update_track_table') as tracks, \
             patch.object(window, 'update_manual_tables') as summaries, \
             patch.object(window, 'sync_range_after_id_selection', wraps=window.sync_range_after_id_selection) as sync:
            history.browse(-1, selection=True)
        frames.assert_called_once()
        tracks.assert_not_called()
        summaries.assert_not_called()
        sync.assert_called_once()
        self.assertEqual(window.active_uid, 'orig:1')
        self.assertTrue(window.track_table_dirty)
        window.tabs.setCurrentWidget(window.track_table_widget)
        with patch.object(window, 'update_track_table', wraps=window.update_track_table) as tracks:
            history.browse(1, selection=True)
        tracks.assert_called_once()
        selected = window.track_table.selectionModel().selectedRows()
        self.assertEqual(len(selected), 1)
        self.assertEqual(window.track_table.item(selected[0].row(), 0).data(Qt.ItemDataRole.UserRole), 'orig:3')

    def test_auto_only_restore_does_not_scan_manual_points(self):
        window, history = self.window, self.window.browse_history
        window.select_uid('orig:1')
        entry = history.capture(selection=True)
        with patch.object(window, 'manual_track_rows', side_effect=AssertionError('Unrelated manual scan')):
            history.restore_selection(entry)
        self.assertEqual(window.selected_uids, {'orig:1'})

    def test_manual_restore_filters_missing_points_and_updates_summary_selection(self):
        window, history = self.window, self.window.browse_history
        points = pd.DataFrame([dict(manual_track_name=name, manual_frame_aligned=frame, point_order=order)
                               for name, frame, order in [('A', 1, 0), ('A', 3, 1), ('B', 2, 0)]])
        table = window.manual_summary_table
        table.setRowCount(2)
        table.setColumnCount(1)
        for row, name in enumerate(('A', 'B')):
            item = QTableWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, name)
            table.setItem(row, 0, item)
        entry = BrowseEntry(2, (frozenset(), frozenset(), frozenset({'A', 'missing'}),
                               frozenset({('B', 2, 0), ('B', 9, 9)}), None, None, 'B', 2, True, False))
        with patch.object(window, 'manual_track_rows', return_value=points):
            history.restore_selection(entry)
        self.assertEqual(window.selected_manual_whole_track_names, {'A'})
        self.assertEqual(window.selected_manual_keys, {('A', 1, 0), ('A', 3, 1), ('B', 2, 0)})
        self.assertEqual(window.active_manual_track_name, 'B')
        self.assertEqual({row.row() for row in table.selectionModel().selectedRows()}, {0, 1})

    def test_frame_tips_follow_signal_blocked_navigation_and_frame_bounds(self):
        window = self.window
        self.assertIn('100', window.frame_count_label.toolTip())
        window.set_navigation_widgets_to_frame(37)
        self.assertEqual(window.frame_spin.toolTip(), '37')
        window.show_frame(42)
        self.assertEqual(window.frame_spin.toolTip(), '42')
        window.frame_spin.setText('43')
        self.assertEqual(window.frame_spin.toolTip(), '43')
        window.session.video_frame_count_verified = True
        window.session.total_frames = 2
        window.refresh_bounds()
        self.assertIn('annotation file contains frame 3', window.frame_count_label.toolTip())
        self.assertIn('2 decoded pictures', window.frame_count_label.toolTip())

    def test_keyboard_backspace_edit_guard_and_mouse_side_buttons(self):
        window, history = self.window, self.window.browse_history
        window.seek_frame(10)
        window.seek_frame(20)
        window.show()
        window.canvas.setFocus()
        self.app.processEvents()
        QTest.keyClick(window.canvas, Qt.Key.Key_Backspace)
        self.assertEqual(window.current_frame, 10)
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(10, 10), QPointF(10, 10),
                            Qt.MouseButton.ForwardButton, Qt.MouseButton.ForwardButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(window.canvas, event)
        self.assertEqual(window.current_frame, 20)
        window.id_edit.setText('123')
        window.id_edit.setFocus()
        window.id_edit.setCursorPosition(3)
        QTest.keyClick(window.id_edit, Qt.Key.Key_Backspace)
        self.assertEqual(window.id_edit.text(), '12')
        self.assertEqual(window.current_frame, 20)
        QTest.keyClick(window.id_edit, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        self.assertEqual(window.current_frame,10)

    def test_alt_browses_positions_shift_steps_five_seconds(self):
        w=self.window
        w.show();w.canvas.setFocus();self.app.processEvents()
        with patch.object(w.browse_history,'browse') as browse,patch.object(w,'step_frame') as step:
            QTest.keyClick(w.canvas,Qt.Key.Key_Right,Qt.AltModifier)
            QTest.keyClick(w.canvas,Qt.Key.Key_Left,Qt.AltModifier)
            self.assertEqual([call.args[0] for call in browse.call_args_list],[1,-1])
            step.assert_not_called()
            QTest.keyClick(w.canvas,Qt.Key.Key_Right,Qt.ShiftModifier)
            QTest.keyClick(w.canvas,Qt.Key.Key_Left,Qt.ShiftModifier)
        self.assertEqual([call.args[0] for call in step.call_args_list],[round(w.session.fps*5),-round(w.session.fps*5)])

    def test_keyword_navigation_and_deleted_rows_are_not_reselected(self):
        window = self.window
        window.seek_frame(frame=10)
        window.step_frame(delta=1)
        self.assertEqual(window.current_frame, 11)
        window.select_uid('orig:1')
        window.select_uid('orig:3')
        window.session.working_df['analysis_keep'] = [0, 1, 1]
        window.browse_history.browse(-1, selection=True)
        self.assertNotIn('orig:1', window.selected_uids)

    def test_manual_picture_references_are_reconciled(self):
        history = self.window.browse_history
        key = ('manual', 10, 3)
        selection = (frozenset(), frozenset(), frozenset(), frozenset({key}), None, None, 'manual', 10, True, False)
        history.selections.entries = [BrowseEntry(10, selection, {'seconds': 2.}, ((key, {'seconds': 2.}),))]
        history.selections.index = 0
        history.reconcile(lambda ref: 20)
        entry = history.selections.entries[0]
        self.assertEqual(entry.frame, 20)
        self.assertEqual(entry.selection[3], frozenset({('manual', 20, 3)}))
        self.assertEqual(entry.selection[7], 20)

    def test_selection_reset_retains_positions_and_index_reconcile(self):
        history = self.window.browse_history
        history.positions.record(BrowseEntry(1, picture={'seconds':0.}), BrowseEntry(5, picture={'seconds':2.}))
        history.selections.record(BrowseEntry(1, ('a',)), BrowseEntry(5, ('b',)))
        history.reset(selection_only=True)
        self.assertEqual(history.selections.entries, [])
        history.reconcile(lambda ref: 20 if ref['seconds'] == 2. else 1)
        self.assertEqual([e.frame for e in history.positions.entries], [1, 20])

    def test_reload_same_video_preserves_positions_new_video_resets(self):
        window, history = self.window, self.window.browse_history
        path = Path(self.temp.name)/'video.avi'
        cap = Mock()
        cap.isOpened.return_value = True
        cap.read.return_value = (False, None)
        cap.get.side_effect = lambda prop: {5: 25, 7: 100, 3: 640, 4: 480}.get(prop, 0)
        window.session.video_path = path
        window.seek_frame(10)
        with patch('ui.operations.file.open_video_capture', return_value=cap), \
             patch.object(window, 'start_video_pts_index_build'), patch.object(window, 'apply_render_mode'), \
             patch('ui.operations.file.QTimer.singleShot'):
            window.load_video(path, refresh=False, auto_open_csv=False, replace_bout=True)
            self.assertEqual([e.frame for e in history.positions.entries], [1, 10])
            # Opening a Bout resets the session before loading its video.
            window.reset_loaded_bout_state(refresh_ui=False, preserve_browse=True)
            window.load_video(path, refresh=False, auto_open_csv=False, preserve_browse=True)
            self.assertEqual([e.frame for e in history.positions.entries], [1, 10])
            # Attaching the first video to an open SQLite keeps the project's crop.
            window.session.video_path = None
            window.session.annotation_path = path.with_suffix('.sqlite')
            window.export_selection.update(range_text='2-8', frame_rect=(5, 6, 70, 80))
            window.load_video(path, refresh=False, auto_open_csv=False)
            self.assertEqual(window.export_selection['frame_rect'], (5, 6, 70, 80))
            self.assertEqual(window.export_selection['range_text'], '2-8')
            window.load_video(path.with_name('other.avi'), refresh=False, auto_open_csv=False)
            self.assertEqual(history.positions.entries, [])
            self.assertIsNone(window.export_selection['frame_rect'])
            self.assertEqual(window.export_selection['range_text'], '')

    def test_modifier_selection_browse_and_native_overlay_side_buttons(self):
        window = self.window
        window.select_uid('orig:1')
        window.select_uid('orig:3')
        window.show()
        window.canvas.setFocus()
        self.app.processEvents()
        QTest.keyClick(window.canvas, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(window.active_uid, 'orig:1')
        QTest.keyClick(window.canvas, Qt.Key.Key_Right, Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(window.active_uid, 'orig:3')
        # mpv_native_window uses a separate Qt.Tool canvas surface.
        window.canvas.setParent(window, Qt.WindowType.Tool)
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(10, 10), QPointF(10, 10),
                            Qt.MouseButton.BackButton, Qt.MouseButton.BackButton, Qt.KeyboardModifier.ControlModifier)
        QApplication.sendEvent(window.canvas, event)
        self.assertEqual(window.active_uid, 'orig:1')
        window.canvas.setParent(window.video_container)

    def test_modeless_boutlist_reuse_current_row_and_independent_focus_undo(self):
        window = self.window
        # Synthetic key events can leave QApplication's last modifier snapshot set.
        modifiers = patch('ui.operations.file.QApplication.keyboardModifiers', return_value=Qt.KeyboardModifier.NoModifier)
        modifiers.start()
        self.addCleanup(modifiers.stop)
        path = Path(self.temp.name)/'boutlist.csv'
        path.write_text('bout_id,Custom\n001,first\n002,second\n', encoding='utf-8-sig')
        window.default_boutlist_edit.setText(str(path))
        window.open_boutlist_dialog()
        dialog = window.boutlist_dialog
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.isModal())
        window.selected_boutlist_path = path.resolve()
        window.selected_boutlist_row_index = 1
        window.selected_boutlist_row_snapshot = window.read_mapped_boutlist(path).iloc[1].to_dict()
        window.open_boutlist_dialog()
        self.assertIs(window.boutlist_dialog, dialog)
        self.assertEqual(dialog.source_row(dialog.table.currentRow()), 1)
        metadata = dict(window.session.metadata)
        dialog.edit_button.setChecked(True)
        dialog.table.item(1, 1).setText('edited')
        self.assertEqual(window.selected_boutlist_row_snapshot['Custom'], 'edited')
        self.assertEqual(window.session.metadata, metadata)
        with patch.object(window, 'undo') as main_undo:
            QTest.keyClick(dialog.table, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(dialog.editor.value(1, 'Custom'), 'second')
            dialog.edit_button.setChecked(False)
            QTest.keyClick(dialog.table, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(dialog.editor.value(1, 'Custom'), 'second')
            main_undo.assert_not_called()
        dialog.reject()
        window.open_boutlist_dialog()
        self.assertIs(window.boutlist_dialog, dialog)
        self.assertEqual(len(dialog.editor.redo_stack), 1)
        other = path.with_name('other.csv')
        other.write_text('bout_id,Custom\n003,third\n', encoding='utf-8-sig')
        window.default_boutlist_edit.setText(str(other))
        window.open_boutlist_dialog()
        self.assertEqual(window.boutlist_dialog.editor.undo_stack, [])
        self.assertEqual(len(window._boutlist_editors[path.resolve()].redo_stack), 1)

    def test_open_current_bout_keeps_loaded_files_and_unsaved_edits(self):
        window = self.window
        path = Path(self.temp.name)/'boutlist.csv'
        path.write_text('trial_id,phase\n001,first\n002,second\n', encoding='utf-8-sig')
        window.default_boutlist_edit.setText(str(path))
        window.selected_boutlist_path = path.resolve()
        window.selected_boutlist_row_index = 1
        window.selected_boutlist_row_snapshot = window.read_mapped_boutlist(path).iloc[1].to_dict()
        with patch('ui.operations.file.QApplication.keyboardModifiers', return_value=Qt.KeyboardModifier.NoModifier):
            window.open_boutlist_dialog()
        dialog = window.boutlist_dialog
        self.assertEqual(dialog.table.currentRow(), 1)
        self.assertEqual(len(dialog.table.selectionModel().selectedRows()), 1)
        window.session.dirty = True
        with patch.object(window, 'confirm_save_if_dirty') as confirm, \
             patch.object(window, 'reset_loaded_bout_state') as reset, \
             patch.object(window, 'load_video') as video, patch.object(window, 'load_annotation') as annotations:
            dialog.buttons.button(QDialogButtonBox.StandardButton.Open).click()
        self.assertTrue(dialog.isVisible())
        self.assertTrue(window.session.dirty)
        for call in (confirm, reset, video, annotations):
            call.assert_not_called()

    def test_reopen_boutlist_follows_current_row_after_external_reorder(self):
        window = self.window
        path = Path(self.temp.name)/'boutlist.csv'
        path.write_text('trial_id,Custom\n001,first\n002,second\n', encoding='utf-8-sig')
        window.default_boutlist_edit.setText(str(path))
        window.selected_boutlist_path = path.resolve()
        window.selected_boutlist_row_index = 1
        window.selected_boutlist_row_snapshot = window.read_mapped_boutlist(path).iloc[1].to_dict()
        with patch('ui.operations.file.QApplication.keyboardModifiers', return_value=Qt.KeyboardModifier.NoModifier):
            window.open_boutlist_dialog()
            dialog = window.boutlist_dialog
            dialog.reject()
            path.write_text('trial_id,Custom\n002,second\n001,externally changed\n', encoding='utf-8-sig')
            window.open_boutlist_dialog()
        self.assertIs(window.boutlist_dialog, dialog)
        self.assertEqual(dialog.source_row(dialog.table.currentRow()), 0)
        self.assertEqual(window.selected_boutlist_row_index, 0)
        self.assertTrue(dialog.table.item(dialog.table.currentRow(), 0).isSelected())

    def test_open_current_row_recognized_from_directly_loaded_annotations_is_noop(self):
        window = self.window
        path = Path(self.temp.name)/'boutlist.csv'
        path.write_text('trial_id,annotation_file\n001,current.sqlite\n002,other.sqlite\n', encoding='utf-8-sig')
        window.session.annotation_path = path.parent/'current.sqlite'
        window.default_boutlist_edit.setText(str(path))
        with patch('ui.operations.file.QApplication.keyboardModifiers', return_value=Qt.KeyboardModifier.NoModifier):
            window.open_boutlist_dialog()
        dialog = window.boutlist_dialog
        self.assertEqual(dialog.source_row(dialog.table.currentRow()), 0)
        with patch.object(window, 'confirm_save_if_dirty') as confirm, \
             patch.object(window, 'reset_loaded_bout_state') as reset:
            dialog.accept_current()
        confirm.assert_not_called()
        reset.assert_not_called()


if __name__ == '__main__':
    unittest.main()
