from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from core.annotation_store import ResultStore, load_annotations
from core.reviewer_core import EditCommand, V5AnnotationSession
from rendering.overlay_data_store import FLAG_FIRST, FLAG_LAST, OverlayDataStore, OverlayStyle
from test_annotation_store import rows
import test_settings_roundtrip as window_support
from ui.window import MainWindow


class TrackLabelTests(unittest.TestCase):
    def test_labels_roundtrip_and_follow_whole_track_rename(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'sample.sqlite'
            with ResultStore(project) as store:
                store.save(rows())
            session = V5AnnotationSession()
            session.boutlist_path = root / 'unused.csv'
            session.load_annotation(project)
            session.add_command(EditCommand('set_track_label', {'track_id': 1, 'label': 'NA'}))
            rename = EditCommand('set_id', {'track_id': 1, 'new_id': 2, 'ranges': [(1, 3)]})
            session.add_command(rename)
            self.assertEqual(session.working_track_labels, {2: 'NA'})
            self.assertIs(session.undo(), rename)
            self.assertEqual(session.working_track_labels, {1: 'NA'})
            self.assertIs(session.redo(), rename)
            self.assertEqual(session.working_track_labels, {2: 'NA'})
            session.add_command(EditCommand('set_id', {'track_id': 2, 'new_id': 3, 'ranges': [(2, 2)]}))
            self.assertEqual(session.working_track_labels, {2: 'NA'})
            session.save_edited_as(project)
            _, metadata = load_annotations(project)
            self.assertEqual(metadata['track_labels'], {'2': 'NA'})
            csv = root / 'result.csv'
            session.export_legacy_csv(csv)
            self.assertEqual(pd.read_csv(csv, keep_default_na=False)['track_label'].tolist(), ['NA', '', 'NA'])
            csv.with_suffix('.metadata.json').unlink()
            session.load_annotation(csv)
            self.assertEqual(session.working_track_labels, {2: 'NA'})
            session.load_annotation(project)
            session.add_command(EditCommand('set_track_label', {'track_id': 2, 'label': ''}))
            session.save_edited_as(project)
            self.assertNotIn('track_labels', load_annotations(project)[1])

    def test_ids_last_column_edit_and_undo(self):
        window_support.SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'sample.sqlite'
            with ResultStore(project) as store:
                store.save(rows(), metadata_values={'info_video': {'width': 320, 'height': 200}})
            with patch('test_settings_roundtrip.MainWindow', side_effect=lambda: MainWindow(raster_only=True)), \
                    patch.object(MainWindow, 'schedule_recovery_snapshot'), \
                    window_support.SettingsRoundtripTests().window(root / 'settings.ini') as window:
                window.load_annotation(project, metadata_override={}, auto_open_video=False)
                window.tabs.setCurrentWidget(window.ids_table_widget)
                for table in window.ids_tables.values():
                    self.assertEqual(table.horizontalHeaderItem(table.columnCount() - 1).text(), 'Label')
                table = next(table for table in window.ids_tables.values() if 1 in table._ids_items_by_track)
                col = table.columnCount() - 1
                row = table._ids_items_by_track[1].row()
                with patch('ui.data.ids.QInputDialog.getText', return_value=('**Test**', True)):
                    table.cellDoubleClicked.emit(row, col)
                self.assertEqual(window.session.working_track_labels, {1: '**Test**'})
                self.assertEqual(table.item(table._ids_items_by_track[1].row(), col).text(), '**Test**')
                self.assertTrue(window.session.dirty)
                undo = window.capture_saved_undo_state()
                self.assertEqual(undo['session_fields']['working_track_labels'], {1: '**Test**'})
                window.undo()
                self.assertEqual(window.session.working_track_labels, {})
                self.assertFalse(window.session.dirty)
                window.redo()
                self.assertEqual(window.session.working_track_labels, {1: '**Test**'})

    def test_camera_auto_reports_current_model_and_has_explanations(self):
        from PySide6.QtCore import Qt
        window_support.SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder, \
                patch('test_settings_roundtrip.MainWindow', side_effect=lambda: MainWindow(raster_only=True)), \
                window_support.SettingsRoundtripTests().window(Path(folder) / 'settings.ini') as window:
            window.set_widget_value_quietly(window.camera_motion_enable_check, True)
            window.camera_anchor_count = 2
            window.current_frame = 5
            window.camera_motion_keyframes = {1: [(10, 20), (30, 20)], 5: [(15, 25), (15, 45)],
                                               9: [(20, 30), None]}
            window.update_camera_auto_model()
            combo = window.camera_motion_model_combo
            self.assertEqual(combo.displayText(combo.currentText()), 'Auto (Similarity)')
            window.current_frame = 9
            window.update_camera_auto_model()
            self.assertEqual(combo.displayText(combo.currentText()), 'Auto (Translation)')
            for name in ('translation', 'similarity', 'affine', 'perspective'):
                self.assertTrue(combo.itemData(combo.findData(name), Qt.ItemDataRole.ToolTipRole))

    def test_box_position_controls_fit_and_use_integer_offsets(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QIntValidator
        window_support.SettingsRoundtripTests.setUpClass()
        with tempfile.TemporaryDirectory() as folder, \
                patch('test_settings_roundtrip.MainWindow', side_effect=lambda: MainWindow(raster_only=True)), \
                window_support.SettingsRoundtripTests().window(Path(folder) / 'settings.ini') as window:
            self.assertEqual(window.track_text_placements()['id'], ('below_left', 5, -3))
            self.assertEqual(window.track_text_placements()['label'], ('inside_bottom_left', 5, -3))
            combo, x, y = window.track_text_controls['confidence']
            for option in ('center_left', 'center_center', 'center_right'):
                self.assertGreaterEqual(combo.findData(option), 0)
            self.assertEqual(combo.minimumWidth(), 0)
            self.assertLess(combo.minimumSizeHint().width(), window.box_thickness_spin.sizeHint().width())
            self.assertIsInstance(x.validator(), QIntValidator)
            self.assertIsInstance(y.validator(), QIntValidator)
            self.assertTrue(x.alignment() & Qt.AlignRight)

    def test_packet_independent_text_positions_and_track_ends(self):
        row = rows().iloc[0].to_dict()
        row.update(is_first_frame=1, is_last_frame=1)
        store = OverlayDataStore()
        style = OverlayStyle(show_confidence=True, show_track_ends=False,
                             track_labels={1: r'**Novice**\n*hornet*'},
                             text_placements={'id': ('inside_bottom_right', 2., -1.),
                                              'label': ('above_center', 0., -4.)})
        packet = store.build_packet(1, generation=1, style=style, dynamic_items=[row], image_size=(320, 200))
        self.assertFalse(int(packet.flags[0]) & int(FLAG_FIRST | FLAG_LAST))
        self.assertEqual([text.text for text in packet.text], ['001', 'Novice', 'hornet', '95.00%'])
        ident, first, second, confidence = packet.text
        self.assertEqual((ident.align_x, ident.screen_offset_x, ident.screen_offset_y), (1., 2., -4.))
        self.assertEqual(first.runs, (('Novice', 700, False),))
        self.assertEqual(second.runs, (('hornet', 500, True),))
        self.assertLess(first.screen_offset_y, second.screen_offset_y)
        self.assertEqual(second.rgba, ident.rgba)
        self.assertEqual(confidence.screen_offset_y, -3.)
