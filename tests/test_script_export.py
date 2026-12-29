"""Script, GUI bridge and standalone package regression tests."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import pandas as pd
import test_edit_interaction_followup as fixtures
from core.annotation_store import ResultStore
from core.reviewer_core import EditCommand
from core.script_bundle import ScriptSnapshot, export_sqlite
from examples.analysis_example import reproduce
from examples.analysis_example.utils.readers import _metadata_sqlite

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'analysis_example'


def standalone(folder, verify=True):
    command = [sys.executable, '-B', str(folder / 'reproduce.py')]
    if verify:
        command.append('--verify')
    env = dict(os.environ, PYTHONUTF8='1')
    env.pop('PYTHONPATH', None)
    return subprocess.run(command, cwd=folder.parent, env=env, capture_output=True, timeout=55,
                          encoding='utf-8', errors='replace')


class BundleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.source = self.root / 'project.sqlite'
        self.folder = self.root / 'export'

    def test_legacy_anchors_and_timing_evidence(self):
        with patch.object(sys, 'path', [str(EXAMPLE), *sys.path]):
            from demo_geometry import geometry_fixture
            rows, meta, _ = geometry_fixture()
        meta['camera_anchor_keyframes'].pop('resolved_motion')
        with ResultStore(self.source) as store:
            store.save(rows, metadata_values=meta)
        before = self.source.read_bytes()
        with self.assertRaisesRegex(ValueError, 'timing evidence'):
            export_sqlite(self.source, self.folder, confirmed_fps=25)
        report = export_sqlite(self.source, self.folder)
        self.assertEqual(report['camera_origin'], 'reconstructed_from_anchors')
        self.assertGreater(report['valid'], 0)
        self.assertAlmostEqual(pd.read_csv(self.folder / 'reference_results/trajectories.csv').distance.iloc[1], 5.)
        self.assertEqual(before, self.source.read_bytes())

    def test_excluded_positions_are_not_calibration_failures(self):
        with patch.object(sys, 'path', [str(EXAMPLE), *sys.path]):
            from demo_geometry import geometry_fixture
            rows, meta, _ = geometry_fixture()
        rows['analysis_keep'] = True
        rows.loc[rows.index[0], 'analysis_keep'] = False
        with ResultStore(self.source) as store:
            store.save(rows, metadata_values=meta)
        report = export_sqlite(self.source, self.folder, outputs=['trajectories'])
        self.assertEqual(report['admission_counts']['excluded_analysis_keep'], 1)
        self.assertEqual(sum(report['admission_counts'].values()), report['rows'])
        self.assertEqual(report['admission_counts']['excluded_extrapolated'], 1)
        self.assertEqual(report['metric_status_counts'], {'valid': 7, 'extrapolated': 1})
        self.assertEqual(report['valid'], 6)

    def test_pose_role_mapping_stays_with_original_nodes(self):
        from core.pose import decode, encode, make_pose
        with patch.object(sys, 'path', [str(EXAMPLE), *sys.path]):
            from demo_geometry import geometry_fixture
            rows, meta, _ = geometry_fixture()
        pose = make_pose([[20, 10], [20, 20], [20, 30]])
        rows['pose_json'] = encode(pose)
        meta['pose_profiles'] = {encode(list(pose['nodes'])): dict(
            roles=['head', 'thorax', 'abdomen'], labels=['头', '胸', '腹'])}
        with ResultStore(self.source) as store:
            store.save(rows, metadata_values=meta)
        export_sqlite(self.source, self.folder, reference=False)
        data, saved = _metadata_sqlite(self.folder / 'inputs/reviewed.sqlite')
        self.assertEqual(saved['pose_profiles'], meta['pose_profiles'])
        self.assertEqual(decode(data['pose_json'].iloc[0]), pose)

    def test_camera_time_and_portability(self):
        with patch.object(sys, 'path', [str(EXAMPLE), *sys.path]):
            from demo_geometry import geometry_fixture
            rows, meta, _ = geometry_fixture()
        meta.update(video='hidden.mov', info_events=[dict(type='test', start=1, end=8, note='private')])
        with ResultStore(self.source) as store:
            store.save(rows, metadata_values=meta)
        original = self.source.read_bytes()
        result = export_sqlite(self.source, self.folder, outputs=reproduce.OUTPUTS, mode='history',
                               ranges=[(1, 2), (4, 8)])
        self.assertEqual(original, self.source.read_bytes())
        self.assertEqual(result['camera_solution'], 'saved_camera_solution')
        self.assertTrue(result['time_verified'])
        self.assertIsNone(result['history']['matches_reviewed'])
        data, saved = _metadata_sqlite(self.folder / 'inputs/reviewed.sqlite')
        self.assertNotIn(3, data.frame.tolist())
        self.assertNotIn('hidden.mov', str(saved))
        self.assertEqual([(e['start'], e['end']) for e in saved['info_events']], [(1, 2), (4, 8)])
        nested = self.root / 'copy'
        export_sqlite(self.folder / 'inputs/reviewed.sqlite', nested, reference=False)
        self.assertEqual(json.loads((nested / 'analysis_config.json').read_text())['ranges'], [[1, 2], [4, 8]])
        self.assertNotIn('private', str(saved))
        output = pd.read_csv(self.folder / 'reference_results/trajectories.csv').set_index('frame')
        self.assertAlmostEqual(output.at[2, 'distance'], 5.)
        self.assertTrue(pd.isna(output.at[4, 'distance']))
        self.assertFalse(output.at[6, 'point_valid'])
        target = self.folder.rename(self.root / 'portable 分析')
        result = standalone(target)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('PASS speeds.svg', result.stdout)
        config = target / 'analysis_config.json'
        config.write_bytes(config.read_bytes() + b' ')
        self.assertIn('Input changed', standalone(target).stderr)
        self.assertFalse((target / 'results_2').exists())

    @staticmethod
    def boxes():
        return pd.DataFrame([dict(frame=f, track_id=17, x=1.000000000015+f, y=7., w=5., h=6.,
                                  analysis_keep=1, _review_uid=f'u{f}', **{'class':'bee'})
                             for f in (1, 2, 3)])

    def test_journal_steps_unsaved_scope_and_exact_precision(self):
        start = self.boxes()
        mid = start.copy()
        mid.loc[1, 'analysis_keep'] = 0
        mid.loc[0, 'track_id'] = 55
        final = mid.drop(index=2).copy()
        final.loc[3] = dict(start.iloc[2], _review_uid='new', frame=4)
        with ResultStore(self.source) as store:
            for rows in (start, mid, final):
                store.save(rows)
        original = self.source.read_bytes()
        result = export_sqlite(self.source, self.folder, mode='saves', track_ids=[17], ranges=[(1, 4)])
        self.assertTrue(result['history']['matches_saved'])
        self.assertTrue(result['history']['matches_reviewed'])
        self.assertEqual(result['history']['applied'], 2)
        r = subprocess.run([sys.executable, '-B', 'reproduce.py', '--verify', '--save-step', '2'],
                           cwd=self.folder, capture_output=True, timeout=50)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(b'Reference verification passed', r.stdout)
        restored = pd.read_csv(self.folder/'results/save_2.csv', float_precision='round_trip')
        self.assertEqual(restored.frame.tolist(), [2, 3])
        self.assertEqual(restored.analysis_keep.tolist(), [0, 1])
        self.assertEqual(restored.x.tolist(), mid.x.tolist()[1:])
        self.assertNotIn('u2', (self.folder/'inputs/history.json').read_text())
        unsaved = final.copy()
        unsaved.loc[1, 'analysis_keep'] = 1
        snap = ScriptSnapshot(unsaved, {}, [(1, 4)], saved_source=(self.source, 3))
        report = snap.export(self.root/'unsaved', mode='saves')['history']
        self.assertTrue(report['matches_saved'])
        self.assertFalse(report['matches_reviewed'])
        diff = pd.read_csv(self.root/'unsaved/reference_results/replay_differences.csv')
        self.assertEqual(diff.analysis_keep.tolist(), [1, 0])
        self.assertEqual(diff.last_source_step.tolist(), [2, 2])
        self.assertEqual(original, self.source.read_bytes())
        snap.saved_source = (self.source, 2)
        self.assertEqual(snap.export(self.root/'stale', mode='saves')['history']['unavailable'],
                         'saved_revision_changed')

    def test_journal_gap_keeps_only_consistent_suffix(self):
        import sqlite3
        from contextlib import closing
        rows = self.boxes()
        with ResultStore(self.source) as store:
            for value in (2., 3., 4.):
                rows.loc[0, 'y'] = value
                store.save(rows)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute('DELETE FROM manual_edits WHERE edit_id = 1')
        result = export_sqlite(self.source, self.folder, mode='saves')['history']
        self.assertEqual(result['coverage'], 'partial')
        self.assertEqual(result['first_save'], 2)
        self.assertEqual(result['applied'], 1)
        self.assertTrue(result['matches_reviewed'])
        with ResultStore(self.source) as store:
            store.save(rows, compact=True)
        result = export_sqlite(self.source, self.root/'compact', mode='saves')['history']
        self.assertIsNone(result['matches_reviewed'])
        self.assertEqual(result['coverage'], 'unavailable')

    def test_interpolation_policy_archive_and_control(self):
        from core.undo_archive import UndoCodec
        rows = self.boxes()
        rows.loc[1, 'analysis_keep'] = 0
        cmd = EditCommand('interpolate', dict(track_id=17, override_existing=False,
                          anchors=rows.iloc[[0, 2]].to_dict('records')), created_at='20240216_000000')
        codec = UndoCodec(rows)
        wire = codec.encode_extra(cmd)
        self.assertEqual(codec.decode_extra('edit_command', wire).interpolation_rule, 'current')
        wire.pop('interpolation_rule')
        old = codec.decode_extra('edit_command', wire)
        self.assertIsNone(old.interpolation_rule)
        self.assertIsNone(codec.encode_extra(old)['interpolation_rule'])
        history = dict(commands=[old], prior_count=7, base_df=rows, session_fields={})
        snap = ScriptSnapshot(rows, {}, [(1, 3)], history)
        self.assertTrue(snap.export(self.folder, mode='history')['history']['matches_reviewed'])
        report = snap.export(self.root/'control', mode='history', interpolation='current')['history']
        self.assertFalse(report['matches_reviewed'])
        self.assertEqual((report['missing'], report['extra']), (1, 1))
        diff = pd.read_csv(self.root/'control/reference_results/replay_differences.csv')
        self.assertEqual(diff.last_source_step.tolist(), [8, 8])
        self.assertEqual(diff.frame.tolist(), [2, 2])
        self.assertEqual(diff.analysis_keep.tolist(), [0, 1])
        result = standalone(self.root/'control')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Matches reviewed annotations: False', result.stdout)
        history['commands'] = [cmd]
        self.assertFalse(snap.export(self.root/'recorded', mode='history')['history']['matches_reviewed'])
        self.assertTrue(snap.export(self.root/'legacy', mode='history', interpolation='legacy')['history']['matches_reviewed'])

    def test_scope_keeps_chain_and_avoids_unrelated_edits(self):
        from core.script_bundle import _select
        from core.script_history import compile_history
        from core.reviewer_core import V5AnnotationSession
        rows = self.boxes()
        rows.loc[3] = dict(rows.iloc[0], frame=5, track_id=99, _review_uid='unrelated')
        commands = [
            EditCommand('update_box', dict(track_id=99, ranges=[(5, 5)], box=dict(x=120))),
            EditCommand('update_box', dict(track_id=17, ranges=[(2, 2)], box=dict(x=35))),
            EditCommand('set_id', dict(track_id=17, new_id=20, ranges=[(1, 3)])),
            EditCommand('set_id', dict(track_id=20, new_id=77, ranges=[(2, 2)])),
        ]
        config = dict(ranges=[(2, 2)], track_ids=['77'], classes=[])
        calls = []
        original = V5AnnotationSession._apply_command
        def record(session, frame, command, **kw):
            calls.append(len(frame))
            return original(session, frame, command, **kw)
        with patch.object(V5AnnotationSession, '_apply_command', record):
            audit = compile_history(dict(base_df=rows, commands=commands, session_fields={}),
                                    config, _select, lambda: None)
        self.assertEqual(calls, [3, 3, 3])
        self.assertEqual(audit['steps'][0]['skip'], 'outside_scope')
        self.assertEqual(json.loads(next(iter(audit['steps'][-1]['add'])))[3], 35.)
        self.assertFalse(audit['start'])

    def test_one_dimensional_no_fake_speed(self):
        with patch.object(sys, 'path', [str(EXAMPLE), *sys.path]):
            from demo_geometry import ruler_fixture
            rows, meta = ruler_fixture()
        with ResultStore(self.source) as store:
            store.save(rows, metadata_values=meta)
        result = export_sqlite(self.source, self.folder, outputs=reproduce.OUTPUTS)
        self.assertEqual(result['unit'], 'cm_along_ruler')
        self.assertEqual(result['skipped'], ['speeds'])
        data = pd.read_csv(self.folder / 'reference_results/individual_summary.csv')
        self.assertAlmostEqual(data.path_length.iloc[0], 3)
        self.assertTrue(data.mean_speed.isna().all())

    def test_duplicate_breaks_and_cancellation(self):
        data = pd.DataFrame(dict(frame=[1, 2, 2, 3, 4, 5], track_id=1, x=range(6), y=0,
                                 repair_no_link_after=[0, 0, 0, 1, 0, 0]))
        snap = ScriptSnapshot(data, {}, [(1, 5)])
        calls = []
        def cancel():
            calls.append(True)
            if len(calls) == 2:
                raise InterruptedError()
        with self.assertRaises(InterruptedError):
            snap.export(self.folder, check=cancel)
        self.assertEqual(list(self.root.iterdir()), [])
        with self.assertRaises(ValueError):
            snap.export(self.folder, track_ids=[12])
        snap.export(self.folder)
        result = pd.read_csv(self.folder / 'reference_results/trajectories.csv')
        self.assertEqual(result.distance.notna().tolist(), [False]*5 + [True])
        with self.assertRaises(FileExistsError):
            snap.export(self.folder)


class ScriptWindowTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def wait(self, ready):
        start = time.monotonic()
        while not ready() and time.monotonic() - start < 25:
            self.app.processEvents()
            time.sleep(.01)
        self.assertTrue(ready())

    def test_replacement_timeline_keeps_lengths_and_signed_alignment(self):
        from PySide6.QtCore import QPoint,Qt
        from PySide6.QtTest import QTest
        from ui.clip_dialog import ClipTimeline
        bar = ClipTimeline()
        bar.resize(820,38)
        bar.set_tracks([(401,0,151,None,None),(201,-100,51,None,None)])
        self.assertEqual(bar.height(),38)
        self.assertEqual(bar.x(0,151),bar.x(1,51))
        self.assertAlmostEqual(bar.x(0,401)-bar.x(0,1),2*(bar.x(1,201)-bar.x(1,1)))
        seeks = []
        bar.moved.connect(lambda i,k,f:seeks.append((i,k,f)))
        for y in (15,22):
            QTest.mouseClick(bar,Qt.LeftButton,pos=QPoint(310,y))
        self.assertEqual(seeks,[(0,2,151),(1,2,51)])
        bar.set_tracks([(201,0,51,None,None),(401,100,151,None,None)])
        self.assertEqual(bar.x(0,51),bar.x(1,151))

    def test_clip_from_file_controls(self):
        import cv2
        import numpy as np
        from PySide6.QtCore import QPoint,Qt
        from PySide6.QtTest import QTest
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/'demo.avi'
            writer = cv2.VideoWriter(str(src),cv2.VideoWriter_fourcc(*'MJPG'),10,(200,100))
            for i in range(12):
                writer.write(np.full((100,200,3),i*16,np.uint8))
            writer.release()
            w = self.w
            w.session.set_video_info(str(src),fps=10,total_frames=12,width=200,height=100)
            w.update_file_panel()
            w.show()
            api = w.reviewer_api
            def use(name,verb='click',value=None):
                api.call('control',name=name,verb=verb,value=value,allow_actions=True,revision=api.revision())
                self.app.processEvents()
            use('clip_btn','reveal')
            use('clip_btn')
            d = w.clip_dialog
            try:
                self.wait(lambda:getattr(d,'decoded',None))
                self.assertFalse(d.save_annotations.isEnabled())
                use('clip.tabs','index',1)
                d.set_other(src)
                self.assertTrue(d.isWindow() and d.parent() is None)
                self.assertEqual(d.radius.value(),0)
                self.assertTrue(d.output.text().endswith('_aligned.sqlite'))
                self.assertFalse(d.run.isEnabled())
                self.assertTrue(d.sync.isChecked())
                self.assertEqual(d.timeline.tracks[0][3:],(None,None))
                self.assertFalse(d.time_controls.isVisible())
                use('clip.sync')
                d.ranges[0][2].setValue(2)
                d.ranges[1][2].setValue(3)
                use('clip.sync')
                d.ranges[0][2].setValue(4)
                self.assertEqual(d.ranges[1][2].value(),5)
                self.assertEqual(d.tabs.count(),2)
                self.assertEqual(d.shift.value(),1)
                self.assertEqual(d.timeline.x(0,4),d.timeline.x(1,5))
                self.assertEqual(d.source_label.text(),str(src))
                use('clip.tabs','index',0)
                self.wait(lambda:d.requested==d.decoded)
                d.canvas.repaint()
                center = d.canvas.image_rects[0].center().toPoint()
                QTest.mousePress(d.canvas,Qt.LeftButton,pos=center-QPoint(64,34))
                QTest.mouseRelease(d.canvas,Qt.LeftButton,pos=center+QPoint(64,34))
                self.assertTrue(0<d.canvas.crop[2]<200)
                self.assertTrue(d.canvas.single)
                self.assertIsNone(d.canvas.pictures[1])
                self.assertFalse(d.copy.isEnabled())
                self.assertEqual(len(d.timeline.tracks),1)
                start = QPoint(round(d.timeline.x(0,1)),29)
                end = QPoint(round(d.timeline.x(0,3)),29)
                QTest.mousePress(d.timeline,Qt.LeftButton,pos=start)
                QTest.mouseMove(d.timeline,end)
                QTest.mouseRelease(d.timeline,Qt.LeftButton,pos=end)
                self.assertEqual(d.span(0),(3,12))
                use('clip.full')
                self.assertEqual(d.canvas.crop,(0,0,200,100))
                d.add_time.click()
                d.action.setCurrentIndex(1)
                self.assertEqual(len(d.intervals),2)
                self.assertEqual(d.intervals[1],('remove',4,4))
                anchor = QPoint(round(d.timeline.x(0,4))+3,29)
                QTest.mousePress(d.timeline,Qt.LeftButton,pos=anchor)
                end = QPoint(round(d.timeline.x(0,7)),29)
                QTest.mouseMove(d.timeline,end)
                QTest.mouseRelease(d.timeline,Qt.LeftButton,pos=end)
                self.assertEqual(d.intervals[1],('remove',4,7))
                d.drop_time.click()
                d.add_area.click()
                d.area_action.setCurrentIndex(1)
                d.set_crop(5,0,45,100)
                d.canvas.repaint()
                picture = d.canvas.image_rects[0]
                handle = QPoint(round(picture.left()+5*picture.width()/200),round(picture.center().y()))
                QTest.mousePress(d.canvas,Qt.LeftButton,pos=handle)
                QTest.mouseRelease(d.canvas,Qt.LeftButton,pos=QPoint(round(picture.left()+4),handle.y()))
                self.assertEqual(d.areas[1],('exclude',0,0,50,100))
                self.assertIn('150 × 100',d.summary.text())
                self.assertEqual(len(d.areas),2)
                d.drop_area.click()
                self.wait(lambda:d.requested==d.decoded)
                d.play.click()
                self.wait(lambda:d.ranges[0][2].value()>4)
                self.assertTrue(d.timer.isActive())
                self.assertIsNotNone(d.canvas.pictures[0])
                d.play.click()
                self.wait(lambda:d.requested==d.decoded)
            finally:
                d.reject()

    def test_replay_numbered_steps_and_empty_canvas(self):
        from ui.script_replay import ReplayTimeline,Comparison
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from collections import Counter
        bar = ReplayTimeline()
        bar.resize(600,41)
        bar.end,bar.marks = 800,[5,6,7,770]
        bar.setEnabled(True)
        groups = bar.clusters()
        self.assertEqual([g[2] for g in groups],['1–3','4'])
        bar.step = 1
        selected = []
        bar.select.connect(selected.append)
        QTest.mouseClick(bar,Qt.LeftButton,pos=groups[0][0].center().toPoint())
        self.assertEqual(selected,[2])
        view = Comparison()
        view.resize(660,320)
        view.data = Counter(),Counter(),(100,200),False
        image = view.grab().toImage()
        self.assertEqual(image.pixelColor(165,140).name(),'#000000')
        self.assertEqual(image.pixelColor(12,140).name(),'#17212b')

    def test_replay_source_and_comparison_gestures(self):
        from PySide6.QtCore import Qt, QPoint, QPointF
        from PySide6.QtGui import QWheelEvent, QImage
        from PySide6.QtTest import QTest
        from media.analysis_clock import source_video_fingerprint
        from ui.script_dialog import show_script_dialog
        from types import SimpleNamespace
        from collections import Counter
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'source.png'
            image = QImage(100,60,QImage.Format_RGB32)
            image.fill(Qt.red)
            self.assertTrue(image.save(str(path)))
            dialog = show_script_dialog(self.w)
            dialog.tabs.setCurrentIndex(1)
            panel = dialog.replay
            panel.model = SimpleNamespace(video=dict(width=100,height=60),fingerprint='mismatch',
                position=0,steps=[],view=lambda _: (Counter(),Counter()))
            panel.set_source(path)
            self.assertFalse(panel.show_source.isChecked())
            panel.model.fingerprint = source_video_fingerprint(path)
            panel.set_source(path)
            self.assertEqual(panel.source_path.text(),str(path))
            self.wait(lambda: panel.pending is None)
            canvas = panel.canvas
            self.assertIsNotNone(canvas.image,panel.picture_status.text())
            self.assertEqual(canvas.image.pixelColor(5,5),Qt.red)
            panel.layout_mode.setCurrentIndex(1)
            self.assertTrue(canvas.wipe)
            center = canvas.rect().center()
            QTest.mousePress(canvas,Qt.LeftButton,pos=center)
            QTest.mouseMove(canvas,center+QPoint(30,0))
            QTest.mouseRelease(canvas,Qt.LeftButton,pos=center+QPoint(30,0))
            self.assertGreater(canvas.ratio,.5)
            for linked in [True,False]:
                panel.link.setChecked(linked)
                QTest.mousePress(canvas,Qt.MiddleButton,pos=QPoint(50,50))
                QTest.mouseMove(canvas,QPoint(70,60))
                QTest.mouseRelease(canvas,Qt.MiddleButton,pos=QPoint(70,60))
                self.assertEqual(canvas.pan[0]==canvas.pan[1],linked)
                canvas.wheelEvent(QWheelEvent(QPointF(50,50),QPointF(50,50),QPoint(),QPoint(0,120),
                    Qt.NoButton,Qt.ControlModifier,Qt.ScrollUpdate,False))
                self.assertEqual(canvas.zoom[0]==canvas.zoom[1],linked)
            panel.buttons.setEnabled(True)
            panel.frame.setRange(1,20)
            panel.frame.setValue(5)
            canvas.wheelEvent(QWheelEvent(QPointF(50,50),QPointF(50,50),QPoint(),QPoint(0,120),
                Qt.NoButton,Qt.NoModifier,Qt.ScrollUpdate,False))
            self.assertEqual(panel.frame.value(),4)
            dialog.activateWindow()
            self.app.processEvents()
            QTest.keyClick(canvas,Qt.Key_R)
            self.assertTrue(panel.reverse.isChecked())
            QTest.keyClick(canvas,Qt.Key_Space)
            self.assertTrue(panel.timer.isActive())
            panel.stop()
            panel.reset_btn.click()
            self.assertEqual(canvas.zoom,[1.,1.])
            self.assertEqual(canvas.pan,[QPointF(),QPointF()])
            self.assertEqual(canvas.ratio,.5)
            panel.show_source.setChecked(False)
            self.assertIsNone(canvas.image)
            dialog.reject()

    def test_background_and_readonly(self):
        api = self.w.reviewer_api
        self.assertIn('script_btn', api.call('controls'))
        self.assertEqual(api.call('annotations')['total'], 2)
        self.assertTrue(api.call('image')['png'].startswith(b'\x89PNG'))
        with self.assertRaises(PermissionError):
            api.call('seek', frame=3)
        with self.assertRaises(KeyError):
            api.call('close', allow_actions=True)
        with self.assertRaises(ValueError):
            api.call('update_box', uid='orig:1', revision=[-1], box={}, allow_actions=True)
        futures = []
        thread = threading.Thread(target=lambda: futures.append(api.submit('state')))
        thread.start()
        thread.join()
        self.wait(futures[0].done)
        self.assertEqual(futures[0].result()['frame'], 5)
        with patch.object(self.w, 'seek_frame') as seek:
            api.call('seek', frame=6, allow_actions=True)
            seek.assert_called_once_with(6, preserve_playback=False)

    def test_live_history_partial_and_unsaved(self):
        w = self.w
        session = w.session
        session.add_command(EditCommand('update_box', dict(target_uids=['orig:4'], box=dict(x=75))))
        self.assertEqual(w.reviewer_api.call('annotations')['rows'][0]['x'], 75)
        snap = w.reviewer_api.call('snapshot', history=True)
        snap.history['commands'].insert(0, EditCommand('unknown_command'))
        snap.history['commands'].append(EditCommand('batch_edit', {'commands':[{'op':'update_box', 'params':2}]}))
        session.undo()
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / 'test'
            report = snap.export(dest, mode='history', track_ids=[1], classes=['bee'], ranges=[(4, 6)])
            self.assertEqual(report['history']['applied'], 1, report)
            self.assertTrue(report['history']['matches_reviewed'], report)
            self.assertEqual(report['history']['skipped'], 2)
            saved = pd.read_csv(dest / 'reference_results/trajectories.csv')
            self.assertEqual(saved.x_raw.tolist(), [40,75,60])
            actual = standalone(dest)
            self.assertEqual(actual.returncode, 0, actual.stderr)
            self.assertEqual(w.reviewer_api.call('annotations')['rows'][0]['x'], 50)
            snap.history['commands'] = snap.history['commands'][:1]
            report = snap.export(Path(tmp) / 'mismatch', mode='history')
            self.assertFalse(report['history']['matches_reviewed'])

    def test_saved_undo_and_real_api_edit(self):
        w = self.w
        api = w.reviewer_api
        revision = api.call('state')['revision']
        with patch.object(w, 'prepare_for_annotation_edit', return_value=True), \
                patch.object(w, 'require_video_index', return_value=True), patch.object(w, 'after_model_changed'):
            self.assertTrue(api.call('update_box', allow_actions=True, revision=revision, uid='orig:4',
                                     box=dict(x=91, y=21, w=5, h=6)))
        self.assertEqual(api.call('annotations')['rows'][0]['x'], 91)
        self.assertNotEqual(api.call('state')['revision'], revision)
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'with_history.sqlite'
            target = Path(tmp) / 'script'
            with ResultStore(source) as store:
                store.save(w.session.working_df, undo_state=w.capture_saved_undo_state(),
                           metadata_values=dict(info_points=dict(analysis_start_frame=4, analysis_end_frame=6,
                               markers={'analysis_start_frame_2':8, 'analysis_end_frame_2':9})))
            result = export_sqlite(source, target, mode='history')
            self.assertEqual(result['rows'], 10)
            self.assertTrue(result['history']['matches_reviewed'], result)
            self.assertEqual(result['history']['applied'], 1)
            self.assertEqual(json.loads((target / 'analysis_config.json').read_text())['ranges'], [[4,6],[8,9]])

    def test_replay_id_changes_across_scope(self):
        w = self.w
        w.session.add_command(EditCommand('set_id', dict(track_id=1, new_id=9, ranges=[(3, 7)])))
        w.session.add_command(EditCommand('delete', dict(track_id=9, ranges=[(6, 6)])))
        snap = w.reviewer_api.call('snapshot', history=True)
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'subset'
            report = snap.export(output, mode='history', track_ids=[9])
            self.assertTrue(report['history']['matches_reviewed'], report)
            self.assertEqual(report['history']['applied'], 2)
            self.assertEqual(report['rows'], 4)
            replay = pd.read_csv(output / 'reference_results/replayed_boxes.csv')
            self.assertEqual(replay.frame.tolist(), [3, 4, 5, 7])

    def test_chinese_and_cancellation(self):
        from app.i18n import install
        install(self.app, 'zh_CN')
        self.addCleanup(install, self.app, 'en')
        w = self.w
        w.script_btn.click()
        dlg = w.script_dialog
        self.assertEqual(w.script_btn.text(), '脚本')
        self.assertEqual(dlg.tabs.tabText(1), '导入与重放')
        self.assertEqual(dlg.mode.displayText(dlg.mode.currentText()), '使用当前标注')
        dlg.mode.setCurrentIndex(1)
        self.assertEqual(dlg.mode.displayText(dlg.mode.currentText()), '重放编辑命令')
        self.assertFalse(dlg.interpolation.isHidden())
        dlg.mode.setCurrentIndex(2)
        self.assertEqual(dlg.mode.displayText(dlg.mode.currentText()), '重放保存记录')
        self.assertTrue(dlg.interpolation.isHidden())
        dlg.mode.setCurrentIndex(0)
        with tempfile.TemporaryDirectory() as tmp:
            dlg.destination.setText(str(Path(tmp) / 'cancelled'))
            dlg.export_btn.click()
            dlg.reject()
            self.wait(lambda: dlg.worker is None)
            self.assertEqual(dlg.status.text(), '导出已取消。')
            self.assertEqual(list(Path(tmp).iterdir()), [])
            dlg.reject()

    def test_zip_and_startup_replay(self):
        from app.review_launch import launch_args, install
        from core.script_replay import Replay
        import zipfile
        with self.assertRaises(ValueError):
            launch_args(['--replay-play'])
        with self.assertRaises(ValueError):
            launch_args(['--replay','r.zip','--video','clip.mp4'])
        w = self.w
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder) / 'test.zip'
            w.script_btn.click()
            d = w.script_dialog
            self.assertFalse(d.isModal())
            self.assertTrue(d.destination.text().endswith('.zip'))
            d.destination.setText(str(package))
            d.mode.setCurrentIndex(1)
            d.export_btn.click()
            self.wait(lambda: d.worker is None)
            self.assertTrue(zipfile.is_zipfile(package), d.status.text())
            self.assertEqual(Replay(package).frames, sorted(w.session.working_df.frame.unique()))
            d.reject()
            d = install(w, ['--replay',str(package),'--replay-step','0'])
            self.wait(lambda: d.worker is None)
            self.assertIsNotNone(d.replay.model,d.status.text())
            import shutil
            if shutil.which('ffmpeg'):
                movie = Path(folder)/'comparison.mp4'
                d.replay.export_comparison(movie)
                self.assertIsNotNone(d.worker,d.status.text())
                d.reject()
                self.wait(lambda: d.worker is None)
                self.assertFalse(movie.exists())
                d.replay.export_comparison(movie)
                self.wait(lambda: d.worker is None)
                self.assertTrue(movie.is_file(),d.status.text())
                self.assertIn('href=',d.status.text())
            d.reject()
            with zipfile.ZipFile(package, 'a') as z:
                z.writestr('other/manifest.json', '{}')
            with self.assertRaises(ValueError):
                Replay(package)

    def test_default_button_and_invalid_ranges(self):
        w = self.w
        with tempfile.TemporaryDirectory() as folder:
            w.session.annotation_path = Path(folder) / 'session.sqlite'
            before = w.session.working_df.copy()
            w.script_btn.click()
            dialog = w.script_dialog
            self.assertEqual(dialog.ranges.text(), '1-100')
            dialog.destination.setText(str(Path(folder) / 'session_script'))
            dialog.ranges.setText('1-999')
            dialog.export_btn.click()
            self.assertIsNone(dialog.worker)
            dialog.ranges.setText('1-100')
            dialog.export_btn.click()
            self.wait(lambda: dialog.worker is None)
            path = Path(folder) / 'session_script'
            self.assertTrue((path / 'manifest.json').is_file(), dialog.status.text())
            manifest = json.loads((path / 'manifest.json').read_text(encoding='utf8'))
            self.assertEqual(manifest['application'], 'Annotation Reviewer')
            self.assertEqual((path / 'README.md').read_text(encoding='utf8').splitlines()[0],
                             '# Annotation Reviewer Script')
            self.assertFalse(w.session.annotation_path.exists())
            pd.testing.assert_frame_equal(before, w.session.working_df)
            dialog.mode.setCurrentIndex(1)
            dialog.reference.setChecked(False)
            dialog.ids.setText('2')
            dialog.export_btn.click()
            self.wait(lambda: dialog.worker is None)
            second = Path(folder) / 'session_script_2'
            self.assertFalse((second / 'reference_results').exists())
            run = standalone(second, verify=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(pd.read_csv(second / 'results/trajectories.csv').track_id.unique().tolist(), [2])
            dialog.reject()
