import contextlib
import copy
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QHelpEvent, QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QWidget
from core.annotation_store import (ResultStore, annotation_writer, has_embedded_raw,
                                   load_annotations, metadata, reader)
from core.reviewer_core import AnnotationSession
from inference.raw_inference_cache import read_metadata
from ui.inference_controller import InferenceUIController
from ui.help_text import set_help
from ui.operations.file import OperationsFileMixin
from ui.widgets import QComboBox
import test_annotation_store as fixtures
import test_settings_roundtrip as settings_fixtures


class SaveHost(QWidget):
    prepare_save_raw_source = OperationsFileMixin.prepare_save_raw_source


class RawSaveChoiceTests(unittest.TestCase):
    raw_cache = fixtures.AnnotationStoreTests.raw_cache

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root/'saved.sqlite'
        source = self.root/'source.csv'
        fixtures.rows().to_csv(source, index=False)
        self.host = SaveHost()
        self.addCleanup(self.host.close)
        self.host.session = AnnotationSession(self.root/'missing.csv')
        self.host.session.load_annotation(source)
        self.host.session.dirty = True

    @contextlib.contextmanager
    def choose(self, *actions):
        actions = iter(actions)
        def execute(box):
            action = next(actions)
            box._chosen_for_test = next((button for button in box.buttons() if button.text() == action), None)
            return 0
        with patch('ui.operations.file.QMessageBox.exec', execute), \
             patch('ui.operations.file.QMessageBox.clickedButton', lambda box: box._chosen_for_test):
            yield

    def missing(self):
        self.host.session.metadata['raw_cache'] = str(self.root/'missing.raw.sqlite')

    def test_no_raw_is_required_for_annotations_only(self):
        with patch('ui.operations.file.QMessageBox.exec') as prompt:
            self.assertEqual(self.host.prepare_save_raw_source(self.path), {})
        prompt.assert_not_called()
        self.host.session.save_edited_as(self.path)
        self.assertEqual(len(load_annotations(self.path)[0]), 3)
        self.assertFalse(has_embedded_raw(self.path))

    def test_missing_raw_can_be_omitted_without_changing_live_session_before_success(self):
        self.missing()
        before = copy.deepcopy(self.host.session.metadata)
        with self.choose('Save without raw'):
            choice = self.host.prepare_save_raw_source(self.path)
        self.assertEqual(self.host.session.metadata, before)
        snapshot, _ = self.host.session.prepare_save(self.path)
        snapshot.metadata.update(choice)
        snapshot.save_edited_as(self.path, copy_working=False)
        self.assertEqual(len(load_annotations(self.path)[0]), 3)
        self.assertEqual(metadata(self.path)['raw_storage'], 'omitted')
        self.assertFalse(has_embedded_raw(self.path))
        self.host.session.load_annotation(self.path)
        with patch('ui.operations.file.QMessageBox.exec') as prompt:
            self.assertEqual(self.host.prepare_save_raw_source(self.path), {})
        prompt.assert_not_called()

    def test_cancel_and_cancel_file_selection_keep_unsaved_data(self):
        self.missing()
        for action in ('Cancel', 'Locate raw...'):
            with self.choose(action), patch('ui.operations.file.get_open_file_name', return_value=('', '')):
                self.assertIsNone(self.host.prepare_save_raw_source(self.path))
            self.assertTrue(self.host.session.dirty)
            self.assertFalse(self.path.exists())

    def test_located_raw_must_match_provenance_and_is_embedded(self):
        raw = self.raw_cache()
        expected = read_metadata(raw)
        self.missing()
        self.host.session.metadata['raw_metadata'] = expected
        with self.choose('Locate raw...'), \
             patch('ui.operations.file.get_open_file_name', return_value=(str(raw), '')):
            choice = self.host.prepare_save_raw_source(self.path)
        self.assertEqual(choice['raw_cache'], str(raw.resolve()))
        snapshot, _ = self.host.session.prepare_save(self.path)
        snapshot.metadata.update(choice)
        snapshot.save_edited_as(self.path, copy_working=False)
        self.assertTrue(has_embedded_raw(self.path))
        self.assertEqual(read_metadata(self.path)['detection_count'], 3)

    def test_wrong_located_raw_is_not_silently_attached(self):
        raw = self.raw_cache()
        self.missing()
        self.host.session.metadata['raw_metadata'] = dict(read_metadata(raw), provenance={'hash': 'another'})
        with self.choose('Locate raw...', 'Cancel'), \
             patch('ui.operations.file.get_open_file_name', return_value=(str(raw), '')):
            self.assertIsNone(self.host.prepare_save_raw_source(self.path))
        self.assertFalse(self.path.exists())

    def test_unusable_embedded_raw_can_be_explicitly_omitted_from_a_new_copy(self):
        raw = self.raw_cache()
        with ResultStore(self.path) as store:
            store.save(fixtures.rows(), raw_cache=raw, history=[dict(op='review')])
            with store.db:
                store.db.execute("UPDATE raw_metadata SET value=? WHERE key='provenance'", ('{"hash":"wrong"}',))
        self.host.session.load_annotation(self.path)
        target = self.root/'annotations-only.sqlite'
        with self.choose('Save without raw'):
            choice = self.host.prepare_save_raw_source(target)
        snapshot, _ = self.host.session.prepare_save(target)
        snapshot.metadata.update(choice)
        snapshot.save_edited_as(target, copy_working=False)
        self.assertTrue(has_embedded_raw(self.path))
        self.assertFalse(has_embedded_raw(target))
        self.assertEqual(len(load_annotations(target)[0]), 3)
        from core.annotation_store import read_history
        self.assertEqual(read_history(target), [dict(op='review')])

    def test_raw_disappearing_after_preflight_does_not_publish_a_failed_output(self):
        raw = self.raw_cache()
        self.host.session.metadata.update(raw_cache=str(raw), raw_metadata=read_metadata(raw))
        choice = self.host.prepare_save_raw_source(self.path)
        raw.unlink()
        snapshot, _ = self.host.session.prepare_save(self.path)
        snapshot.metadata.update(choice)
        with self.assertRaises(FileNotFoundError):
            snapshot.save_edited_as(self.path, copy_working=False)
        self.assertFalse(self.path.exists())
        self.assertTrue(self.host.session.dirty)

    def test_embedded_raw_survives_removal_of_external_input_without_prompt(self):
        raw = self.raw_cache()
        with ResultStore(self.path) as store:
            store.save(fixtures.rows(), raw_cache=raw)
        self.host.session.load_annotation(self.path)
        raw.unlink()
        with patch('ui.operations.file.QMessageBox.exec') as prompt:
            choice = self.host.prepare_save_raw_source(self.path)
        prompt.assert_not_called()
        self.assertEqual(choice['raw_cache'], str(self.path.resolve()))

    def controller(self):
        return SimpleNamespace(main=self.host, raw_cache=None, cache_btn=QPushButton(),
                               mount_cache=Mock(return_value=True))

    def test_choose_raw_offers_embedded_before_external_file(self):
        raw = self.raw_cache()
        with ResultStore(self.path) as store:
            store.save(fixtures.rows(), raw_cache=raw)
        self.host.session.load_annotation(self.path)
        for answer in (QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No,
                       QMessageBox.StandardButton.Cancel):
            controller = self.controller()
            with patch('ui.inference_controller.QMessageBox.question', return_value=answer) as question, \
                 patch('ui.inference_controller.get_open_file_name', return_value=(str(raw), '')) as choose:
                InferenceUIController.choose_cache(controller)
            question.assert_called_once()
            if answer == QMessageBox.StandardButton.No:
                choose.assert_called_once()
                controller.mount_cache.assert_called_once_with(str(raw))
            elif answer == QMessageBox.StandardButton.Yes:
                choose.assert_not_called()
                controller.mount_cache.assert_called_once_with(self.path)
            else:
                choose.assert_not_called()
                controller.mount_cache.assert_not_called()

    def test_choose_raw_without_embedded_goes_directly_to_external_file(self):
        controller = self.controller()
        with patch('ui.inference_controller.QMessageBox.question') as question, \
             patch('ui.inference_controller.get_open_file_name', return_value=('', '')) as choose:
            InferenceUIController.choose_cache(controller)
        question.assert_not_called()
        choose.assert_called_once()

    def test_completed_save_does_not_leave_wal_or_shm_for_later_readers(self):
        self.host.session.save_edited_as(self.path)
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'delete')
        with reader(self.path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM reviewed_detections').fetchone()[0], 3)
            self.assertFalse(Path(str(self.path)+'-wal').exists())
            self.assertFalse(Path(str(self.path)+'-shm').exists())

    def test_active_reader_keeps_consistent_snapshot_and_safe_wal(self):
        with ResultStore(self.path) as store:
            store.save(fixtures.rows())
        with reader(self.path) as existing:
            self.assertEqual(existing.execute('SELECT x FROM reviewed_detections ORDER BY frame').fetchone()[0], 11)
            with annotation_writer(self.path) as store:
                store.save(fixtures.rows().assign(x=99))
            self.assertEqual(existing.execute('SELECT x FROM reviewed_detections ORDER BY frame').fetchone()[0], 11)
            self.assertTrue(Path(str(self.path)+'-wal').exists())
        self.assertEqual(load_annotations(self.path)[0].x.tolist(), [99, 99, 99])

    def test_gui_omission_is_committed_only_after_worker_success_and_reused(self):
        import time
        from PySide6.QtTest import QTest
        with settings_fixtures.SettingsRoundtripTests.window(self, self.root/'settings.ini') as window:
            window._recovery_enabled = False
            window.session.load_annotation(self.host.session.annotation_path)
            window.session.metadata['raw_cache'] = str(self.root/'missing.raw.sqlite')
            window.session.dirty = True
            with patch.object(window, 'defer_until_picture_index', return_value=False), \
                 patch.object(window, 'show_review_verification_dialog', return_value=True), \
                 patch.object(window, 'finish_tracking', return_value=True), \
                 patch.object(window, 'prompt_update_boutlist_fields'), \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(self.path), '')), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                with self.choose('Save without raw'):
                    window.save_annotations_as()
                deadline = time.monotonic()+10
                while window.annotation_save_thread is not None and time.monotonic()<deadline:
                    self.app.processEvents()
                    QTest.qWait(10)
                self.app.processEvents()
                self.assertIsNone(window.annotation_save_thread)
                failed.assert_not_called()
                self.assertFalse(window.session.dirty)
                self.assertEqual(window.session.metadata['raw_storage'], 'omitted')
                self.assertIsNone(window.session.metadata['raw_cache'])
                self.assertEqual(window.session.last_saved_path, self.path)
                with patch('ui.operations.file.QMessageBox.exec') as prompt:
                    self.assertEqual(window.prepare_save_raw_source(self.path), {})
                prompt.assert_not_called()
                self.assertEqual(metadata(self.path)['raw_storage'], 'omitted')


class PopupAndLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.original_font = cls.app.font()
        font_path = Path('C:/Windows/Fonts/segoeui.ttf')
        if font_path.is_file():
            font = QFontDatabase.addApplicationFont(str(font_path))
            cls.app.setFont(QFont(QFontDatabase.applicationFontFamilies(font)[0], 9))

    @classmethod
    def tearDownClass(cls):
        cls.app.setFont(cls.original_font)

    def test_popup_tips_use_hovered_item_without_changing_editable_text(self):
        for editable in (False, True):
            combo = QComboBox()
            combo.setEditable(editable)
            combo.addItems(['first item', 'E:/中文 folder/very long file.sqlite'])
            combo.setCurrentText('typed value' if editable else 'first item')
            before = combo.currentText()
            set_help(combo, 'Explanation belongs to the label.')
            combo.showPopup()
            self.app.processEvents()
            view = combo.view()
            point = view.visualRect(combo.model().index(1, 0)).center()
            event = QHelpEvent(QEvent.Type.ToolTip, point, view.viewport().mapToGlobal(point))
            with patch('ui.help_text.QToolTip.showText') as show:
                self.app.sendEvent(view.viewport(), event)
            self.assertEqual(show.call_args.args[1], combo.itemText(1))
            self.assertEqual(combo.currentText(), before)
            combo.hidePopup()
            combo.close()

    def test_explicit_option_descriptions_keep_item_name_and_authored_help(self):
        combo = QComboBox()
        combo.addItem('Preset A')
        combo.setItemData(0, 'Description from preset JSON.', Qt.ItemDataRole.ToolTipRole)
        set_help(combo, 'General selector explanation.')
        self.assertEqual(combo.itemData(0, Qt.ItemDataRole.ToolTipRole), 'Description from preset JSON.')
        combo.close()

    def test_find_bar_and_advanced_fit_within_fixed_operation_height(self):
        with tempfile.TemporaryDirectory() as folder:
            with settings_fixtures.SettingsRoundtripTests.window(self, Path(folder)/'settings.ini') as window:
                window.resize(1250, 720)
                window.show()
                window.command_mode_tabs.setCurrentWidget(window.filter_tab_widget)
                self.app.processEvents()
                edit, button = window.filter_find_edit, window.filter_find_btn
                self.assertGreaterEqual(edit.width(), 180)
                self.assertLess(edit.geometry().right(), button.geometry().left())
                self.assertLessEqual(button.geometry().right(), button.parentWidget().width())
                panel = window.tracking_controller.panel
                window.command_mode_tabs.setCurrentWidget(panel)
                panel.subtabs.setCurrentWidget(panel.advanced_page)
                self.app.processEvents()
                grid = panel.advanced_page.widget().layout()
                self.assertEqual(grid.columnCount(), 8)
                # Template-update status adds a fourth row. The acceptance
                # requirement is that the controls fit without scrolling,
                # not a fixed count of implementation-specific layout rows.
                self.assertGreaterEqual(grid.indexOf(panel.update_state), 0)
                self.assertEqual(window.command_mode_tabs.height(), 250)
                self.assertEqual(panel.advanced_page.horizontalScrollBar().maximum(), 0)
                self.assertEqual(panel.advanced_page.verticalScrollBar().maximum(), 0)


if __name__ == '__main__':
    unittest.main()
