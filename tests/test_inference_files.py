import tempfile
from pathlib import Path
import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch
import pandas as pd

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox
from test_inference_ui import InferenceHarness
from inference.raw_inference_cache import RawCacheWriter
from core.reviewer_core import read_boutlist, find_bout_metadata, bout_identifier
from ui.window import MainWindow
from app.config import update_boutlist_cells_preserve_text


class AnnotationFileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_old_boutlist_alias_has_canonical_view_and_keeps_header(self):
        path = self.root / 'boutlist.csv'
        path.write_text('bout_id,detection_csv,note\n001,a.csv,0.010\n002,b.csv,0003\n')
        before = path.read_bytes()
        data = read_boutlist(path)
        self.assertIn('annotation_file', data)
        self.assertNotIn('detection_csv', data)
        self.assertEqual(path.read_bytes(), before)
        update_boutlist_cells_preserve_text(path, 0, {'annotation_file': 'cache.raw.sqlite'})
        data = read_boutlist(path)
        self.assertEqual(data.annotation_file.tolist(), ['cache.raw.sqlite', 'b.csv'])
        self.assertEqual(data.note.tolist(), ['0.010', '0003'])
        self.assertEqual(data.bout_id.tolist(), ['001', '002'])
        update_boutlist_cells_preserve_text(path, 1, {'detection_csv': 'new.csv'})
        self.assertEqual(read_boutlist(path).annotation_file.iloc[1], 'new.csv')
        self.assertIn('detection_csv', read_boutlist(path, raw_columns=True).columns)

    def test_both_aliases_merge_empty_cells_and_reject_conflicts(self):
        path = self.root / 'boutlist.csv'
        path.write_text('annotation_file,detection_file,detection_csv\na.csv,a.csv,a.csv\n,,b.csv\n')
        self.assertEqual(read_boutlist(path).annotation_file.tolist(), ['a.csv', 'b.csv'])
        mapping = {'annotation_file': 'annotation_file'}
        self.assertEqual(read_boutlist(path, field_mapping=mapping).annotation_file.tolist(), ['a.csv', 'b.csv'])
        update_boutlist_cells_preserve_text(path, 1, {'annotation_file': ''}, field_mapping=mapping)
        physical = read_boutlist(path, raw_columns=True)
        self.assertEqual(physical.columns.tolist(), ['annotation_file', 'detection_file', 'detection_csv'])
        self.assertEqual(physical.iloc[1].tolist(), ['', '', ''])
        path.write_text('annotation_file,detection_csv\na.csv,b.csv\n')
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            read_boutlist(path)

    def test_legacy_boutlist_default_mapping_updates_the_existing_column(self):
        path = self.root / 'boutlist.csv'
        path.write_text('trial_id,detection_file,notes\n007,before.sqlite,0.0030\n')
        mapping = {'annotation_file': 'annotation_file'}
        self.assertEqual(read_boutlist(path, field_mapping=mapping).annotation_file.tolist(), ['before.sqlite'])
        update_boutlist_cells_preserve_text(path, 0, {'annotation_file': 'after.sqlite'}, field_mapping=mapping)
        raw = read_boutlist(path, raw_columns=True)
        self.assertEqual(raw.columns.tolist(), ['trial_id', 'detection_file', 'notes'])
        self.assertEqual(raw.iloc[0].tolist(), ['007', 'after.sqlite', '0.0030'])

    def test_identifier_alias_conflicts_are_reported(self):
        path = self.root / 'identifiers.csv'
        path.write_text('bout_id,trial_id\n1-A,1-A\n1-B,1-C\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Conflicting bout_id'):
            read_boutlist(path)

    def test_bout_and_trial_ids_match_without_using_row_order(self):
        for column in ('bout_id', 'trial_id'):
            path = self.root / f'{column}.csv'
            path.write_text(f'{column},annotation_file,phase\n'
                            '1-M15H-09171616_b,,baseline\n'
                            '1-M15H-09171616,,stimulus\n', encoding='utf-8')
            table = read_boutlist(path)
            self.assertIn(column, table.columns)
            self.assertEqual(bout_identifier(table.iloc[1]), '1-M15H-09171616')
            result = find_bout_metadata(self.root / '1-M15H-09171616__50f（00.01.56）AX60_detections_20260927_105628.csv', boutlist_path=path)
            self.assertEqual(result['phase'], 'stimulus')
            self.assertEqual(result['bout_id'], '1-M15H-09171616')

    def test_explicit_annotation_file_wins_over_inferred_identifier(self):
        path = self.root / 'ambiguous.csv'
        path.write_text('trial_id,annotation_file,phase\n'
                        '1-A,,baseline\n'
                        '1-B,1-A__50f_detections_20260927.csv,stimulus\n', encoding='utf-8')
        result = find_bout_metadata(self.root / '1-A__50f_detections_20260927.csv', boutlist_path=path)
        self.assertEqual(result['phase'], 'stimulus')

    def test_latest_boutlist_uses_trial_id_without_rewriting_it(self):
        path = Path('E:/实验课题-王天一/胡蜂的诱捕行为/胡蜂蜜蜂实时距离/模型与检测程序/annotation_reviewer_gui/tethered_boutlist.csv')
        if not path.is_file():
            self.skipTest('Local Experiment 5 boutlist is unavailable')
        before = path.stat().st_mtime_ns
        table = read_boutlist(path)
        self.assertIn('trial_id', table.columns)
        self.assertNotIn('trail_id', table.columns)
        self.assertNotIn('bout_id', table.columns)
        self.assertEqual(path.stat().st_mtime_ns, before)

    def test_gui_finds_trial_id_and_selects_unique_row(self):
        path = self.root / 'boutlist.csv'
        path.write_text('trial_id,annotation_file,phase\n'
                        '1-M15H-09171616_b,,baseline\n'
                        '1-M15H-09171616,,stimulus\n', encoding='utf-8')
        table = read_boutlist(path)
        fake = SimpleNamespace(
            session=SimpleNamespace(base_df=pd.DataFrame(), metadata={'trial_id': '1-M15H-09171616'},
                                    annotation_path=None, video_path=None),
            pending_bout_metadata={},
        )
        fake.read_mapped_boutlist = read_boutlist
        fake.normalized_annotation_keys = MethodType(MainWindow.normalized_annotation_keys, fake)
        annotation_path = self.root / '1-M15H-09171616__50f（00.01.56）AX60_detections_20260927_105628.csv'
        metadata = MainWindow.find_bout_metadata_for_annotation(fake, annotation_path, path)
        self.assertEqual(metadata['trial_id'], '1-M15H-09171616')
        self.assertEqual(metadata['phase'], 'stimulus')
        self.assertEqual(MainWindow.locate_current_boutlist_row(fake, table), 1)

    def test_ambiguous_ids_do_not_pick_first_row(self):
        path = self.root / 'duplicate.csv'
        path.write_text('trial_id,annotation_file,phase\n1-A,,one\n1-A,,two\n', encoding='utf-8')
        result = find_bout_metadata(self.root / '1-A__50f_detections_20260927.csv', boutlist_path=path)
        self.assertEqual(result, {})

    def test_trail_id_is_not_a_bout_identifier(self):
        path = self.root / 'typo.csv'
        path.write_text('trail_id,annotation_file,phase\n1-A,,one\n', encoding='utf-8')
        self.assertEqual(bout_identifier(read_boutlist(path).iloc[0]), '')
        self.assertEqual(find_bout_metadata(self.root / '1-A__50f_detections.csv', boutlist_path=path), {})

    def test_explicit_selected_row_survives_duplicate_trial_id_updates(self):
        path = self.root / 'duplicate.csv'
        path.write_text('trial_id,phase,annotation_file\n1-A,before,old.csv\n1-A,after,old.csv\n', encoding='utf-8')
        table = read_boutlist(path)
        fake = SimpleNamespace(
            selected_boutlist_path=path.resolve(), selected_boutlist_row_index=1,
            selected_boutlist_row_snapshot=table.iloc[1].to_dict(),
            session=SimpleNamespace(metadata={'trial_id': '1-A'}, annotation_path=self.root / 'old.csv', video_path=None),
            pending_bout_metadata=table.iloc[1].to_dict(),
        )
        self.assertEqual(MainWindow.locate_current_boutlist_row(fake, table), 1)
        update_boutlist_cells_preserve_text(path, 1, {'annotation_file': 'new.csv'})
        changed = read_boutlist(path)
        self.assertEqual(changed.annotation_file.tolist(), ['old.csv', 'new.csv'])
        self.assertIsNone(MainWindow.locate_current_boutlist_row(fake, changed))
        fake.selected_boutlist_row_snapshot = changed.iloc[1].to_dict()
        self.assertEqual(MainWindow.locate_current_boutlist_row(fake, changed), 1)

    def test_current_row_accepts_external_numeric_formatting_and_relocation(self):
        path = self.root / 'external.csv'
        path.write_text('trial_id,phase,fps,capture_frame\n001,before,50.000,0010\n002,after,50,20\n', encoding='utf-8')
        table = read_boutlist(path)
        fake = SimpleNamespace(selected_boutlist_path=path.resolve(), selected_boutlist_row_index=0,
                               selected_boutlist_row_snapshot=table.iloc[0].to_dict())
        path.write_text('trial_id,phase,fps,capture_frame\n002,changed,50,20\n001,before,50,10.0\n', encoding='utf-8')
        changed = read_boutlist(path)
        self.assertEqual(MainWindow.locate_current_boutlist_row(fake, changed), 1)
        self.assertEqual(fake.selected_boutlist_row_index, 1)

    def test_display_identity_retains_current_row_without_authorizing_metadata_overwrite(self):
        path = self.root / 'external.csv'
        path.write_text('trial_id,phase,review_notes\n001,before,old\n002,after,other\n', encoding='utf-8')
        table = read_boutlist(path)
        fake = SimpleNamespace(selected_boutlist_path=path.resolve(), selected_boutlist_row_index=0,
                               selected_boutlist_row_snapshot=table.iloc[0].to_dict())
        path.write_text('trial_id,phase,review_notes\n002,after,other\n001,before,new\n', encoding='utf-8')
        changed = read_boutlist(path)
        self.assertEqual(MainWindow.locate_current_boutlist_row(fake, changed, allow_changed=True), 1)
        self.assertIsNone(MainWindow.locate_current_boutlist_row(fake, changed))
        changed.loc[2] = changed.loc[1]
        self.assertIsNone(MainWindow.locate_current_boutlist_row(fake, changed, allow_changed=True))

    def test_boutlist_prompt_updates_selected_second_row_twice(self):
        path = self.root / 'duplicate_prompt.csv'
        path.write_text('trial_id,phase,annotation_file\n1-A,before,old.csv\n1-A,after,old.csv\n', encoding='utf-8')
        main = MainWindow()
        try:
            table = read_boutlist(path)
            main.selected_boutlist_path = path.resolve()
            main.selected_boutlist_row_index = 1
            main.selected_boutlist_row_snapshot = table.iloc[1].to_dict()
            main.pending_bout_metadata = table.iloc[1].to_dict()
            main.use_relative_path_check.setCheckState(Qt.CheckState.Checked)
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
                main.prompt_update_boutlist_fields({'annotation_file': str(path.with_name('new.csv'))}, reason='Test')
                main.prompt_update_boutlist_fields({'annotation_file': str(path.with_name('newer.csv'))}, reason='Test')
            self.assertEqual(read_boutlist(path).annotation_file.tolist(), ['old.csv', 'newer.csv'])
        finally:
            main.session.dirty = False
            main._recovery_enabled = False
            main.recovery_timer.stop()
            main.recovery_debounce_timer.stop()
            main.close()

    def test_duplicate_video_uses_explicit_selected_row(self):
        path = self.root / 'same_video.csv'
        path.write_text('trial_id,phase,origin_video_file\n1-A,before,video.mp4\n1-A,after,video.mp4\n', encoding='utf-8')
        table = read_boutlist(path)
        fake = SimpleNamespace(
            selected_boutlist_path=path.resolve(), selected_boutlist_row_index=1,
            selected_boutlist_row_snapshot=table.iloc[1].to_dict(),
            session=SimpleNamespace(metadata={'trial_id': '1-A'}, annotation_path=None, video_path=self.root / 'video.mp4'),
            pending_bout_metadata=table.iloc[1].to_dict(),
        )
        self.assertEqual(MainWindow.locate_current_boutlist_row(fake, table), 1)

    def test_ambiguous_auto_match_asks_for_row_instead_of_first(self):
        path = self.root / 'same_video_auto.csv'
        path.write_text('trial_id,phase,origin_video_file\n1-A,before,video.mp4\n1-A,after,video.mp4\n', encoding='utf-8')
        table = read_boutlist(path)
        fake = SimpleNamespace(
            selected_boutlist_path=None, selected_boutlist_row_index=None,
            selected_boutlist_row_snapshot=None,
            session=SimpleNamespace(metadata={'trial_id': '1-A'}, annotation_path=None, video_path=self.root / 'video.mp4'),
            pending_bout_metadata={},
        )
        fake.locate_current_boutlist_row = MethodType(MainWindow.locate_current_boutlist_row, fake)
        self.assertIsNone(MainWindow.locate_current_boutlist_row(fake, table))
        self.assertEqual(fake._ambiguous_boutlist_rows, [0, 1])
        with patch.object(QInputDialog, 'getItem', side_effect=lambda _parent, _title, _prompt, labels, *_args: (labels[1], True)):
            self.assertEqual(MainWindow.locate_or_choose_current_boutlist_row(fake, table), 1)
        self.assertEqual(fake.selected_boutlist_row_index, 1)
        self.assertEqual(fake.selected_boutlist_path, path.resolve())

    def test_cache_not_restored_and_cross_video_mount_does_not_replace_annotations(self):
        main = InferenceHarness(self.root)
        try:
            main.settings.setValue('inference/raw_cache', str(self.root / 'old.sqlite'))
            main.settings.sync()
            other = InferenceHarness(self.root)
            try:
                self.assertIsNone(other.inference_ui.raw_cache)
                self.assertFalse(other.settings.contains('inference/raw_cache'))
                self.assertFalse(other.inference_ui.cache_btn.isChecked())
            finally:
                other.close()
            video = self.root / 'other.mp4'
            video.touch()
            cache = self.root / 'other.raw.sqlite'
            writer = RawCacheWriter(cache, {'video_path': str(video), 'total_frames': 1})
            writer.add_frame(1, {'xywh': [], 'cls': [], 'conf': [], 'id': []})
            writer.finish()
            writer.close()
            main.session.dirty = True
            main.preview_raw_cache = Mock()
            with patch.object(QMessageBox, 'warning'):
                self.assertFalse(main.inference_ui.mount_cache(cache))
            main.preview_raw_cache.assert_not_called()
            self.assertIsNone(main.inference_ui.raw_cache)
        finally:
            main.close()
