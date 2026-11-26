import contextlib
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from core.annotation_store import ResultStore, annotation_writer, reader, finalize_result, load_annotations
import test_annotation_store as fixtures
import test_settings_roundtrip as settings_fixtures


class ResultFileLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.path=self.root/'result.sqlite'

    def test_new_save_writes_directly_to_destination_without_unlinking_it(self):
        original=Path.unlink
        paths=[]
        def remove(path,*args,**kwargs):
            paths.append(path)
            return original(path,*args,**kwargs)
        with patch('core.annotation_store.Path.unlink',remove):
            with annotation_writer(self.path) as store:
                store.save(fixtures.rows())
                self.assertTrue(self.path.is_file())
                self.assertFalse(list(self.root.glob('.ar-save-*')))
        self.assertNotIn(self.path,paths)
        self.assertEqual(len(load_annotations(self.path)[0]),3)

    def test_finalization_uses_sqlite_and_preserves_busy_readers_and_missing_files(self):
        with ResultStore(self.path) as store:
            store.save(fixtures.rows())
        with reader(self.path) as active:
            active.execute('SELECT * FROM reviewed_detections').fetchall()
            self.assertFalse(finalize_result(self.path))
            self.assertTrue(self.path.is_file())
        self.assertTrue(finalize_result(self.path))
        self.assertEqual(len(load_annotations(self.path)[0]),3)
        for suffix in ('-wal','-shm'):
            self.assertFalse(Path(str(self.path)+suffix).exists())
        missing=self.root/'missing.sqlite'
        self.assertFalse(finalize_result(missing))
        self.assertFalse(missing.exists())
        other=self.root/'other.sqlite'
        with contextlib.closing(sqlite3.connect(other)) as db:
            db.execute('CREATE TABLE unrelated(value)')
            db.commit()
        self.assertFalse(finalize_result(other))

    def test_close_warns_when_a_previously_saved_project_has_disappeared(self):
        with ResultStore(self.path) as store:
            store.save(fixtures.rows())
        with settings_fixtures.SettingsRoundtripTests.window(self,self.root/'settings.ini') as window:
            window._recovery_enabled=False
            window.session.load_annotation(self.path)
            self.path.unlink()
            event=QCloseEvent()
            with patch('ui.window.QMessageBox.question',return_value=QMessageBox.StandardButton.Cancel) as ask:
                window.closeEvent(event)
            self.assertFalse(event.isAccepted())
            self.assertIn('missing on disk',ask.call_args.args[2])
            self.assertTrue(window.session.dirty)
            self.assertEqual(len(window.session.working_df),3)
            # Restore the test file so fixture cleanup does not open a modal prompt.
            with ResultStore(self.path) as store:
                store.save(fixtures.rows())

    def test_directory_discovery_does_not_leave_sidecars_beside_every_project(self):
        from inference.inference_artifacts import final_result_files, matching_results
        from core.annotation_store import metadata
        paths = [self.root/f'video{i}_detections.sqlite' for i in range(4)]
        for path in paths:
            with ResultStore(path) as store:
                store.save(fixtures.rows(), metadata_values={'state':'complete', 'has_reviewed':True, 'video':'video0.mp4'})
        self.assertEqual(len(final_result_files(self.root)), 4)
        matching_results(self.root/'video0.mp4', [self.root])
        for path in paths:
            metadata(path)
            for suffix in ('-wal','-shm'):
                self.assertFalse(Path(str(path)+suffix).exists())
            self.assertEqual(len(load_annotations(path)[0]), 3)

    def test_browsing_and_closing_a_wal_project_leaves_its_timestamp_unchanged(self):
        with ResultStore(self.path) as store:
            store.save(fixtures.rows())
        before = self.path.stat().st_mtime_ns
        with settings_fixtures.SettingsRoundtripTests.window(self, self.root/'settings.ini') as window:
            window._recovery_enabled = False
            window.load_annotation(self.path, metadata_override={}, auto_open_video=False)
            self.assertEqual(window.session.annotation_path.resolve(), self.path.resolve())
            self.assertEqual(self.path.stat().st_mtime_ns, before)
        self.assertEqual(self.path.stat().st_mtime_ns, before)

    def test_close_checkpoints_leftover_wal_for_each_opened_project(self):
        paths = [self.path, self.root/'other.sqlite']
        for path in paths:
            with ResultStore(path) as store:
                store.save(fixtures.rows())
        subprocess.run([sys.executable, '-c', """
import os, sqlite3, sys
connections = []
for path in sys.argv[1:]:
    db = sqlite3.connect(path)
    db.execute('UPDATE reviewed_detections SET x=123 WHERE _row_order=0')
    db.commit()
    connections.append(db)
os._exit(0)
""", *map(str, paths)], check=True, timeout=15)
        with settings_fixtures.SettingsRoundtripTests.window(self, self.root/'settings.ini') as window:
            window._recovery_enabled = False
            for path in paths:
                before = path.stat().st_mtime_ns
                window.load_annotation(path, metadata_override={}, auto_open_video=False)
                self.assertEqual(window.session.working_df.iloc[0].x, 123)
                self.assertEqual(path.stat().st_mtime_ns, before)
                self.assertTrue(path.with_name(path.name + '-wal').exists())
        for path in paths:
            self.assertFalse(path.with_name(path.name + '-wal').exists())
            self.assertFalse(path.with_name(path.name + '-shm').exists())
            self.assertEqual(load_annotations(path)[0].iloc[0].x, 123)
            with contextlib.closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')

    def test_reader_sees_live_wal_and_does_not_delete_active_writer_files(self):
        from core.annotation_store import read_connection
        with ResultStore(self.path) as store:
            store.save(fixtures.rows())
            store.db.execute("UPDATE reviewed_detections SET x=123 WHERE _row_order=0")
            store.db.commit()
            with contextlib.closing(read_connection(self.path)) as db:
                self.assertEqual(db.execute('SELECT x FROM reviewed_detections WHERE _row_order=0').fetchone()[0], 123)
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute('DELETE FROM reviewed_detections')
            self.assertTrue(Path(str(self.path)+'-wal').exists())
            store.db.execute("UPDATE reviewed_detections SET x=124 WHERE _row_order=0")
            store.db.commit()
        self.assertEqual(load_annotations(self.path)[0].iloc[0].x, 124)
        self.assertFalse(Path(str(self.path)+'-wal').exists())

    def test_read_only_fallback_remains_available_without_creating_missing_files(self):
        from core.annotation_store import read_connection
        with ResultStore(self.path) as store:
            store.save(fixtures.rows())
        connect = sqlite3.connect
        def denied(filename, **kwargs):
            if 'mode=rw' in filename:
                raise sqlite3.OperationalError('read only')
            return connect(filename, **kwargs)
        with patch('core.annotation_store.sqlite3.connect', side_effect=denied):
            with reader(self.path) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM reviewed_detections').fetchone()[0], 3)
        self.assertTrue(finalize_result(self.path))
        missing = self.root/'missing.sqlite'
        with self.assertRaises(sqlite3.OperationalError):
            read_connection(missing)
        self.assertFalse(missing.exists())


if __name__=='__main__':
    unittest.main()
