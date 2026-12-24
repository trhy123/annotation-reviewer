from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core.annotation_store import ResultStore, load_annotations
from core.reviewer_core import EditCommand, V5AnnotationSession
from workers.annotation_save import AnnotationSaveWorker
from test_annotation_store import rows


class IncrementalSaveUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'result.sqlite'
        with ResultStore(self.path) as store:
            store.save(rows())
        self.session = V5AnnotationSession()
        self.session.load_annotation(self.path)

    def test_worker_uses_frozen_sparse_rows_and_compact_metadata(self):
        uid = self.session.working_df['_review_uid'].iloc[0]
        self.session.add_command(EditCommand('update_box', dict(track_id=1, uid=uid, box=dict(x=70, y=20, w=8, h=8))))
        snapshot, token = self.session.prepare_save(self.path)
        self.assertEqual(snapshot.save_mode, 'delta')
        self.assertLess(len(snapshot.working_df), len(self.session.working_df))
        worker = AnnotationSaveWorker(snapshot, self.path, [], '{"review_notes":"saved"}', '[]', '', {})
        failures = []
        worker.failed.connect(failures.append)
        # A prepared worker must never deep-copy the live full dataframe.
        with patch.object(self.session.working_df, 'copy', side_effect=AssertionError('full copy')):
            worker.run()
        self.assertEqual(failures, [])
        self.session.mark_saved(token, snapshot.saved_store_revision, self.path)
        loaded, meta = load_annotations(self.path)
        self.assertEqual(len(loaded), 3)
        self.assertEqual(loaded.loc[loaded._review_uid.eq(uid), 'x'].iloc[0], 70)
        self.assertEqual(meta['info_points']['review_notes'], 'saved')

    def test_save_refreshes_existing_top_level_points_and_omits_self_path(self):
        with ResultStore(self.path) as store, store.db:
            store.set_metadata({'capture_frame': 1, 'annotation_file': 'previous.sqlite'})
        session = V5AnnotationSession()
        session.load_annotation(self.path)
        session.add_command(EditCommand('set_capture', {'capture_frame': 2}))
        session.save_edited_as(self.path)
        _, metadata = load_annotations(self.path)
        self.assertEqual(metadata['capture_frame'], 2)
        self.assertEqual(metadata['info_points']['capture_frame'], 2)
        self.assertNotIn('annotation_file', metadata)

    def test_metadata_only_save_records_legacy_origin_explicitly(self):
        with ResultStore(self.path) as store, store.db:
            store.set_metadata({'nest_x_px': 27, 'nest_y_px': 12, 'hive_reference_frame': 2})
        self.session.load_annotation(self.path)
        self.session.add_command(EditCommand('set_capture', {'capture_frame': 3}))
        self.session.save_edited_as(self.path)
        _, metadata = load_annotations(self.path)
        self.assertEqual(metadata['info_points']['axis_origin'], dict(x=27, y=12, frame=2))

    def test_compact_existing_project_keeps_rows_and_clears_history_without_full_save(self):
        self.session.add_command(EditCommand('update_box', dict(track_id=1, ranges=[(1, 1)], box=dict(x=42.))))
        self.session.save_edited_as(self.path)
        self.session.add_command(EditCommand('update_box', dict(track_id=1, ranges=[(1, 1)], box=dict(x=43.))))
        snapshot, _ = self.session.prepare_save(self.path, compact=True)
        self.assertEqual(snapshot.save_mode, 'delta')
        self.assertLess(len(snapshot.working_df), len(self.session.working_df))
        snapshot.save_edited_as(self.path, copy_working=False)
        loaded, _ = load_annotations(self.path)
        self.assertEqual(len(loaded), len(self.session.working_df))
        self.assertEqual(loaded.loc[loaded.frame.eq(1) & loaded.track_id.eq(1), 'x'].iloc[0], 43.)
        with ResultStore(self.path) as store:
            for table in ('history', 'history_commands', 'history_undo', 'manual_edits', 'save_transactions'):
                self.assertEqual(store.db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)

    def test_save_binding_values_into_legacy_string_columns(self):
        import pandas as pd
        from matching.manual_binding_model import ManualBindingModel
        from ui.operations.binding import OperationsBindingMixin

        frame = self.session.working_df
        frame['_bind_derived'] = [True, True, False]
        frame['_bind_manual_track'] = ['A', 'A', '']
        frame['_bind_manual_only'] = [False, True, False]
        frame['_bind_source_track_id'] = [7, float('nan'), float('nan')]
        numeric_columns = ('manual_binding_source_track_id', 'manual_binding_manual_only',
                           'manual_binding_finalized')
        for column in numeric_columns:
            frame[column] = pd.Series(['', '', '12'], index=frame.index, dtype='string')
        model = ManualBindingModel()
        model.finalized_tracks['A'] = ()
        host = SimpleNamespace(session=self.session, manual_binding_model=model)
        self.session.invalidate_incremental_save()
        snapshot, _ = self.session.prepare_save(self.path)
        OperationsBindingMixin.sync_persisted_manual_binding_state(host, frame=snapshot.working_df)
        worker = AnnotationSaveWorker(snapshot, self.path, [], '{}', '[]', '', {})
        failures = []
        worker.failed.connect(failures.append)
        worker.run()
        self.assertEqual(failures, [])
        saved, _ = load_annotations(self.path)
        self.assertEqual(saved[numeric_columns[0]].iloc[0], 7)
        self.assertTrue(pd.isna(saved[numeric_columns[0]].iloc[1]))
        self.assertEqual(saved[numeric_columns[1]].iloc[:2].tolist(), [0, 1])
        self.assertEqual(saved[numeric_columns[2]].iloc[:2].tolist(), [1, 1])
        self.assertEqual(saved.loc[2, list(numeric_columns)].tolist(), ['12', '12', '12'])
        self.assertEqual(frame[numeric_columns[0]].tolist(), ['', '', '12'])

    def test_merge_batch_delta_save_matches_live_result(self):
        command=EditCommand('batch_edit',dict(commands=[
            dict(op='delete',params=dict(track_id=1,ranges=[(2,2)])),
            dict(op='merge',params=dict(source_id=2,target_id=1,ranges=[(1,2)])),
        ]))
        self.session.add_command(command)
        self.assertTrue(self.session.last_incremental)
        snapshot,token=self.session.prepare_save(self.path)
        self.assertEqual(snapshot.save_mode,'delta')
        worker=AnnotationSaveWorker(snapshot,self.path,[],'{}','[]','',{})
        failures=[];worker.failed.connect(failures.append);worker.run()
        self.assertEqual(failures,[])
        loaded,_=load_annotations(self.path)
        expected=self.session.working_df
        columns=['frame','track_id','x','y','w','h']
        self.assertEqual(loaded.set_index('_review_uid')[columns].sort_index().to_dict('index'),
                         expected.set_index('_review_uid')[columns].sort_index().to_dict('index'))

    def test_recent_edits_undo_redo_without_replaying_and_old_history_rebuilds_once(self):
        import copy
        import pandas as pd
        session = self.session
        original = session.working_df.copy()
        commands = [
            EditCommand('update_box', dict(track_id=1, ranges=[(1,1)], box=dict(x=62.))),
            EditCommand('class', dict(track_id=1, ranges=[(1,2)], **{'class':'hornet'})),
            EditCommand('set_id', dict(track_id=1, new_id=7, ranges=[(2,2)])),
            EditCommand('delete', dict(track_id=7, ranges=[(2,2)])),
            EditCommand('set_capture', dict(capture_frame=2)),
        ]
        for command in commands:
            session.add_command(command)
        edited = session.working_df.copy()
        reopened = copy.deepcopy(session)  # Live patches are transient.
        with patch.object(session, 'rebuild', side_effect=AssertionError('full replay')):
            self.assertEqual(session.move_history(len(commands)), list(reversed(commands)))
            pd.testing.assert_frame_equal(session.working_df, original, check_dtype=False)
            self.assertIsNone(session.working_capture_frame)
            self.assertEqual(session.move_history(len(commands), redo=True), commands)
            pd.testing.assert_frame_equal(session.working_df, edited, check_dtype=False)
            self.assertEqual(session.working_capture_frame, 2)
        with patch.object(reopened, 'rebuild', wraps=reopened.rebuild) as rebuild:
            reopened.move_history(len(commands))
            rebuild.assert_called_once()
        pd.testing.assert_frame_equal(reopened.working_df, original, check_dtype=False)

    def test_reviewed_current_store_and_recovery_use_only_matching_incremental_target(self):
        from ui.operations.file import OperationsFileMixin
        fake = self.dialog_fake()
        fake.save_target_only = False
        self.session.metadata['geometry_revision'] = {'source': str(self.path)}
        self.session.video_path = self.path.parent / 'videos' / 'original.mp4'
        uid = self.session.working_df['_review_uid'].iloc[0]
        self.session.add_command(EditCommand('update_box', dict(track_id=1, uid=uid, box=dict(x=70))))
        with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=('', '')) as choose:
            with self.assertRaisesRegex(RuntimeError, 'destination chosen'):
                OperationsFileMixin.save_current_annotations(fake)
            choose.assert_not_called()
            self.assertEqual(fake.chosen, str(self.path))
            recovered = self.session.copy_for_recovery()
            stale = self.session.copy_for_recovery()
            recovered.resume_recovered_save()
            self.assertEqual(recovered.prepare_save(self.path)[0].save_mode, 'delta')
            recovered.save_edited_as(self.path)
            self.assertEqual(load_annotations(self.path)[0].set_index('_review_uid').loc[uid, 'x'], 70)
            stale.resume_recovered_save()
            fake.session = stale
            OperationsFileMixin.save_current_annotations(fake)
            self.assertEqual(Path(choose.call_args.args[2]).parent, self.path.parent)
            with self.assertRaises(ValueError):
                stale.save_edited_as(self.path)
            destination = self.path.with_name('recovered.sqlite')
            self.assertEqual(stale.prepare_save(destination)[0].save_mode, 'full')
            stale.save_edited_as(destination)

    def test_current_save_requests_a_separate_destination_for_a_segment(self):
        from ui.operations.file import OperationsFileMixin
        fake = self.dialog_fake()
        output = self.path.with_name('segment.sqlite')
        with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(output), '')) as choose:
            with self.assertRaisesRegex(RuntimeError, 'destination chosen'):
                OperationsFileMixin.save_current_annotations(fake)
        choose.assert_called_once()
        self.assertEqual(fake.chosen, str(output))

    def test_csv_current_save_requests_sqlite_destination(self):
        from ui.operations.file import OperationsFileMixin
        fake = self.dialog_fake()
        fake.session.last_saved_path = None
        fake.session.annotation_path = self.path.with_suffix('.csv')
        with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(self.path), '')) as choose:
            with self.assertRaisesRegex(RuntimeError, 'destination chosen'):
                OperationsFileMixin.save_current_annotations(fake)
        choose.assert_called_once()
        self.assertEqual(fake.chosen, str(self.path))

    def dialog_fake(self):
        fake = SimpleNamespace(session=self.session, annotation_save_thread=None,
            defer_until_picture_index=lambda name: False, finish_tracking=lambda: True,
            show_review_verification_dialog=lambda **_kwargs: True, save_target_only=True,
            verify_before_save_check=SimpleNamespace(isChecked=lambda: True),
            settings=SimpleNamespace(value=lambda key, default=None: 'true' if key == 'save_csv/target_only' else default),
            clean_annotation_save_stem=lambda: 'result')
        fake.prepare_save_raw_source = lambda path: {}
        def remember(key, value):
            fake.chosen = value
            raise RuntimeError('destination chosen')
        fake.remember_dir = remember
        return fake

    def test_each_save_or_save_as_verifies_once_when_enabled(self):
        from ui.operations.file import OperationsFileMixin
        from unittest.mock import Mock
        output = self.path.with_name('save_copy.sqlite')
        for target_only in (False, True):
            with self.subTest(target_only=target_only):
                fake = self.dialog_fake()
                fake.save_target_only = target_only
                fake.show_review_verification_dialog = Mock(return_value=True)
                with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(output), '')):
                    for save_as in (False, False, True):
                        with self.assertRaisesRegex(RuntimeError, 'destination chosen'):
                            OperationsFileMixin._save_annotations(fake, save_as=save_as)
                self.assertEqual(fake.show_review_verification_dialog.call_count, 3)

    def test_disabled_verification_skips_dialog_and_keeps_project_flags(self):
        from ui.operations.file import OperationsFileMixin
        for save_as in (False, True):
            with self.subTest(save_as=save_as):
                fake = self.dialog_fake()
                fake.verify_before_save_check = SimpleNamespace(isChecked=lambda: False)
                fake.show_review_verification_dialog = lambda: self.fail('verification disabled')
                before = dict(self.session.working_info_points)
                output = str(self.root/'segment.sqlite') if hasattr(self, 'root') else str(self.path.with_name('segment.sqlite'))
                with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(output, 'SQLite result (*.sqlite)')):
                    with self.assertRaisesRegex(RuntimeError, 'destination chosen'):
                        OperationsFileMixin._save_annotations(fake, save_as=save_as)
                self.assertEqual(self.session.working_info_points, before)
                self.assertTrue(fake.save_target_only)


class SaveButtonsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def wait_for_save(self, window):
        from PySide6.QtCore import QEventLoop, QTimer

        if window.annotation_save_thread is not None:
            loop = QEventLoop()
            timeout = QTimer()
            timeout.setSingleShot(True)
            timeout.timeout.connect(loop.quit)
            window.annotation_save_thread.finished.connect(loop.quit)
            timeout.start(10000)
            loop.exec()
        self.app.processEvents()
        self.assertIsNone(window.annotation_save_thread)

    def test_inactive_features_do_not_offer_boutlist_defaults_on_save(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        from test_manual_track_matching import ManualTrackMatchingTests
        from matching.manual_track_matching import ManualAlignment, ManualTrackBundle, match_manual_tracks
        from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS
        import pandas as pd
        with tempfile.TemporaryDirectory() as folder, SettingsRoundtripTests.window(
                self, Path(folder) / 'settings.ini') as w:
            def proposed():
                return w.annotation_save_boutlist_fields(w.saved_match_metadata(),
                                                         w.camera_motion_enable_check.isChecked())

            offsets = dict(trk_reverse=0, frame_offset=0, x_offset=0, y_offset=0)
            annotations = Path(folder) / 'results.sqlite'
            with ResultStore(annotations) as store:
                store.save(rows().iloc[:1].assign(frame=10, track_id=7, x=100., y=120.))
            w.session.load_annotation(annotations)
            w.session.metadata.update(offsets, camera_motion=1, camera_anchor_keyframes={'enabled': True})
            w.selected_boutlist_row_snapshot = {'bout_id': 'B1', 'origin_video_file': 'clip.avi'}
            w.camera_motion_enable_check.setChecked(False)
            self.assertFalse(set(proposed()) & {'camera_motion', 'camera_anchor_keyframes', *MATCH_ALIGNMENT_FIELDS})
            self.assertNotIn('info_events', proposed())
            w.camera_motion_enable_check.setChecked(True)
            self.assertEqual(proposed()['camera_motion'], 1)
            w.camera_motion_enable_check.setChecked(False)

            source = Path(folder) / 'manual.trk'
            track = ManualTrackMatchingTests.manual_point()
            bundle = ManualTrackBundle(source, pd.DataFrame(), [track], ManualAlignment(),
                                       pd.DataFrame(), pd.DataFrame(), {})
            w.finish_manual_prepare(source, offsets, bundle, quiet=True, update_alignment=True)
            self.assertFalse(set(proposed()).intersection(MATCH_ALIGNMENT_FIELDS))
            matches = match_manual_tracks(w.session.working_df, bundle.tracks, bundle.alignment, scale_px_per_cm=50.)
            self.assertFalse(matches.empty)
            w.finish_manual_match(offsets, bundle, matches, bundle.manual_points_by_frame)
            values = proposed()
            self.assertFalse(set(values).intersection(MATCH_ALIGNMENT_FIELDS))
            self.assertNotIn('camera_motion', values)
            w.selected_boutlist_row_snapshot = {'frame_offset': '', 'trk_reverse': '1'}
            self.assertEqual(set(proposed()).intersection(MATCH_ALIGNMENT_FIELDS), {'frame_offset', 'trk_reverse'})

    def test_existing_boutlist_columns_drive_save_without_active_tracking(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        from core.boutlist_fields import MATCH_ALIGNMENT_FIELDS
        with tempfile.TemporaryDirectory() as folder, SettingsRoundtripTests.window(
                self, Path(folder) / 'settings.ini') as w:
            path = Path(folder).resolve() / 'bouts.csv'
            path.write_text('bout_id,stabilize,manual_track_file,shift,x_offset\n'
                            'B1,1,old.trk,12,\n', encoding='utf-8')
            w._boutlist_field_mapping.update(camera_motion='stabilize', frame_offset='shift', x_offset='x_offset')
            w.default_boutlist_edit.setText(str(path))
            w.camera_motion_enable_check.setChecked(False)
            w.match_shift_spin.setValue(7)
            self.assertIsNone(w.manual_track_path)
            def proposed():
                return w.annotation_save_boutlist_fields(w.saved_match_metadata(), False)
            self.assertEqual(proposed()['camera_motion'], 0)
            w.selected_boutlist_path = path
            w.selected_boutlist_row_index = 0
            w.selected_boutlist_row_snapshot = w.read_mapped_boutlist(path).iloc[0].to_dict()
            values = proposed()
            self.assertEqual(values['camera_motion'], 0)
            self.assertEqual(set(values).intersection(MATCH_ALIGNMENT_FIELDS), {'frame_offset', 'x_offset'})
            self.assertEqual((values['frame_offset'], values['x_offset']), (7, 0))
            before = path.read_bytes()
            with patch.object(w, 'confirm_boutlist_update', return_value=False) as ask:
                self.assertFalse(w.prompt_update_boutlist_fields(values, reason='test', include_empty=True))
                changes = ask.call_args.args[-1]
                self.assertIn('stabilize (camera_motion)', changes)
                self.assertIn('shift (frame_offset)', changes)
                self.assertNotIn('y_offset', changes)
            self.assertEqual(path.read_bytes(), before)
            # Even an unmapped keyframe column signals use of camera motion.
            path.write_text('bout_id,camera_anchor_keyframes,manual_track_file\nB1,{},old.trk\n', encoding='utf-8')
            w._boutlist_field_mapping['camera_anchor_keyframes'] = ''
            w.selected_boutlist_row_snapshot = w.read_mapped_boutlist(path).iloc[0].to_dict()
            values = proposed()
            self.assertEqual(values['camera_motion'], 0)
            self.assertNotIn('camera_anchor_keyframes', values)
            self.assertFalse(set(values).intersection(MATCH_ALIGNMENT_FIELDS))

    def test_saved_paths_are_selectable_and_scroll_horizontally(self):
        from PySide6.QtCore import QPoint, QPointF, Qt, QTimer
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtWidgets import QPlainTextEdit
        from ui.widgets import QMessageBox
        path = 'C:/' + 'long recording name/' * 20 + 'result.sqlite'
        observed = []

        def inspect():
            dialog = self.app.activeModalWidget()
            try:
                field = dialog.findChild(QPlainTextEdit)
                bar = field.horizontalScrollBar()
                self.app.sendEvent(field.viewport(), QWheelEvent(
                    QPointF(20, 8), QPointF(20, 8), QPoint(), QPoint(0, -120),
                    Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
                field.selectAll()
                observed.append((field.textCursor().selectedText(), field.isReadOnly(), bar.isVisible(),
                                 bar.value() > 0, field.verticalScrollBar().maximum(), dialog.width() < 700))
            finally:
                dialog.button(QMessageBox.Ok).click()

        QTimer.singleShot(50, inspect)
        QMessageBox.information(None, 'Saved', 'Saved', paths=[path])
        self.assertEqual(observed, [(path, True, True, True, 0, True)])

    def test_first_save_after_inference_keeps_video_only_bout_and_asks_for_path(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            video = root / 'videos' / 'clip.avi'
            video.parent.mkdir()
            video.touch()
            source = root / 'temporary.sqlite'
            target = video.with_suffix('.sqlite')
            with ResultStore(source) as store:
                store.save(rows())
            bouts = root / 'bouts.csv'
            bouts.write_text('bout_id,origin_video_file\n17,videos/clip.avi\n', encoding='utf-8')
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as w, \
                    patch.object(w, 'show_frame'), patch.object(w, 'defer_until_picture_index', return_value=False), \
                    patch('ui.operations.file.QMessageBox.critical') as failed, \
                    patch('ui.operations.file.QMessageBox.information') as receipt:
                w.verify_before_save_check.setChecked(False)
                w.session.video_path = video
                w.selected_boutlist_path = w.session.boutlist_path = bouts
                w.selected_boutlist_row_index = 0
                w.selected_boutlist_row_snapshot = w.read_mapped_boutlist(bouts).iloc[0].to_dict()
                w._bout_is_open = True
                w.load_inferred_annotations(source)
                failed.assert_not_called()
                self.assertEqual(w.selected_boutlist_row_index, 0)
                w.settings.setValue('paths/last_save_dir', str(root))
                with patch('ui.operations.file.QFileDialog.getSaveFileName',
                           side_effect=[('', ''), (str(target), '')]) as choose, \
                        patch.object(w, 'confirm_boutlist_update', return_value=True) as ask:
                    w.save_current_annotations()
                    self.assertFalse(target.exists())
                    ask.assert_not_called()
                    self.assertEqual(Path(choose.call_args.args[2]).parent, video.parent)
                    w.save_current_annotations()
                    self.wait_for_save(w)
                    QTest.qWait(550)
                    failed.assert_not_called()
                    self.assertTrue(target.is_file())
                    self.assertEqual(w.session.last_saved_path, target)
                    self.assertEqual(bouts.read_text(encoding='utf-8-sig').splitlines()[0],
                                     'bout_id,origin_video_file,annotation_file')
                    self.assertTrue(ask.called)
                    self.assertEqual(w.resolve_annotation_from_boutlist(
                        w.read_mapped_boutlist(bouts).iloc[0]['annotation_file'], bouts), target)
                    receipt.assert_called_once()
                    before = bouts.read_bytes()
                    ask.reset_mock()
                    ask.return_value = False
                    w.save_current_annotations()
                    self.wait_for_save(w)
                    QTest.qWait(550)
                    self.assertEqual(choose.call_count, 2)
                    self.assertTrue(ask.called)
                    self.assertEqual(bouts.read_bytes(), before)

    def test_review_pair_never_draws_new_annotations_over_previous_video(self):
        from test_settings_roundtrip import SettingsRoundtripTests
        from ui.review_queue import open_documents

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, video = root.resolve() / 'compact.sqlite', root.resolve() / 'paired.mp4'
            video.touch()
            with ResultStore(source) as store:
                store.save(rows(), compact=True)
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as w, \
                    patch.object(w, 'configured_boutlist_path', return_value=None), \
                    patch.object(w, 'schedule_recovery_snapshot'), \
                    patch('ui.operations.file.QMessageBox.critical') as failed:
                w.session.video_path = root / 'previous.mp4'
                w.canvas.set_video_dimensions(1920, 1080)
                w.canvas.zoom = 2.
                w.show_calibration_page(w.scale_tab_widget)
                rendered = []

                def attach(path, **kwargs):
                    self.assertIsNone(w.canvas.picture_size)
                    self.assertIsNone(w.canvas.metric_plane)
                    self.assertEqual(w.canvas.zoom, 1.)
                    w.session.video_path = path

                def draw(*args, **kwargs):
                    if w.session.annotation_path == source:
                        rendered.append(w.session.video_path)

                with patch.object(w, 'load_video', side_effect=attach), \
                        patch.object(w, '_show_frame', side_effect=draw):
                    self.assertTrue(open_documents(w, source, video))
                failed.assert_not_called()
                self.assertEqual(set(rendered), {video.resolve()})

    def test_sparse_display_styles_reset_and_resave(self):
        from core.display_settings import PROJECT_DISPLAY_STYLE_KEY as key
        from test_settings_roundtrip import SettingsRoundtripTests
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'sparse.sqlite'
            with ResultStore(path) as store:
                store.save(rows())
            with SettingsRoundtripTests.window(self, Path(folder)/'settings.ini') as w, \
                 patch.object(w, 'configured_boutlist_path', return_value=None), \
                 patch.object(w, 'prompt_update_boutlist_fields'), \
                 patch.object(w, 'schedule_recovery_snapshot'), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                def save():
                    w.save_current_annotations()
                    self.wait_for_save(w)
                    failed.assert_not_called()
                    self.assertFalse(w.session.dirty)
                    return load_annotations(path)[1].get(key, {})
                w.verify_before_save_check.setChecked(False)
                w.box_thickness_spin.setValue(3)
                w.save_display_settings(scope='Box')
                w.metric_grid_opacity_spin.setValue(33)
                w.load_annotation(path, auto_open_video=False)
                self.assertFalse(w.session.dirty)
                self.assertEqual(save(), {})
                w.box_thickness_spin.setValue(5)
                self.assertEqual(save()['global'], {'display/box_line': '5.000'})
                w.load_annotation(path, auto_open_video=False)
                self.assertEqual(w.metric_grid_opacity_spin.value(), 33)
                self.assertEqual(w.box_thickness_spin.value(), 5)
                self.assertFalse(w.session.dirty)
                self.assertEqual(save()['global'], {'display/box_line': '5.000'})
                w.metric_grid_opacity_spin.setValue(46)
                w.settings_scope_combo.setCurrentText('Box')
                w.reset_display_settings_btn.click()
                self.assertEqual(w.box_thickness_spin.value(), 3)
                self.assertTrue(w.session.dirty)
                self.assertEqual(save()['global'], {'display/metric_grid_opacity_percent': 46, 'display/metric_grid_alpha': 117})
                w.settings_scope_combo.setCurrentText('Metric grid')
                w.reset_display_settings_btn.click()
                self.assertFalse(w.session.dirty)
                self.assertEqual(save(), {})

    def test_sqlite_display_styles_follow_the_saved_project(self):
        from PySide6.QtGui import QColor
        from core.display_settings import PROJECT_DISPLAY_STYLE_KEY
        from PySide6.QtCore import Qt
        from test_settings_roundtrip import SettingsRoundtripTests

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, legacy, copy = (root / name for name in ('style.sqlite', 'legacy.sqlite', 'copy.sqlite'))
            detections = rows()
            detections.loc[0, 'track_id'] = 2
            for path in (source, legacy):
                with ResultStore(path) as store:
                    store.save(detections)
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as window, \
                 patch.object(window, 'configured_boutlist_path', return_value=None), \
                 patch.object(window, 'prompt_update_boutlist_fields'), \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.verify_before_save_check.setChecked(False)
                initial_box = window.box_thickness_spin.value()
                window.load_annotation(source, auto_open_video=False)
                failed.assert_not_called()

                window.box_thickness_spin.setValue(2.5)
                window.refresh_settings_dirty_state()
                self.assertTrue(window.session.dirty)
                window.box_thickness_spin.setValue(initial_box)
                window.refresh_settings_dirty_state()
                self.assertFalse(window.session.dirty)

                window.box_thickness_spin.setValue(2.5)
                window.metric_grid_opacity_spin.setValue(43)
                window.before_start_width_spin.setValue(7.5)
                window.set_camera_marker_state(2)
                window.set_camera_canvas_mode('fixed_canvas', refresh=False)
                window.before_all_trail_btn.setChecked(False)
                window.before_persistent_trail_edit.setText('1')
                window.color_controls.peak.setValue(400)
                window.overlay_gpu_geometry_check.setChecked(False)
                window.overlay_packet_prefetch_frames_spin.setValue(7)
                window.export_selection.update(range_text='1-2', frame_rect=(61, 49, 25, 42))
                window.export_hud_positions = {'frame': [.25, .7]}
                window.hud_checks['camera'].setChecked(False)
                window.selected_track_ids = {1}
                with patch('ui.data.display.QColorDialog.getColor', return_value=QColor(35, 83, 171)):
                    window.change_selected_id_color()
                window.refresh_settings_dirty_state()
                self.assertTrue(window.session.dirty)
                self.assertNotIn(PROJECT_DISPLAY_STYLE_KEY, load_annotations(source)[1])
                window.save_current_annotations()
                self.wait_for_save(window)
                failed.assert_not_called()
                saved_rows, meta = load_annotations(source)
                self.assertFalse(window.session.dirty)
                # SQLite saves project styles independently of the user's INI defaults.
                self.assertIn('View Geometry', window.unsaved_settings_groups)
                self.assertIn('Box', window.unsaved_settings_groups)
                styles = meta[PROJECT_DISPLAY_STYLE_KEY]
                self.assertEqual(styles['id_colors'], {'1': [35, 83, 171]})
                self.assertEqual(styles['manual_id_colors'], {})
                self.assertEqual(float(styles['global']['display/box_line']), 2.5)
                self.assertEqual(styles['global']['display/metric_grid_opacity_percent'], 43)
                self.assertEqual(float(styles['global']['display/trail_before_start_width']), 7.5)
                self.assertNotIn('decoder/ffmpeg_path', styles['global'])
                columns = ['frame', 'track_id', 'x', 'y', 'w', 'h']
                self.assertEqual(saved_rows[columns].to_dict('records'), detections[columns].to_dict('records'))

                with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(copy), '')):
                    window.save_annotations_as()
                self.wait_for_save(window)
                failed.assert_not_called()
                self.assertEqual(load_annotations(copy)[1][PROJECT_DISPLAY_STYLE_KEY], styles)

                window.playback_no_drop_check.click()
                window.load_annotation(legacy, auto_open_video=False)
                self.assertIsNone(window.export_selection['frame_rect'])
                self.assertFalse(window.export_hud_positions)
                self.assertEqual(window.before_persistent_trail_edit.text(), '')
                self.assertEqual(window.box_thickness_spin.value(), 2.5)
                self.assertEqual(window.metric_grid_opacity_spin.value(), 43)
                self.assertFalse(window.hud_checks['camera'].isChecked())
                self.assertEqual(window.id_color_overrides, {})
                self.assertFalse(window.session.dirty)

                window.session.metadata[PROJECT_DISPLAY_STYLE_KEY] = {'global': {'display/box_line': 4.}}
                window.restore_project_display_styles()
                self.assertEqual(window.box_thickness_spin.value(), 4.)
                self.assertEqual(window.metric_grid_opacity_spin.value(), 43)

                window.load_annotation(copy, auto_open_video=False)
                failed.assert_not_called()
                self.assertEqual(window.box_thickness_spin.value(), 2.5)
                self.assertEqual(window.metric_grid_opacity_spin.value(), 43)
                self.assertEqual(window.before_start_width_spin.value(), 7.5)
                self.assertEqual(window.camera_motion_marker_check.checkState().value, 2)
                self.assertEqual(window.camera_canvas_mode(), 'fixed_canvas')
                self.assertIn(1, window.persistent_before_trail_ids)
                self.assertEqual(window.color_controls.peak.value(), 400)
                self.assertFalse(window.overlay_gpu_geometry_check.isChecked())
                self.assertEqual(window.overlay_packet_prefetch_frames_spin.value(), 7)
                self.assertEqual(window.export_selection['range_text'], '1-2')
                self.assertEqual(window.export_selection['frame_rect'], (61, 49, 25, 42))
                self.assertEqual(window.export_hud_positions, {'frame': [.25, .7]})
                self.assertFalse(window.hud_checks['camera'].isChecked())
                self.assertFalse(window.camera_motion_hud_check.isChecked())
                self.assertEqual(window.id_color_overrides, {1: (35, 83, 171)})
                self.assertEqual(window.playback_frame_policy(), 'complete')
                self.assertFalse(window.session.dirty)
                window.compact_save_check.setCheckState(Qt.CheckState.Checked)
                window.save_current_annotations()
                self.wait_for_save(window)
                failed.assert_not_called()
                compact = load_annotations(copy)[1]
                self.assertNotIn(PROJECT_DISPLAY_STYLE_KEY, compact)
                self.assertNotIn('hud_scale', compact.get('camera_anchor_keyframes', {}))
                for row in compact['info_points'].get('marker_types', []):
                    self.assertNotIn('style', row)

    def test_file_name_only_edit_saves_and_reopens(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QMessageBox
        from test_settings_roundtrip import SettingsRoundtripTests

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'named.sqlite'
            with ResultStore(project) as store:
                store.save(rows(), metadata_values={'bout_id': 'previous'})
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as window, \
                 patch.object(window, 'configured_boutlist_path', return_value=None), \
                 patch.object(window, 'prompt_update_boutlist_fields'), \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch.object(window, 'schedule_overlay_snapshot_rebuild'), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.session.boutlist_path = root / 'no-boutlist.csv'
                window.verify_before_save_check.setChecked(False)
                window._boutlist_field_mapping['bout_id'] = 'bout_id'
                window.load_annotation(project, auto_open_video=False)
                window.command_mode_tabs.setCurrentWidget(window.file_tab_widget)
                self.assertEqual(window.unit_name_label.text(), 'bout_id:')
                for mode in (Qt.CheckState.Unchecked, Qt.CheckState.PartiallyChecked, Qt.CheckState.Checked):
                    with self.subTest(mode=mode):
                        name = f'00012345678901234567890{mode.value}'
                        window.unit_name_edit.setText(name)
                        window.unit_name_apply_btn.click()
                        self.assertTrue(window.session.dirty)
                        window.compact_save_check.setCheckState(mode)
                        window.save_current_annotations()
                        self.wait_for_save(window)
                        saved_rows, metadata = load_annotations(project)
                        self.assertEqual(saved_rows.frame.tolist(), rows().frame.tolist())
                        self.assertEqual(metadata['bout_id'], name)
                        self.assertEqual(metadata['info_points']['bout_id'], name)

                        # Keep the annotation's name when its Boutlist entry still has the old one.
                        with patch('ui.operations.metadata.QMessageBox.question', return_value=QMessageBox.No):
                            window.load_annotation(project, {'bout_id': 'previous'}, auto_open_video=False)
                        failed.assert_not_called()
                        self.assertEqual(window.unit_name_edit.text(), name)
                        self.assertIn(name, window.windowTitle())

    def test_standalone_marker_edits_survive_save_and_reopen(self):
        from PySide6.QtCore import Qt
        from core.markers import HIVE_REFERENCE, default_marker_types, marker_coordinate, marker_value
        from test_settings_roundtrip import SettingsRoundtripTests

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'result.sqlite'
            with ResultStore(project) as store:
                store.save(rows(), metadata_values={
                    'info_points': {'hive_x_px': 12, 'hive_y_px': 14, 'hive_reference_frame': 1},
                    'info_video': {'total_frames': 3},
                })
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as window, \
                 patch.object(window, 'configured_boutlist_path', return_value=None), \
                 patch.object(window, 'prompt_update_boutlist_fields'), \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch.object(window, 'schedule_overlay_snapshot_rebuild'), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.session.boutlist_path = root / 'no-boutlist.csv'
                window.verify_before_save_check.setChecked(False)
                window.marker_types = default_marker_types() + [
                    dict(key='checkpoint', name='', kind='frame', tip='', enabled=True, style={}),
                ]
                window.load_annotation(project, auto_open_video=False)
                expected_origin = dict(x=-7, y=26, frame=2)
                expected_hive = dict(x=3, y=18, frame=1)
                changes = (
                    (Qt.CheckState.Unchecked, 'origin', expected_origin),
                    (Qt.CheckState.PartiallyChecked, 'hive', expected_hive),
                    (Qt.CheckState.Checked, 'checkpoint', 3),
                    (Qt.CheckState.Unchecked, 'review_notes', 'Checked the clip'),
                )
                for mode, key, value in changes:
                    with self.subTest(marker=key, mode=mode):
                        definition = next(row for row in window.marker_definitions() if row['key'] == key)
                        window.apply_marker_value(definition, value)
                        self.assertTrue(window.session.dirty)
                        window.compact_save_check.setCheckState(mode)
                        window.save_current_annotations()
                        self.wait_for_save(window)
                        failed.assert_not_called()
                        saved_rows, metadata = load_annotations(project)
                        self.assertEqual(len(saved_rows), 3)
                        self.assertEqual(metadata['info_points']['axis_origin'], expected_origin)
                        points = metadata['info_points']
                        self.assertEqual(points.get(key, points['markers'].get(key)), value)

                        # The file's definitions must survive a change in the global defaults.
                        window.marker_types = default_marker_types()
                        window.load_annotation(project, auto_open_video=False)
                        failed.assert_not_called()
                        self.assertTrue(any(row['key'] == 'checkpoint' for row in window.marker_definitions()))
                        self.assertEqual(marker_coordinate(window.session, 'origin'), expected_origin)
                        self.assertEqual(marker_value(window.session, key), value)
                        if key == 'origin':
                            self.assertEqual(marker_value(window.session, 'hive'), HIVE_REFERENCE)
                        else:
                            self.assertEqual(marker_coordinate(window.session, 'hive'), expected_hive)

    def test_scale_only_edit_saves_and_updates_readout_on_reopen_and_undo(self):
        from PySide6.QtCore import Qt
        from test_settings_roundtrip import SettingsRoundtripTests

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'scale.sqlite'
            with ResultStore(project) as store:
                store.save(rows(), metadata_values={'scale_calibration': 12})
            original = project.read_bytes()
            revision = root / 'scale-revision.sqlite'
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as window, \
                 patch.object(window, 'configured_boutlist_path', return_value=None), \
                 patch.object(window, 'prompt_update_boutlist_fields'), \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch.object(window, 'schedule_overlay_snapshot_rebuild'), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.session.boutlist_path = root / 'no-boutlist.csv'
                window.verify_before_save_check.setChecked(False)
                window.compact_save_check.setCheckState(Qt.CheckState.Unchecked)
                window.load_annotation(project, auto_open_video=False)
                self.assertEqual(window.point_scale_edit.text(), '12')
                window.begin_scale_edit()
                window.point_scale_edit.setText('16.25')
                window.scale_text_edited('16.25')
                window.scale_draft.request_now()
                self.assertTrue(window.apply_scale_edit())
                with patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(revision), '')) as choose:
                    window.save_current_annotations()
                    choose.assert_called_once()
                self.wait_for_save(window)
                self.assertEqual(project.read_bytes(), original)
                saved = load_annotations(revision)[1]
                self.assertEqual(saved['scale_calibration']['geometry_engine_version'], 'uniform-v2')
                self.assertEqual(saved['scale_calibration']['mean'], 16.25)
                self.assertEqual(saved['info_points']['scale_px_per_cm'], 16.25)
                window.load_annotation(revision, auto_open_video=False)
                self.assertEqual(window.point_scale_edit.text(), '16.25')
                window.undo()
                self.assertEqual(window.point_scale_edit.text(), '12')
                failed.assert_not_called()

    def test_reopen_prefers_saved_metadata_over_legacy_rows_and_undo(self):
        from test_settings_roundtrip import SettingsRoundtripTests

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'legacy.sqlite'
            legacy_rows = rows().assign(capture_frame=1, analysis_end_frame=3, scale_px_per_cm=12)
            with ResultStore(project) as store:
                store.save(legacy_rows, metadata_values={
                    'bout_id': 'previous', 'capture_frame': 1, 'analysis_end_frame': 3, 'scale_calibration': 12,
                })
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as window, \
                 patch.object(window, 'configured_boutlist_path', return_value=None), \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch.object(window, 'schedule_overlay_snapshot_rebuild'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.session.boutlist_path = root / 'no-boutlist.csv'
                window.load_annotation(project, auto_open_video=False)
                window.session.add_command(EditCommand('set_capture', {'capture_frame': 2}))
                older_undo = window.capture_saved_undo_state()
                name = '0012345678901234567890'
                # The row-level fields predate the project's current metadata.
                new_metadata = {
                    'bout_id': name, 'capture_frame': 3, 'analysis_end_frame': None, 'scale_px_per_cm': 16.25,
                }
                for archive in (None, older_undo):
                    with self.subTest(has_archive=archive is not None):
                        with ResultStore(project) as store:
                            store.save(legacy_rows, metadata_values={**new_metadata, 'info_points': new_metadata,
                                                                    'scale_calibration': None}, undo_state=archive)
                        window.load_annotation(project, auto_open_video=False)
                        failed.assert_not_called()
                        self.assertEqual(bool(getattr(window.session, '_restored_undo_history', False)), archive is not None)
                        self.assertEqual(window.point_scale_edit.text(), '16.25')
                        self.assertEqual(window.session.working_capture_frame, 3)
                        self.assertIsNone(window.session.working_analysis_end_frame)
                        self.assertIn(name, window.windowTitle())

    def test_confirmed_save_verification_updates_only_boutlist_for_sqlite_and_csv(self):
        import json
        import time
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QDialog, QLineEdit, QMessageBox
        from test_settings_roundtrip import SettingsRoundtripTests

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            project = root / 'result.sqlite'
            bouts = root / 'bouts.csv'
            bouts.write_text('trial_id,annotation_file,reviewer\n001,result.sqlite,\n', encoding='utf-8')
            with ResultStore(project) as store:
                store.save(rows())
            with SettingsRoundtripTests.window(self, root/'settings.ini') as window, \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch.object(window, 'confirm_boutlist_update', return_value=False), \
                 patch('ui.operations.file.QMessageBox.question', return_value=QMessageBox.No), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.default_boutlist_edit.setText(str(bouts))
                window.load_annotation(project, auto_open_video=False)
                window.verify_before_save_check.setChecked(True)
                window.session.add_command(EditCommand('set_capture', {'capture_frame': 2}))
                export = root / 'export.csv'

                for output, reviewer in ((project, 'reviewer one'), (export, 'reviewer two')):
                    def confirm(dialog):
                        dialog.findChild(QLineEdit, 'review_field_reviewer').setText(reviewer)
                        return QDialog.DialogCode.Accepted

                    with patch('ui.operations.metadata.QDialog.exec', new=confirm), \
                         patch('ui.operations.file.QFileDialog.getSaveFileName', return_value=(str(export), 'Legacy CSV (*.csv)')):
                        window._save_annotations(save_as=output == export)
                    deadline = time.monotonic() + 10
                    while window.annotation_save_thread is not None and time.monotonic() < deadline:
                        QTest.qWait(10)
                    QTest.qWait(400)
                    self.assertIsNone(window.annotation_save_thread)
                    failed.assert_not_called()
                    self.assertEqual(window.read_mapped_boutlist(bouts).at[0,'reviewer'], reviewer)
                    metadata = (load_annotations(project)[1] if output == project else
                                json.loads(export.with_suffix('.metadata.json').read_text(encoding='utf-8')))
                    self.assertNotIn('reviewer', metadata)
                    self.assertNotIn('reviewer', metadata['info_points'])
                    self.assertEqual([command.op for command in window.session.commands], ['set_capture'])
                self.assertFalse((root/'export_edit_log.txt').exists())

    def test_save_progress_covers_worker_and_follow_up_prompts(self):
        from threading import Event
        from time import monotonic
        from PySide6.QtTest import QTest
        from core.reviewer_core import AnnotationSession
        from test_settings_roundtrip import SettingsRoundtripTests

        started, release = Event(), Event()
        real_write = AnnotationSession.save_edited_as

        def delayed_write(snapshot, *args, **kwargs):
            started.set()
            release.wait(5)
            return real_write(snapshot, *args, **kwargs)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / 'result.sqlite'
            with ResultStore(path) as store:
                store.save(rows())
            with SettingsRoundtripTests.window(self, root/'settings.ini') as window:
                window.session.load_annotation(path)
                window.verify_before_save_check.setChecked(False)

                def saving():
                    return any(isinstance(key, tuple) and key[0] == 'annotation-save'
                               for key in window._processing_jobs)

                def check_prompt(*args, **kwargs):
                    self.assertTrue(saving())

                with patch.object(window, 'defer_until_picture_index', return_value=False), \
                     patch.object(window, 'prompt_update_boutlist_fields', side_effect=check_prompt) as prompt, \
                     patch.object(AnnotationSession, 'save_edited_as', new=delayed_write), \
                     patch('ui.operations.file.QMessageBox.information') as saved, \
                     patch('ui.operations.file.QMessageBox.critical') as failed:
                    try:
                        window.save_current_annotations()
                        deadline = monotonic() + 5
                        while not started.is_set() and monotonic() < deadline:
                            QTest.qWait(10)
                        self.assertTrue(started.is_set())
                        self.assertTrue(saving())
                        self.assertFalse(window.processing_bar.isHidden())
                    finally:
                        release.set()
                        deadline = monotonic() + 10
                        while (not saved.called or window.annotation_save_thread is not None) and monotonic() < deadline:
                            QTest.qWait(10)
                    failed.assert_not_called()
                    prompt.assert_called()
                    self.assertEqual(saved.call_args.args[1], 'Saved')
                    self.assertFalse(saving())

    def test_save_preparation_keeps_gui_live_and_accepts_escape_before_writing(self):
        from threading import Event, get_ident
        from time import monotonic
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from test_settings_roundtrip import SettingsRoundtripTests

        main_thread = get_ident()
        started, release = Event(), Event()
        threads = []
        prepare = V5AnnotationSession.prepare_save

        def slow(source, *args, **kwargs):
            threads.append(get_ident())
            started.set()
            release.wait(3)
            return prepare(source, *args, **kwargs)

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/'result.sqlite'
            with ResultStore(path) as store:
                store.save(rows())
            original = path.read_bytes()
            with SettingsRoundtripTests.window(self,root/'settings.ini') as w, \
                 patch.object(V5AnnotationSession,'prepare_save',new=slow), \
                 patch('ui.operations.file.QMessageBox.information') as saved, \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                w.session.load_annotation(path)
                w.verify_before_save_check.setChecked(False)
                try:
                    w.save_current_annotations()
                    deadline = monotonic() + 3
                    while not started.is_set() and monotonic() < deadline:
                        QTest.qWait(10)
                    self.assertTrue(started.is_set())
                    self.assertEqual(len(threads),1)
                    self.assertNotEqual(threads[0],main_thread)
                    self.assertTrue(w.annotation_save_snapshot_pending)
                    tabs = w.command_mode_tabs
                    position = tabs.tabBar().tabRect(tabs.indexOf(w.file_tab_widget)).center()
                    QTest.mouseClick(tabs.tabBar(),Qt.LeftButton,pos=position)
                    self.assertIs(tabs.currentWidget(),w.file_tab_widget)
                    QTest.keyClick(w.canvas,Qt.Key_Escape)
                finally:
                    release.set()
                    deadline = monotonic() + 8
                    while w.annotation_save_thread is not None and monotonic() < deadline:
                        QTest.qWait(10)
                self.assertIsNone(w.annotation_save_thread)
                self.assertIn('save canceled',w.statusBar().currentMessage().lower())
                self.assertEqual(path.read_bytes(),original)
                failed.assert_not_called()
                saved.assert_not_called()

    def test_copy_keeps_full_undo_when_opened_with_new_bout_metadata(self):
        import shutil
        import time
        from PySide6.QtTest import QTest
        from test_settings_roundtrip import SettingsRoundtripTests

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            result, copied = root / 'result.sqlite', root / 'copied.sqlite'
            with ResultStore(result) as store:
                store.save(rows())
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as window, \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch.object(window, 'prompt_update_boutlist_fields'), \
                 patch.object(window, 'defer_until_picture_index', return_value=False), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                window.load_annotation(result, auto_open_video=False, preserve_manual=False)
                window.verify_before_save_check.setChecked(False)
                window.session.add_command(EditCommand('delete', {'track_id': 1, 'ranges': [(2, 2)]}))
                window.save_current_annotations()
                deadline = time.monotonic() + 10
                while window.annotation_save_thread is not None and time.monotonic() < deadline:
                    QTest.qWait(10)
                self.assertIsNone(window.annotation_save_thread)
                failed.assert_not_called()
                shutil.copyfile(result, copied)
                with patch.object(window, 'resolve_metadata_conflicts', side_effect=lambda saved, bout, **_: {**saved, **bout}):
                    window.load_annotation(copied, {'analysis_start_frame': 2},
                                    auto_open_video=False, preserve_manual=False)
                failed.assert_not_called()
                self.assertTrue(window.session._restored_undo_history)
                self.assertEqual(window.session.working_analysis_start_frame, 2)
                self.assertTrue(window._undo_once())
                self.assertNotEqual(window.session.working_analysis_start_frame, 2)
                self.assertTrue(window._undo_once())
                self.assertEqual(len(window.session.working_df), len(rows()))

    def test_reopen_restores_history_only_for_complete_saves(self):
        import sqlite3
        import time
        from contextlib import closing
        import pandas as pd
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from core.annotation_store import read_history
        from matching.manual_track_matching import ManualAlignment, ManualTrackBundle
        from test_settings_roundtrip import SettingsRoundtripTests

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            result = root / 'result.sqlite'
            with ResultStore(result) as store:
                store.save(rows(), history=[{'op': 'earlier edit'}])
            with SettingsRoundtripTests.window(self, root / 'settings.ini') as window, \
                 patch.object(window, 'schedule_recovery_snapshot'), \
                 patch.object(window, 'prompt_update_boutlist_fields'), \
                 patch('ui.operations.file.QMessageBox.information'), \
                 patch('ui.operations.file.QMessageBox.critical') as failed:
                def reopen():
                    window.load_annotation(result, auto_open_video=False, preserve_manual=False)
                    failed.assert_not_called()

                def save():
                    window.save_current_btn.click()
                    deadline = time.monotonic() + 10
                    while window.annotation_save_thread is not None and time.monotonic() < deadline:
                        QTest.qWait(10)
                    self.assertIsNone(window.annotation_save_thread)
                    failed.assert_not_called()

                reopen()
                window.verify_before_save_check.setChecked(False)
                self.assertEqual(window.compact_save_check.checkState(), Qt.CheckState.Unchecked)
                stamp = '20261107_120000'
                window.session.add_command(EditCommand('delete', dict(track_id=1, ranges=[(2, 2)]),
                                                       created_at=stamp))
                window.manual_bundle = ManualTrackBundle(root / 'manual.trk', pd.DataFrame(), [],
                                                         ManualAlignment(), pd.DataFrame(), pd.DataFrame(), {})
                window.manual_track_path = window.manual_bundle.source_path
                window.push_manual_undo()
                window.manual_binding_model.ignored_frames = {'manual': {2}}
                window.add_history_event('manual_ignore', 'Ignore one frame')
                window.manual_history_entries[-1]['time'] = stamp
                window.push_camera_undo()
                window.camera_motion_keyframes = {1: [(15, 20)]}
                window.add_history_event('camera_anchor', 'Add an anchor')
                window.manual_history_entries[-1]['time'] = stamp
                self.assertTrue(window._undo_once())  # Preserve a pending Camera redo.
                save()

                window.compact_save_check.setCheckState(Qt.CheckState.PartiallyChecked)
                reopen()
                self.assertEqual(window.compact_save_check.checkState(), Qt.CheckState.PartiallyChecked)
                self.assertEqual(len(window.session.working_df), 2)
                self.assertFalse(window.session.dirty)
                self.assertEqual(window.manual_binding_model.ignored_frames, {'manual': {2}})
                self.assertEqual(window.manual_track_path, root / 'manual.trk')
                gray = [row['op'] for row in window._history_rows if row.get('readonly')]
                self.assertEqual(gray, ['earlier edit'])
                self.assertTrue(window._redo_once())
                self.assertEqual(window.camera_motion_keyframes, {1: [(15, 20)]})
                window.session.add_command(EditCommand('set_info_points', {'values': {'review_notes': 'test'}},
                                                       created_at=stamp))
                self.assertTrue(window._undo_once())
                self.assertNotIn('review_notes', window.session.working_info_points)
                self.assertEqual(window.camera_motion_keyframes, {1: [(15, 20)]})
                self.assertTrue(window._undo_once())
                self.assertTrue(window._undo_once())
                self.assertFalse(window.manual_binding_model.ignored_frames)
                self.assertTrue(window._undo_once())
                self.assertEqual(window.session.working_df['frame'].tolist(), [1, 2, 3])
                self.assertTrue(window.session.dirty)
                self.assertTrue(window._redo_once())

                window.compact_save_check.setCheckState(Qt.CheckState.PartiallyChecked)
                save()
                with closing(sqlite3.connect(result)) as db:
                    self.assertIsNone(db.execute('SELECT 1 FROM history_undo').fetchone())
                reopen()
                self.assertFalse(window._undo_once())
                self.assertTrue(all(row.get('readonly') for row in window._history_rows))
                self.assertTrue(read_history(result))

                window.compact_save_check.setCheckState(Qt.CheckState.Unchecked)
                window.session.add_command(EditCommand('delete', dict(track_id=1, ranges=[(1, 3)])))
                save()
                reopen()
                self.assertTrue(window.session.working_df.empty)
                self.assertTrue(window._undo_once())
                self.assertEqual(window.session.working_df['frame'].tolist(), [1, 3])

                window.compact_save_check.setCheckState(Qt.CheckState.Checked)
                save()
                self.assertFalse(read_history(result))
                with closing(sqlite3.connect(result)) as db:
                    self.assertIsNone(db.execute('SELECT 1 FROM manual_edits').fetchone())
                    self.assertIsNone(db.execute('SELECT 1 FROM save_transactions').fetchone())
                QTest.qWait(400)

    def test_buttons_shortcuts_and_real_current_save(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtTest import QTest
        from ui.window import MainWindow
        import time
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            result = root / 'result.sqlite'
            with ResultStore(result) as store:
                store.save(rows())
            with patch('ui.window.SETTINGS_INI_PATH', root / 'settings.ini'), \
                 patch('app.config.SETTINGS_INI_PATH', root / 'settings.ini'), \
                 patch('ui.window.DEFAULT_RECOVERY_DIR', root / 'recovery'), \
                 patch('ui.recovery.DEFAULT_RECOVERY_DIR', root / 'recovery'):
                window = MainWindow()
                try:
                    window.recovery_debounce_timer.stop()
                    window.session.load_annotation(result)
                    uid = window.session.working_df['_review_uid'].iloc[0]
                    window.session.add_command(EditCommand('update_box', dict(track_id=1, uid=uid, box=dict(x=75, y=25, w=8, h=8))))
                    self.assertEqual(window.save_current_btn.text(), 'Save')
                    self.assertEqual(window.save_btn.text(), 'Save as')
                    shortcuts = {a.text(): a.shortcut().toString() for a in window.actions()}
                    self.assertEqual(shortcuts['Save'], 'Ctrl+S')
                    self.assertEqual(shortcuts['Save as'], 'Ctrl+Shift+S')
                    with patch.object(window, 'defer_until_picture_index', return_value=False), \
                         patch.object(window, 'show_review_verification_dialog', return_value=True), \
                         patch.object(window, 'finish_tracking', return_value=True), \
                         patch.object(window, 'prompt_update_boutlist_fields'), \
                         patch.object(window, 'schedule_recovery_snapshot'), \
                         patch('ui.operations.file.QFileDialog.getSaveFileName') as choose, \
                         patch('ui.operations.file.QMessageBox.information'), \
                         patch('ui.operations.file.QMessageBox.critical') as failed:
                        window.save_current_btn.click()
                        deadline = time.monotonic() + 10
                        while window.annotation_save_thread is not None and time.monotonic() < deadline:
                            self.app.processEvents()
                            QTest.qWait(10)
                        self.app.processEvents()
                        self.assertIsNone(window.annotation_save_thread)
                        choose.assert_not_called()
                        failed.assert_not_called()
                        self.assertFalse(window.session.dirty)
                        self.assertEqual(load_annotations(result)[0].loc[lambda d: d._review_uid.eq(uid), 'x'].iloc[0], 75)
                        # Deleting every row must persist deletions rather than
                        # reload the detection result or reject an empty table.
                        window.session.add_command(EditCommand('delete', dict(track_id=1, ranges=[(1, 3)])))
                        self.assertTrue(window.session.working_df.empty)
                        window.save_current_btn.click()
                        deadline = time.monotonic() + 10
                        while window.annotation_save_thread is not None and time.monotonic() < deadline:
                            self.app.processEvents()
                            QTest.qWait(10)
                        self.assertIsNone(window.annotation_save_thread)
                        self.assertTrue(load_annotations(result)[0].empty)
                        # Loading another document reuses the same session;
                        # the old save callback must not retarget that document.
                        other = root / 'other.sqlite'
                        with ResultStore(other) as store:
                            store.save(rows())
                        window.session.mark_metadata_dirty()
                        window.save_current_btn.click()
                        window.session.load_annotation(other)
                        deadline = time.monotonic() + 10
                        while window.annotation_save_thread is not None and time.monotonic() < deadline:
                            self.app.processEvents()
                            QTest.qWait(10)
                        self.assertIsNone(window.annotation_save_thread)
                        self.assertEqual(window.session.last_saved_path, other)
                        self.assertFalse(window.session.dirty)
                        failed.assert_not_called()
                        QTest.qWait(400)
                finally:
                    window.session.dirty = False
                    window.close()
                    window.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                    self.app.processEvents()
