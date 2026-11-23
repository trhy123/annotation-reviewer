import ast
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QObject, QSettings, Qt
from PySide6.QtWidgets import QApplication, QWidget
from ui.postprocess_lab import PostprocessLabController, ResultReader, centered_interval, output_root


class LabUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.main = QWidget()
        self.main.settings = QSettings(str(self.root / 'settings.ini'), QSettings.Format.IniFormat)
        self.video = self.root / 'video.mp4'
        self.main.session = SimpleNamespace(video_path=self.video, fps=25)
        self.main.current_frame = 10
        self.main.show_frame = Mock()
        self.main.inference_output_edit = SimpleNamespace(text=lambda: str(self.root / 'csv'))
        self.detection = QObject(self.main)
        self.detection.main = self.main
        self.detection.raw_cache = self.root / 'raw.sqlite'
        self.detection.raw_video = self.video
        self.detection.effective_config = lambda: {'preset': 'Default'}
        self.detection.set_config = Mock()
        self.lab = PostprocessLabController(self.detection)
        self.lab.enabled = True
        self.lab.client.send = Mock()
        self.result = dict(event='result', request_id=1, video=str(self.video),
            result_path=str(self.root / 'result.sqlite'), start=1, end=20, mode='local',
            config={'preset': 'Default'}, config_hash='abc', row_count=1, csv=None)
        with sqlite3.connect(self.result['result_path']) as db:
            db.executescript('CREATE TABLE preview_rows(frame,track_id,det_index,data);'
                            'CREATE TABLE postprocess_events(frame,track_id,det_index,data);')
            db.execute('INSERT INTO preview_rows VALUES (?,?,?,?)', (10, 7, 2,
                       json.dumps(dict(x=10, y=20, w=4, h=6, association_route='observed'))))
            db.execute('INSERT INTO postprocess_events VALUES (?,?,?,?)', (10, 7, 2, '{"kind":"matched"}'))
        db.close()

    def tearDown(self):
        self.lab.close()
        self.main.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_output_sibling_and_existing_lab(self):
        expected = self.root / 'postprocess_lab'
        for value in (self.root, self.root / 'csv', self.root / 'csv' / 'out.csv', expected):
            self.assertEqual(output_root(value), expected)

    def test_center_clipped_to_cache(self):
        self.assertEqual(centered_interval(500, 25, 1000), (375, 624))
        self.assertEqual(centered_interval(1, 25, 20), (1, 20))
        self.assertEqual(centered_interval(999, 25, 1000), (751, 1000))

    def test_mount_centers_on_current_frame_ignoring_old_absolute_interval(self):
        settings = self.main.settings
        settings.setValue('detection/lab/interval_cache', str(self.detection.raw_cache))
        settings.setValue('detection/lab/start', 301)
        settings.setValue('detection/lab/end', 550)
        with patch('ui.inference_controller.cache_metadata',
                   return_value={'last_frame': 1000, 'fps': 25}):
            self.lab.cache_changed()
        self.assertEqual((self.lab.start, self.lab.end), (1, 760))
        self.assertEqual(int(settings.value('detection/lab/start')), 301)
        self.assertFalse(self.lab.debounce.isActive())
        self.assertEqual(self.lab.view, 'Raw')
        self.lab.client.send.assert_not_called()
        self.detection.raw_cache = self.root / 'other.sqlite'
        with patch('ui.inference_controller.cache_metadata',
                   return_value={'last_frame': 1000, 'fps': 25}):
            self.lab.cache_changed()
        self.assertEqual((self.lab.start, self.lab.end), (1, 760))

    def test_raw_view_does_not_compute_and_success_switches_to_mixed(self):
        self.lab.active_id = 1
        self.lab.request_video = str(self.video)
        self.lab.select_view('Raw')
        self.assertFalse(self.lab.debounce.isActive())
        self.lab.client.send.assert_not_called()
        self.lab.handle_event(self.result)
        self.assertEqual(self.lab.view, 'Mixed')
        self.assertIsNotNone(self.lab.b)

    def test_same_request_inflight_and_finished_are_reused(self):
        self.lab.start, self.lab.end = 1, 20
        metadata = {'last_frame': 20, 'video_path': str(self.video)}
        with patch('ui.inference_controller.cache_metadata', return_value=metadata):
            self.lab.update()
            self.lab.config_changed()
            self.lab.update()
            self.assertEqual(self.lab.client.send.call_count, 1)
            self.lab.handle_event(self.result)
            self.lab.update()
            self.assertEqual(self.lab.client.send.call_count, 1)
            self.assertFalse(self.lab.stale)
            self.lab.end = 19
            self.lab.update()
            self.assertEqual(self.lab.client.send.call_count, 2)

    def test_clear_cache_resets_range_and_view(self):
        self.lab.last = 1000
        self.detection.raw_cache = None
        self.lab.cache_changed()
        self.assertFalse(self.lab.active())
        self.assertEqual((self.lab.start, self.lab.end, self.lab.last), (1, 1, 1))

    def test_unscoped_worker_error_is_not_silently_ignored(self):
        self.lab.active_id = 1
        self.lab.request_video = str(self.video)
        self.lab.handle_event({'event': 'error', 'request_id': None, 'error': 'worker failed'})
        self.assertIsNone(self.lab.active_id)
        self.assertIn('worker failed', self.lab.status)

    def test_readonly_rows_geometry_provenance_and_missing_file(self):
        reader = ResultReader(self.result)
        before = Path(self.result['result_path']).read_bytes()
        row = reader.rows(10)[0]
        self.assertEqual((row['x1'], row['y1'], row['x2'], row['y2']), (8, 17, 12, 23))
        self.assertEqual(row['_review_uid'], 'lab:1:10:7:2')
        self.assertEqual(reader.rows(11), [])
        self.assertEqual(reader.events(10, 7, 2), [{'kind': 'matched'}])
        self.assertEqual(Path(self.result['result_path']).read_bytes(), before)
        missing = ResultReader(dict(self.result, result_path=str(self.root / 'missing.sqlite')))
        with self.assertRaises(sqlite3.OperationalError):
            missing.rows(10)
        self.assertFalse(missing.path.exists())

    def test_late_cancelled_cross_video_error_keep_prior_layer(self):
        prior = ResultReader(self.result)
        self.lab.b = prior
        self.lab.active_id = 2
        self.lab.request_video = str(self.video)
        self.lab.handle_event(self.result)
        self.assertIs(self.lab.b, prior)
        self.lab.handle_event(dict(self.result, request_id=2, video=str(self.root / 'other.mp4')))
        self.assertIs(self.lab.b, prior)
        self.lab.active_id = 3
        self.lab.cancel()
        self.lab.handle_event(dict(self.result, request_id=3))
        self.assertIs(self.lab.b, prior)
        self.assertTrue(self.lab.stale)
        self.lab.active_id = 4
        self.lab.handle_event(dict(event='error', request_id=4, error='bad'))
        self.assertIs(self.lab.b, prior)

    def test_success_pin_recall_history_and_inspection(self):
        for number in range(1, 7):
            self.lab.active_id = number
            self.lab.request_video = str(self.video)
            self.lab.handle_event(dict(self.result, request_id=number))
        self.assertEqual(len(self.lab.history), 5)
        self.lab.pin()
        self.assertIs(self.lab.a, self.lab.b)
        self.lab.recall(4)
        self.assertEqual(self.lab.b.result['request_id'], 2)
        self.detection.set_config.assert_called_with(self.result['config'])
        self.assertEqual(self.lab.inspect(10, 20)['events'], [{'kind': 'matched'}])
        self.assertEqual(self.main.current_frame, 10)
        self.main.session.video_path = self.root / 'other.mp4'
        self.assertEqual(self.lab.rows(10), [])

    def test_draft_edits_wait_for_explicit_preview_and_full_scope(self):
        self.lab.config_changed()
        self.assertFalse(self.lab.debounce.isActive())
        self.assertEqual(self.lab.debounce.interval(), 500)
        self.lab.client.send.assert_not_called()
        self.lab.start, self.lab.end = 7, 12
        metadata = {'last_frame': 20, 'video_path': str(self.video)}
        with patch('ui.inference_controller.cache_metadata', return_value=metadata):
            self.lab.update('full')
        request = self.lab.client.send.call_args.args[0]
        self.assertEqual((request['start'], request['end'], request['mode']), (1, 20, 'full'))
        self.assertEqual(Path(request['output_root']), self.root / 'postprocess_lab')
        self.assertFalse(self.lab.debounce.isActive())

    def test_raw_box_does_not_claim_another_run_diagnostics(self):
        self.lab.b = ResultReader(self.result)
        self.lab.view = 'Raw'
        self.lab.stale = True
        self.lab.last = 20
        raw = dict(frame=10, x=10, y=20, w=4, h=6, track_id=99, raw_track_id=99, raw_det_index=2)
        with patch('detection.raw_detection_cache.preview_frame', return_value=[raw]):
            inspected = self.lab.inspect(10, 20)
        self.assertNotIn('events', inspected)
        self.assertEqual(inspected['Source'], 'Raw')

    def test_manual_edit_is_kept_when_lab_enable_is_refused(self):
        self.lab.enabled = False
        buffer = object()
        self.main.tracking_controller = SimpleNamespace(buffer=buffer, curve_preview=None)
        self.lab.set_option('enabled', True)
        self.assertFalse(self.lab.enabled)
        self.assertIs(self.main.tracking_controller.buffer, buffer)

    def test_focus_uses_observation_anchor_and_clear_restores_rows(self):
        self.lab.b = ResultReader(self.result)
        self.lab.view = 'B'
        self.lab.focus(self.lab.rows(10)[0])
        self.assertEqual(self.lab.focus_anchor, (10, 2))
        self.assertEqual(self.lab.focused_id(), 7)
        other = dict(self.result, result_path=str(self.root / 'trial.sqlite'))
        with sqlite3.connect(other['result_path']) as db:
            db.executescript('CREATE TABLE preview_rows(frame,track_id,det_index,data); CREATE TABLE postprocess_events(frame,track_id,det_index,data);')
            db.execute('INSERT INTO preview_rows VALUES (10,42,2,?)', (json.dumps({'x':10,'y':20,'w':4,'h':6}),))
            db.execute('INSERT INTO preview_rows VALUES (10,7,3,?)', (json.dumps({'x':50,'y':20,'w':4,'h':6}),))
        db.close()
        self.lab.trials = [other]
        self.lab.select_view('T0')
        self.lab.focus(next(row for row in self.lab.rows(10) if row['track_id'] == 42))
        self.assertEqual(self.lab.focused_id(), 42)
        self.assertEqual(len(self.lab.rows(10)), 2)
        self.lab.isolate(next(row for row in self.lab.rows(10) if row['track_id'] == 42))
        self.assertEqual([row['track_id'] for row in self.lab.rows(10)], [42])
        self.lab.isolate(None)
        self.assertEqual(len(self.lab.rows(10)), 2)

    def test_raw_loops_cached_extent_and_outside_preview_has_no_loop(self):
        self.lab.loop = True
        self.lab.b = ResultReader(self.result)
        self.lab.start, self.lab.end = 1700, 2200
        self.lab.view = 'Raw'
        self.lab.last = 3000
        self.assertEqual(self.lab.loop_bounds(1800), (1, 3000))
        self.lab.view = 'B'
        self.assertEqual(self.lab.loop_bounds(10), (1, 20))
        self.assertIsNone(self.lab.loop_bounds(100))

    def test_selected_yellow_range_and_running_green_range(self):
        self.lab.b = ResultReader(self.result)
        self.lab.source.install(self.lab.b)
        self.lab.focus(self.lab.rows(10)[0])
        self.assertIn((10, 10, (255, 225, 0), 3), self.lab.timeline_bands())
        self.assertIn((1, 20, (40, 190, 80), 10), self.lab.timeline_bands())
        self.lab.active_id = 1
        self.lab.request_video = str(self.video)
        self.lab.compute_range = (5, 18)
        self.lab.handle_event({'event': 'progress', 'request_id': 1, 'frame': 12, 'total': 20})
        self.assertIn((5, 12, (120, 220, 140), 21), self.lab.timeline_bands())
        self.lab.cancel()
        self.assertNotIn((5, 12, (120, 220, 140), 16), self.lab.timeline_bands())

    def test_recovery_and_estimated_markers(self):
        with sqlite3.connect(self.result['result_path']) as db:
            db.execute('INSERT INTO postprocess_events VALUES (10,7,2,?)', (json.dumps({'gap_frames': 30}),))
            db.execute('INSERT INTO preview_rows VALUES (10,9,-1,?)', (json.dumps({'detected': 0}),))
        db.close()
        rows = ResultReader(self.result).rows(10)
        self.assertEqual([row['_lab_marker'] for row in rows], [' R', ' ~'])

    def test_loaded_coverage_survives_view_exit_not_video_change(self):
        self.lab.b = ResultReader(self.result)
        self.lab.source.install(self.lab.b)
        green = (1, 20, (40, 190, 80), 10)
        self.assertIn(green, self.lab.timeline_bands())
        self.lab.b = None
        self.lab.enabled = False
        self.assertIn(green, self.lab.timeline_bands())
        self.main.session.video_path = self.root / 'another.mp4'
        self.assertEqual(self.lab.timeline_bands(), [])

    def test_edit_entrypoints_return_before_review_mutation(self):
        source = Path(__file__).resolve().parents[1] / 'ui'
        methods = [node for path in source.rglob('*.py')
                   for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig')))
                   if isinstance(node, ast.FunctionDef)]
        names = {'prepare_for_annotation_edit': (), 'confirm_and_apply': (None,),
                 'handle_canvas_right_click': (1, 1, False, False)}
        fake = SimpleNamespace(inference_ui=SimpleNamespace(lab=self.lab), statusBar=lambda: Mock(),
                               clear_linear_change_preview=Mock(), require_video_index=lambda *_args:True,
                               annotation_commit_busy=lambda:False)
        for method in methods:
            if isinstance(method, ast.FunctionDef) and method.name in names:
                method.returns = None
                for arg in method.args.args + method.args.kwonlyargs:
                    arg.annotation = None
                from app.i18n import tr
                namespace = {'tr':tr}
                exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), 'exec'), namespace)
                namespace[method.name](fake, *names[method.name])


if __name__ == '__main__':
    unittest.main()
