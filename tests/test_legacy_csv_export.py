from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd
from core.annotation_store import ResultStore
from core.reviewer_core import EditCommand, V5AnnotationSession
from workers.annotation_save import AnnotationSaveWorker
from test_annotation_store import rows
import test_incremental_save_ui as save_test_support


class LegacyCsvExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'result.sqlite'
        frame = rows()
        frame['raw_track_id'] = 7
        frame['raw_det_index'] = 0
        frame['raw_frame'] = frame['frame']
        frame['state'] = 'active'
        frame['custom_text'] = ['001', '', 'a,b']
        frame['custom_json'] = [{'a': 1}, None, {'中文': [2]}]
        with ResultStore(self.project) as store:
            store.save(frame, metadata_values={'video': 'video.mp4', 'raw_cache': 'old.raw.sqlite'})
        self.session = V5AnnotationSession()
        self.session.boutlist_path = self.root / 'missing.csv'
        self.session.load_annotation(self.project)
        self.session.set_video_info(self.root / 'video.mp4', fps=30, total_frames=3, width=640, height=480)
        self.session.add_command(EditCommand('set_info_points', {'review_notes': '中文'}))
        self.output = self.root / 'export.csv'

    def run_export(self, frame_range=None):
        snapshot, _ = self.session.prepare_save(self.output, force_full=True)
        worker = AnnotationSaveWorker(snapshot, self.output,
            [dict(time='now', op='set_info_points', details='中文', undone=False)],
            '{"review_notes":"中文","capture_frame":2,"hive_x_px":100,"hive_y_px":200}',
            '[{"type":"capture","start":2,"end":2}]', '',
            dict(enabled=True, anchor_count=1, keyframes={1: [(0, 0)], 3: [(4, 6)]},
                 keyframes_text='{"enabled":true,"keyframes":{"1":[[0,0]],"3":[[4,6]]}}'),
            frame_range=frame_range)
        errors, results = [], []
        worker.failed.connect(errors.append)
        worker.finished.connect(results.append)
        worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        return snapshot, results[0]

    def test_full_export_keeps_public_columns_metadata_and_removes_legacy_log(self):
        before = self.project.read_bytes()
        log = self.root / 'export_edit_log.txt'
        log.write_text('source_csv=result.sqlite\nedited_csv=export.csv\nhistory_count=1\nhistory_json={}\n',
                       encoding='utf-8')
        snapshot, result = self.run_export()
        self.assertEqual(result, (self.output, None, self.root / 'export.metadata.json'))
        self.assertEqual(self.output.read_bytes()[:3], b'\xef\xbb\xbf')
        frame = pd.read_csv(self.output, encoding='utf-8-sig', dtype=str, keep_default_na=False)
        self.assertEqual(frame['custom_text'].tolist(), ['001', '', 'a,b'])
        self.assertEqual(json.loads(frame['custom_json'].iloc[2]), {'中文': [2]})
        self.assertTrue(all(not c.startswith('_') for c in frame))
        self.assertEqual(frame.raw_track_id.tolist(), ['7', '7', '7'])
        self.assertEqual(frame.raw_det_index.tolist(), ['0', '0', '0'])
        self.assertEqual(frame.camera_motion_dx.tolist(), ['0', '2', '4'])
        self.assertEqual(json.loads(frame.info_video.iloc[0])['size'], [640, 480])
        self.assertEqual(json.loads(frame.info_points.iloc[0])['review_notes'], '中文')
        self.assertEqual(frame.info_points.iloc[1], '')
        meta = json.loads(result[2].read_text(encoding='utf-8'))
        self.assertNotIn('raw_cache', meta)
        self.assertNotIn('raw_storage', meta)
        self.assertFalse(log.exists())
        self.assertEqual(self.session.last_saved_path, self.project)
        self.assertTrue(self.session.dirty)
        self.assertEqual(self.project.read_bytes(), before)
        self.assertEqual(snapshot.last_saved_path, self.project)
        reopened = V5AnnotationSession()
        reopened.boutlist_path = self.root / 'missing.csv'
        reopened.load_annotation(self.output)
        self.assertEqual(len(reopened.working_df), 3)
        self.assertEqual(reopened.working_info_points['review_notes'], '中文')
        self.assertEqual(reopened.working_capture_frame, 2)
        self.assertEqual(reopened.working_hive_x_px, 100)

    def test_export_skips_gaps_between_analysis_intervals(self):
        self.run_export(((1, 1), (3, 3)))
        self.assertEqual(pd.read_csv(self.output)['frame'].tolist(), [1, 3])

    def test_empty_export_roundtrips_metadata(self):
        self.session.add_command(EditCommand('delete', dict(track_id=1, ranges=[(1, 3)])))
        self.run_export()
        self.assertTrue(pd.read_csv(self.output).empty)
        reopened = V5AnnotationSession()
        reopened.boutlist_path = self.root / 'missing.csv'
        reopened.load_annotation(self.output)
        self.assertTrue(reopened.working_df.empty)
        self.assertEqual(reopened.total_frames, 3)
        self.assertEqual(reopened.width, 640)
        self.assertEqual(reopened.working_info_points['review_notes'], '中文')
        self.assertEqual(reopened.working_info_events, [dict(type='capture', start=2, end=2)])

    def test_embedded_metadata_roundtrip_without_sidecar(self):
        from core.markers import HIVE_REFERENCE, marker_coordinate, marker_value

        position = dict(x=-25, y=17, frame=2)
        values = {
            'markers': {'origin': position, 'hive': HIVE_REFERENCE, 'location': dict(x=30, y=45, frame=3)},
            'marker_types': [dict(key='location', enabled=True, name='入口', kind='coordinate',
                                  style={'fill': '#15899f', 'size': 18, 'symbol': '入口'})],
            'review_notes': '中文备注',
        }
        self.session.metadata.update(annotation_file='stale.sqlite', detection_file='legacy.sqlite', verify_types=[{'key': 'my_verdict'}], my_verdict='1')
        self.session.base_df['source_annotation_path'] = ['clip_a.csv', 'clip_b.csv', 'clip_a.csv']
        self.session.rebuild()
        self.session.add_command(EditCommand('set_info_points', {'values': values}))
        self.session.add_command(EditCommand('set_info_events', {'events': [dict(type='alarm', start=1, end=2)]}))
        self.session.add_command(EditCommand('set_capture', {'capture_frame': 2}))
        self.session.add_command(EditCommand('set_scale', {'scale_px_per_cm': 12.75}))
        saved = self.session.export_legacy_csv(self.output)[2]
        metadata = json.loads(saved.read_text(encoding='utf-8'))
        self.assertNotIn('annotation_file', metadata)
        self.assertNotIn('detection_file', metadata)
        standalone = self.root / 'standalone.csv'
        standalone.write_bytes(self.output.read_bytes())
        reopened = V5AnnotationSession()
        reopened.boutlist_path = self.root / 'missing.csv'
        reopened.load_annotation(standalone)
        self.assertEqual(marker_coordinate(reopened, 'hive'), position)
        self.assertEqual(marker_value(reopened, 'hive'), HIVE_REFERENCE)
        self.assertEqual(reopened.working_info_points['marker_types'], values['marker_types'])
        self.assertEqual(reopened.working_info_points['review_notes'], values['review_notes'])
        self.assertEqual(reopened.working_capture_frame, 2)
        self.assertEqual(reopened.annotation_metadata['scale_calibration'], 12.75)
        self.assertEqual(reopened.scale_px_per_cm, 12.75)
        self.assertEqual(reopened.working_info_events, [dict(type='alarm', start=1, end=2)])
        self.assertNotIn('my_verdict', reopened.annotation_metadata)
        self.assertEqual(reopened.working_df['source_annotation_path'].tolist(), ['clip_a.csv', 'clip_b.csv', 'clip_a.csv'])

    def test_segment_export_is_inclusive_and_keeps_original_frames(self):
        self.run_export((2, 3))
        self.assertEqual(pd.read_csv(self.output).frame.tolist(), [2, 3])
        self.assertEqual(self.session.working_df.frame.tolist(), [1, 2, 3])

    def test_write_failure_preserves_existing_csv_and_removes_owned_temps(self):
        self.output.write_text('existing', encoding='utf-8')
        snapshot, _ = self.session.prepare_save(self.output, force_full=True)
        with patch.object(pd.DataFrame, 'to_csv', side_effect=OSError('disk write failed')):
            with self.assertRaisesRegex(OSError, 'disk write failed'):
                snapshot.export_legacy_csv(self.output)
        self.assertEqual(self.output.read_text(encoding='utf-8'), 'existing')
        self.assertEqual(list(self.root.glob('*.tmp')), [])
        self.assertFalse(self.output.with_suffix('.metadata.json').exists())

    def test_second_replace_failure_restores_the_old_export_pair(self):
        import os

        csv, _, sidecar = self.session.export_legacy_csv(self.output)
        original = {p: p.read_bytes() for p in (csv, sidecar)}
        replace = os.replace

        def fail_sidecar(source, target):
            if target == sidecar:
                raise OSError('sidecar replace failed')
            return replace(source, target)

        with patch('core.csv_snapshot.os.replace', side_effect=fail_sidecar):
            with self.assertRaisesRegex(OSError, 'sidecar replace failed'):
                self.session.export_legacy_csv(self.output)
        self.assertEqual({p: p.read_bytes() for p in (csv, sidecar)}, original)
        self.assertFalse(list(self.root.glob('*.tmp')))
        self.assertFalse(list(self.root.glob('*.bak')))

    def test_registered_export_adds_coordinates_qc_and_bound_metadata(self):
        import importlib.util

        reader_path = Path(__file__).resolve().parents[1] / 'examples' / 'analysis_example' / 'utils' / 'readers.py'
        spec = importlib.util.spec_from_file_location('registered_reader_check', reader_path)
        reader = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reader)
        self.session.add_command(EditCommand('set_scale_calibration', dict(scale_calibration={
            'type': 'affine', 'geometry_engine_version': 'plane-v2', 'mean': 10.,
            'matrix_px_to_cm': [[.1, 0, 0], [0, .1, 0], [0, 0, 1]],
            'measurement_roi_px': [[0, 0], [12, 0], [12, 30], [0, 30]],
        })))
        csv, _, sidecar = self.session.export_legacy_csv(self.output, registered=True)
        table = pd.read_csv(csv)
        self.assertNotIn('x_cm', table)
        self.assertEqual(table.metric_status.tolist(), ['valid', 'valid', 'outside_measurement_domain'])
        self.assertAlmostEqual(table.registered_x_cm.iloc[1], 1.2)
        self.assertTrue(pd.isna(table.registered_x_cm.iloc[2]))
        consumed = reader.load_trajectory(csv)
        self.assertEqual(consumed.coordinate_unit.unique().tolist(), ['cm'])
        self.assertEqual(consumed.point_valid.tolist(), [True, True, False])
        old = sidecar.read_bytes()
        self.session.export_legacy_csv(self.output, registered=True)
        sidecar.write_bytes(old)
        with self.assertRaisesRegex(ValueError, 'different exports'):
            reader.load_trajectory(csv)
        with self.assertRaisesRegex(ValueError, 'different exports'):
            self.session.load_annotation(csv)

    def test_sparse_snapshot_cannot_be_exported_as_full_csv(self):
        self.session._full_save_generation = 0
        self.session._source_provenance_needs_upgrade = False
        snapshot, _ = self.session.prepare_save(self.project)
        self.assertEqual(snapshot.save_mode, 'delta')
        with self.assertRaisesRegex(ValueError, 'full annotation snapshot'):
            snapshot.export_legacy_csv(self.output)


class SaveFormatDialogTests(unittest.TestCase):
    setUp = save_test_support.IncrementalSaveUiTests.setUp
    dialog_fake = save_test_support.IncrementalSaveUiTests.dialog_fake

    def test_save_as_default_name_has_timestamp_and_csv_filter(self):
        from ui.operations.file import OperationsFileMixin
        fake = self.dialog_fake()
        fake.save_target_only = False
        fake.settings.value = lambda key, default=None: default
        with patch('ui.operations.file.time.strftime', return_value='20261008_123456'), \
             patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(self.path.with_suffix('.csv')), 'Legacy CSV (*.csv)')) as choose:
            with self.assertRaisesRegex(RuntimeError, 'destination chosen'):
                OperationsFileMixin.save_annotations_as(fake)
        self.assertEqual(Path(choose.call_args.args[2]).name, 'result_annotations_20261008_123456.sqlite')
        self.assertIn('Legacy CSV (*.csv)', choose.call_args.args[3])
        self.assertEqual(fake.chosen, str(self.path.with_suffix('.csv')))

    def test_csv_filter_changes_default_sqlite_suffix(self):
        from ui.operations.file import OperationsFileMixin
        fake = self.dialog_fake()
        with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(self.path), 'Legacy CSV (*.csv)')):
            with self.assertRaisesRegex(RuntimeError, 'destination chosen'):
                OperationsFileMixin.save_annotations_as(fake)
        self.assertEqual(fake.chosen, str(self.path.with_suffix('.csv')))

    def test_save_first_conversion_default_has_no_timestamp(self):
        from ui.operations.file import OperationsFileMixin
        fake = self.dialog_fake()
        fake.save_target_only = False
        fake.settings.value = lambda key, default=None: default
        fake.session.last_saved_path = None
        fake.session.annotation_path = self.path.with_suffix('.csv')
        with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(self.path), '')) as choose:
            with self.assertRaisesRegex(RuntimeError, 'destination chosen'):
                OperationsFileMixin.save_current_annotations(fake)
        self.assertEqual(Path(choose.call_args.args[2]).name, 'result_annotations.sqlite')
        self.assertNotIn('Legacy CSV', choose.call_args.args[3])


class LegacyCsvGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_csv_save_as_does_not_retarget_or_mark_current_project_saved(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtTest import QTest
        from ui.window import MainWindow
        import time
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project, output = root / 'result.sqlite', root / 'export.csv'
            with ResultStore(project) as store:
                store.save(rows())
            with patch('ui.window.SETTINGS_INI_PATH', root / 'settings.ini'), \
                 patch('app.config.SETTINGS_INI_PATH', root / 'settings.ini'), \
                 patch('ui.window.DEFAULT_RECOVERY_DIR', root / 'recovery'), \
                 patch('ui.recovery.DEFAULT_RECOVERY_DIR', root / 'recovery'):
                window = MainWindow()
                try:
                    window.recovery_debounce_timer.stop()
                    window.session.load_annotation(project)
                    window.session.add_command(EditCommand('update_box', dict(track_id=1, frame=1, box=dict(x=80, y=20, w=5, h=6))))
                    before = project.read_bytes()
                    with patch.object(window, 'defer_until_picture_index', return_value=False), \
                         patch.object(window, 'show_review_verification_dialog', return_value=True), \
                         patch.object(window, 'finish_tracking', return_value=True), \
                         patch.object(window, 'prompt_update_boutlist_fields') as prompt, \
                         patch.object(window, 'schedule_recovery_snapshot'), \
                         patch.object(window.session, 'mark_saved') as marked, \
                         patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(output), 'Legacy CSV (*.csv)')), \
                         patch('ui.operations.file.QMessageBox.information'), \
                         patch('ui.operations.file.QMessageBox.critical') as failed:
                        window.save_btn.click()
                        deadline = time.monotonic() + 10
                        while window.annotation_save_thread is not None and time.monotonic() < deadline:
                            self.app.processEvents()
                            QTest.qWait(10)
                        self.app.processEvents()
                        self.assertIsNone(window.annotation_save_thread)
                        failed.assert_not_called()
                        marked.assert_not_called()
                        prompt.assert_not_called()
                        self.assertTrue(window.session.dirty)
                        self.assertEqual(window.session.last_saved_path, project)
                        self.assertEqual(project.read_bytes(), before)
                        self.assertTrue(output.exists())
                        self.assertEqual(pd.read_csv(output).loc[lambda d: d.frame.eq(1), 'x'].iloc[0], 80)
                        self.assertTrue(window.save_btn.isEnabled())
                        self.assertTrue(window.save_current_btn.isEnabled())
                        QTest.qWait(200)
                finally:
                    window.session.dirty = False
                    window.close()
                    window.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    self.app.processEvents()
