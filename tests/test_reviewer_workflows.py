"""Exercise GUI and external workflow boundaries on isolated projects."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
import test_reviewer_api as fixtures
from core.annotation_store import ResultStore
from core.script_replay import Replay
from examples.analysis_example import reproduce


class WorkflowTests(unittest.TestCase):
    setUpClass = fixtures.ReviewerTests.__dict__['setUpClass']
    setUp = fixtures.ReviewerTests.setUp

    def wait(self, ready):
        deadline = time.monotonic() + 25
        while not ready() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.01)
        self.assertTrue(ready())

    def change(self, name, **kwargs):
        api = self.w.reviewer_api
        return api.call(name, allow_actions=True, revision=api.revision(), **kwargs)

    def test_batch_history_import_and_restore(self):
        w = self.w
        api = w.reviewer_api
        before = w.session.working_df.copy()
        edits = [dict(kind='delete', track_id=1, start=1, end=3),
                 dict(kind='update_box', track_id=2, start=5, end=8, box=dict(x=38, y=20, w=6, h=9))]
        with (patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'sync_video_to_frame'),
              tempfile.TemporaryDirectory() as folder):
            with self.assertRaises(ValueError):
                self.change('batch', operations=edits + [edits[0]])
            pd.testing.assert_frame_equal(w.session.working_df, before)
            result = self.change('batch', operations=edits)
            self.assertEqual(len(w.session.commands), 1)
            self.assertTrue(all(item['verified'] for item in result['checks']), result)
            after = w.session.working_df.copy()
            w.script_btn.click()
            d = w.script_dialog
            path = Path(folder) / 'portable'
            d.destination.setText(str(path))
            d.mode.setCurrentIndex(1)
            weights = Path(folder) / 'test.pt'
            weights.write_bytes(b'abc')
            w.inference_model_edit.setText(str(weights))
            d.include_recipe.setChecked(True)
            d.export_btn.click()
            self.wait(lambda: d.worker is None)
            self.assertTrue(path.is_dir(), d.status.text())
            self.assertEqual(api.call('jobs')['tasks'][-1]['status'], 'completed')
            recipe = json.loads((path / 'inference_recipe.json').read_text(encoding='utf8'))
            self.assertEqual(recipe['origin'], 'current_controls')
            self.assertEqual(recipe['sha256'], 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
            self.assertNotIn('/', recipe['model'])
            self.assertNotIn('\\', recipe['model'])
            d.tabs.setCurrentIndex(1)
            panel = d.replay
            self.assertEqual(panel.path.text(), str(path))
            start = Path(folder) / 'original.sqlite'
            with ResultStore(start) as store:
                store.save(before)
            panel.baseline.setText(str(start))
            panel.load.click()
            self.wait(lambda: d.worker is None)
            self.assertIsNotNone(panel.model, d.status.text())
            self.assertEqual(len(panel.model.steps), 1)
            self.assertTrue(panel.model.matches)
            self.assertTrue(panel.model.baseline_verified)
            panel.next.click()
            self.assertEqual(panel.model.position, 1)
            self.assertNotEqual(*panel.model.view(1))
            focused = panel.canvas.grab().toImage()
            self.assertFalse(focused.isNull())
            panel.focus_changes.click()
            self.assertNotEqual(focused, panel.canvas.grab().toImage())
            panel.previous.click()
            self.assertEqual(panel.model.position, 0)
            panel.play.click()
            self.wait(lambda: not panel.timer.isActive())
            self.assertEqual(api.call('state')['script']['step'], 1)
            pd.testing.assert_frame_equal(w.session.working_df, after)
            original = start.read_bytes()
            report = reproduce.run(path, path / 'check', baseline=start)
            self.assertTrue(report['history']['matches_reviewed'])
            self.assertEqual(original, start.read_bytes())
            with self.assertRaisesRegex(ValueError, 'baseline'):
                reproduce.run(path, path / 'wrong', baseline=path / 'inputs/reviewed.sqlite')
            (path / 'reproduce.py').write_text('raise SystemExit()', encoding='utf8')
            with self.assertRaisesRegex(ValueError, 'file changed'):
                Replay(path)
            d.reject()
            self.change('undo')
            pd.testing.assert_frame_equal(w.session.working_df, before, check_exact=True)

    def test_edit_checks_and_job_result(self):
        from ui.reviewer_workflows import job_start, job_end
        w = self.w
        api = w.reviewer_api
        with (patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'sync_video_to_frame')):
            for kind, args in [('delete', {}), ('interpolate', {}), ('swap', dict(new_id=2)),
                               ('set_id', dict(new_id=9))]:
                item = dict(kind=kind, track_id=1, start=3, end=6, **args)
                result = self.change('batch', operations=[item])
                self.assertTrue(result['checks'][0]['verified'], result)
            uid = api.call('scene', frame=3, track_id=9)['boxes'][0][0]
            item = dict(uid=uid, box=dict(x=27, y=18, w=7, h=9))
            self.assertFalse(api.check_row(item)['verified'])
            self.change('update_box', **item)
            self.assertTrue(api.check_row(item)['verified'])
        w.ai_btn.click()
        dock = w.ai_dialog
        dock.project_generation = api.revision()[0]
        dock.finish_edit = False
        dock.running(True)
        job = job_start(w, 'video', lambda: None)
        with patch.object(api, '_actions', dict(api._actions, export_video=lambda path: dict(job))), patch.object(dock, 'respond') as reply:
            dock.execute('export_video', dict(path='unused'), True)
            self.assertTrue(dock.job_poll.isActive())
            dock.poll_action()
            reply.assert_not_called()
            job_end(w, job, 'completed')
            self.wait(lambda: not dock.job_poll.isActive())
            reply.assert_called_once()
            self.assertEqual(reply.call_args.args[0]['result']['status'], 'completed')
        cancellations = []
        pending = job_start(w, 'script', lambda: cancellations.append(True))
        for _ in range(2):
            self.assertEqual(self.change('cancel_job', job_id=pending['job_id'])['status'], 'cancel_requested')
        self.assertEqual(cancellations, [True])
        job_end(w, pending, 'cancelled')
        self.assertEqual(api.call('jobs', job_id=pending['job_id'])['status'], 'cancelled')
        dock.close()

    def test_events_scale_camera(self):
        w = self.w
        api = w.reviewer_api
        with (patch.object(w, 'prepare_for_annotation_edit', return_value=True),
              patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'sync_video_to_frame')):
            kind = next(iter(api.call('project', section='event_types')['event_types']))
            result = self.change('events', kind='add', event_type=kind, start=3, end=5, note='test')
            self.assertTrue(result['changed'])
            index = next(i for i,e in enumerate(result['events']) if e.get('note') == 'test')
            result = self.change('events', kind='update', index=index, end=6)
            self.assertEqual(result['events'][index]['end'], 6)
            with self.assertRaises(ValueError):
                self.change('events',kind='update',index=index,event_kind='point')
            result=self.change('events',kind='update',index=index,end=3,event_kind='interval')
            self.assertEqual(result['events'][index]['event_kind'],'interval')
            result=self.change('events',kind='update',index=index,event_kind='auto')
            self.assertNotIn('event_kind',result['events'][index])
            self.assertTrue(self.change('events', kind='delete', index=index)['changed'])
            self.change('scale', kind='begin')
            try:
                draft = self.change('scale', kind='add')['scale_draft']
                bar = len(draft['bars']) - 1
                self.change('scale', kind='length', bar=bar, point=0, length_cm=7)
                self.assertEqual(w.scale_length_map(w.scale_pending_bars[bar])[0], 7)
                self.change('scale', kind='move', bar=bar, point=1, frame=5, x=55, y=44)
                self.change('scale', kind='undo')
                self.change('scale', kind='redo')
                with self.assertRaises(ValueError):
                    self.change('scale', kind='move', bar=bar, point=1, frame=4, x=20, y=10)
            finally:
                self.change('scale', kind='cancel')
            w.camera_motion_enable_check.setChecked(True)
            self.change('camera', kind='anchor', frame=5, slot=0, x=10, y=15)
            self.assertIn(5, w.camera_motion_keyframes)
            self.change('camera', kind='move', frame=5, new_frame=7)
            self.assertNotIn(5, w.camera_motion_keyframes)
            self.change('camera', kind='delete', frame=7)
            self.assertNotIn(7, w.camera_motion_keyframes)

    def test_mp4_export_job_and_batch_queue(self):
        import cv2
        import shutil
        from PySide6.QtWidgets import QMessageBox
        if not shutil.which('ffmpeg'):
            self.skipTest('FFmpeg required')
        w = self.w
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(QMessageBox, 'critical') as error, patch.object(QMessageBox, 'warning') as warning,
              patch.object(QMessageBox, 'information'), patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes)):
            path = Path(tmp) / 'export.mp4'
            video = w.session.video_path = Path(tmp) / 'input.mp4'
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'mp4v'), 25,
                                     (w.session.width, w.session.height))
            try:
                for i in range(100):
                    writer.write(np.full((w.session.height, w.session.width, 3), i, np.uint8))
            finally:
                writer.release()
            sheet = w.reviewer_api.call('image', frames=[21, 1, 65])
            img = cv2.imdecode(np.frombuffer(sheet['png'], np.uint8), cv2.IMREAD_COLOR)
            self.assertGreater(img[0,0,0], img[0,-1,0])
            self.assertGreater(img[-1,0,0], img[0,0,0])
            w.set_widget_value_quietly(w.overlay_preview_backend_combo, 'Qt raster')
            w.open_export_settings_dialog()
            d = w.export_settings_dialog
            d.ffmpeg_edit.setText(shutil.which('ffmpeg'))
            d.range_start_end_check.setChecked(False)
            d.range_edit.setText('1-5')
            d.encoder_combo.setCurrentText('libx264')
            d.workers_spin.setValue(1)
            task = self.change('export_video', path=str(path))
            self.wait(lambda: w.export_thread is None)
            self.assertFalse(error.called or warning.called, (error.call_args, warning.call_args))
            result = w.reviewer_api.call('jobs', job_id=task['job_id'])
            self.assertEqual(result['status'], 'completed', result)
            cap = cv2.VideoCapture(str(path))
            try:
                self.assertEqual(cap.get(cv2.CAP_PROP_FRAME_COUNT), 5)
            finally:
                cap.release()
            with self.assertRaises(ValueError):
                self.change('export_video', path=str(path))
            queue = self.change('inference', kind='queue', videos=[str(path)])
            self.assertEqual(len(queue['queue']), 1)
            self.assertFalse(w.batch_dialog.active_processes)

    def test_source_sheet_and_schema(self):
        import cv2
        w = self.w
        api = w.reviewer_api
        old = w.current_frame
        frames = {i: np.full((w.session.height, w.session.width, 3), i, np.uint8) for i in (3, 4, 5)}
        with patch.object(w, 'frame_cache', frames):
            data = api.call('image', frames=[3, 5, 4])
            image = cv2.imdecode(np.frombuffer(data['png'], np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(data['frames'], [3, 5, 4])
            self.assertEqual(list(image[0, ::w.session.width, 0]), [3, 5])
            self.assertEqual(w.current_frame, old)
            with self.assertRaises(ValueError):
                api.call('image', frames=[0])
        schemas = {s['name']: s['inputSchema']['properties'] for s in api.tools(True)}
        self.assertEqual(schemas['canvas']['points']['items']['items']['type'], 'number')
        self.assertEqual(schemas['items']['path']['items']['type'], 'integer')
        self.assertEqual(schemas['open_file']['path']['type'], 'string')
        self.assertNotIn('revision', schemas['batch']['operations']['items']['required'])

    def test_csv_job_and_no_overwrite(self):
        w = self.w
        with (tempfile.TemporaryDirectory() as folder,
              patch.object(w, 'show_review_verification_dialog', return_value=True),
              patch.object(w, 'defer_until_picture_index', return_value=False),
              patch.object(w, 'finish_tracking', return_value=True),
              patch('ui.operations.file.QMessageBox.information'),
              patch('ui.operations.file.QMessageBox.critical')):
            w.save_btn.setEnabled(True)
            out = Path(folder) / 'metric.csv'
            task = self.change('save_as', path=str(out), registered=True)
            self.wait(lambda: w.annotation_save_thread is None)
            result = w.reviewer_api.call('jobs', job_id=task['job_id'])
            self.assertEqual(result['status'], 'completed', result)
            self.assertEqual(len(pd.read_csv(out)), len(w.session.working_df))
            with self.assertRaises(ValueError):
                self.change('save_as', path=str(out))

    def test_long_results_retrievable_without_calling_again(self):
        w = self.w
        w.ai_btn.click()
        dock = w.ai_dialog
        dock.context_end = 0
        dock.messages = []
        with patch.object(dock, 'request'):
            dock.respond(dict(text='a' * 40000 + 'last'))
            self.assertIn('page(offset=32000)', dock.messages[-1]['content'])
            dock.send_page(32000)
            self.assertIn('last', dock.messages[-1]['content'])
            part = dict(total=52, rows=list(range(25)))
            with patch.object(dock.api, 'call', side_effect=[dict(rows=list(range(25,50))), dict(rows=[50,51])]):
                result = dock.collect_pages('annotations', dict(limit=25), part, True)
            self.assertEqual(result['rows'], list(range(52)))
        dock.close()
