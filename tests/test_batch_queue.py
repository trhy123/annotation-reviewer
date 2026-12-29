import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QItemSelectionModel, QProcess
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from test_inference_ui import InferenceHarness
from ui.inference_dialogs import BatchInferenceDialog
from ui.tables import table_row_for_source_index


class BatchQueueTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.main = InferenceHarness(self.root)
        self.batch = BatchInferenceDialog(self.main)
        self.batch.auto_parallel_check.setChecked(False)
        self.batch.parallel_spin.setValue(2)
        self.batch.jobs = [dict(video=str(self.root / f'v{i}.mp4'), status='pending', frame=0, total=10) for i in range(5)]
        self.launched = []
        def launch(video, output, batch_dialog):
            index = batch_dialog.current_index
            proc = QProcess(self.batch)
            control = self.root / f'{index}-{len(self.launched)}.ctl'
            control.write_text('run')
            proc.setProperty('control_file', str(control))
            self.launched.append((index, proc, copy.deepcopy(batch_dialog.run_config)))
            return proc
        self.main.start_inference_process = Mock(side_effect=launch)
        self.batch.refresh_table()

    def tearDown(self):
        self.batch.stop_requested = True
        self.batch.active_processes.clear()
        self.batch.summary_timer.stop()
        self.batch.close()
        self.main.close()
        self.batch.deleteLater()
        self.main.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def select(self, *indices):
        self.batch.table.clearSelection()
        for index in indices:
            row = table_row_for_source_index(self.batch.table, index)
            self.batch.table.selectionModel().select(self.batch.table.model().index(row, 0), QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)

    def test_still_group_owns_independent_outputs(self):
        self.batch.jobs = []
        self.batch.queue_order = []
        paths = [str(self.root/f'{i}.png') for i in range(2)]
        self.main.inference_batch_size_spin.setValue(2)
        self.batch.mode_combo.setCurrentIndex(self.batch.mode_combo.findData('raw-postprocess'))
        self.batch.add_video_paths(paths)
        self.batch.start_batch()
        self.assertEqual(len(self.launched),1)
        proc = self.launched[0][1]
        for i in range(2):
            self.batch.handle_worker_event(dict(event='image_done',offset=i,result=f'{i}.sqlite'),proc)
        self.batch.process_finished(proc,True)
        self.assertEqual([(j['status'],j['total'],j['output']) for j in self.batch.jobs],
                         [('done',1,'0.sqlite'),('done',1,'1.sqlite')])

    def test_bout_selection_auto_roi_output_and_index_queue(self):
        import json
        from app.config import resolve_boutlist_path
        from core.boutlist_edit import BoutlistEditor
        from core.reviewer_core import read_boutlist
        from media.analysis_clock import source_video_fingerprint
        from ui.boutlist_dialog import BoutSelectDialog
        from ui.video_index_dialog import VideoIndexDialog
        from unittest.mock import patch
        csv = self.root/'bouts.csv'
        csv.write_text('origin_video_file,roi_file,comment\na.mp4,,001\nb.mp4,roi.json,002\n',encoding='utf8')
        for name in ('a','b'):
            (self.root/(name+'.mp4')).write_bytes(name.encode())
        video = self.root/'b.mp4'
        roi = dict(schema='annotation-reviewer.roi',version=1,enabled=True,shapes=[],
                   video=dict(video_sample_sha256=source_video_fingerprint(video)))
        (self.root/'roi.json').write_text(json.dumps(roi))
        self.main.resolve_video_from_boutlist = resolve_boutlist_path
        self.main.open_batch_inference_dialog = Mock()
        self.main.batch_dialog = self.batch
        self.main.open_video_indexes = Mock()
        self.main.video_index_dialog = VideoIndexDialog(self.main)
        chooser = BoutSelectDialog(read_boutlist(csv,raw_columns=True),self.main,editor=BoutlistEditor(csv))
        self.addCleanup(chooser.close)
        chooser.table.clearSelection()
        chooser.index_button.click()
        self.assertEqual(len(self.main.video_index_dialog.jobs),2)
        self.assertTrue(self.main.video_index_dialog.beside.isChecked())
        chooser.table.selectRow(1)
        with patch.object(self.batch,'probe_total_frames',return_value=5):
            chooser.batch_button.click()
        job = self.batch.jobs[-1]
        self.assertEqual(Path(job['video']),video.resolve())
        self.assertEqual(job['roi'],roi)
        self.assertEqual(job['roi_source'],'Boutlist')
        from ui.batch_roi import tooltip
        self.assertEqual(Path(tooltip(job,'')).resolve(), (self.root/'roi.json').resolve())
        output=self.root/'test.sqlite'
        output.touch()
        job.update(output=str(output), status='done')
        self.batch.run_mode='raw-postprocess'
        proc=QProcess(self.batch)
        self.batch.active_processes[proc]=len(self.batch.jobs)-1
        with patch.object(self.batch,'start_more'):
            self.batch.process_finished(proc,True)
        table=read_boutlist(csv,raw_columns=True)
        self.assertEqual(table.annotation_file.tolist(),['',str(output.resolve())])
        self.assertEqual(table.comment.tolist(),['001','002'])

    def test_find_per_video_copies_current_search_and_filter(self):
        from ui.batch_roi import resolve, summary
        panel = self.main.region_panel = Mock()
        panel.search_options.return_value = dict(kind='ellipse', count=3, inner=65, scale_percent=90)
        panel.apply_options.return_value = dict(filter='keypoint', keypoint='left_eye', input='mask')
        job = dict(video='test.avi', roi_mode='fit')
        resolve(self.batch, job)
        self.assertEqual(job['roi_search']['apply']['keypoint'],'left_eye')
        self.assertEqual(summary(job), 'Ellipse × 3 · 90%')

    def test_import_path_list_deduplicates_and_resolves_relative_paths(self):
        from unittest.mock import patch
        clip=self.root/'has space.mp4'
        clip.touch()
        path=self.root/'paths.txt'
        path.write_text(f'"{clip.name}"\n\n{clip}\n',encoding='utf-8-sig')
        with patch('ui.inference_dialogs.QFileDialog.getOpenFileName',return_value=(str(path),'')), \
             patch.object(self.batch,'probe_total_frames',return_value=10):
            self.batch.list_btn.click()
        self.assertEqual([j['video'] for j in self.batch.jobs[5:]],[str(clip.resolve())])

    def test_roi_manifest_uses_fingerprint_and_holds_only_unmatched_jobs(self):
        import json
        from media.analysis_clock import source_video_fingerprint
        from core.inference_roi import load_roi
        batch = self.batch
        batch.jobs = batch.jobs[:2]
        one, two = (Path(job['video']) for job in batch.jobs)
        one.write_bytes(b'renamed')
        two.write_bytes(b'different')
        digest = source_video_fingerprint(one)
        roi = dict(schema='annotation-reviewer.roi', version=1, enabled=True,
                   video=dict(width=200, height=100, video_sample_sha256=digest),
                   shapes=[dict(op='include', type='circle', center=[10, 11], radius=5)])
        source = two.with_suffix('.roi.json')
        source.write_text(json.dumps(roi))
        with self.assertRaisesRegex(ValueError, 'fingerprint'):
            load_roi(source, two, automatic=True)
        path = self.root / 'videos.roi-batch.json'
        record = dict(video=two.name, video_sample_sha256=digest, roi=source.name)
        manifest = dict(schema='annotation-reviewer.roi-batch', version=1, jobs=[record])
        path.write_text(json.dumps(manifest))
        batch.refresh_table()
        self.select(0, 1)
        batch.roi_mode.setCurrentIndex(batch.roi_mode.findData('file'))
        batch.roi_path.setText(str(path))
        batch.roi_apply.click()
        self.assertEqual(batch.jobs[0]['roi'], roi)
        self.assertTrue(batch.jobs[1]['roi_error'])
        self.assertIn('1 in / 0 out', batch.table.item(table_row_for_source_index(batch.table, 0), 5).text())
        batch.start_batch()
        self.assertEqual([i for i, _, _ in self.launched], [0])
        self.assertEqual(batch.jobs[1]['status'], 'error')
        self.select(0, 1)
        batch.roi_mode.setCurrentIndex(batch.roi_mode.findData('off'))
        batch.roi_apply.click()
        self.assertEqual(batch.jobs[0]['roi_mode'], 'file')
        self.assertFalse(batch.jobs[1]['roi_error'])
        self.assertEqual(batch.jobs[1]['roi_mode'], 'off')
        manifest['jobs'].append(record)
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'exactly one'):
            load_roi(path, one)

    def test_same_video_batch_replays_keep_separate_roles_and_roi(self):
        import json
        from core.annotation_store import ResultStore
        from inference.raw_inference_cache import RawCacheWriter, read_metadata
        from ui.batch_roi import resolve
        video = self.main.session.video_path
        video.touch()
        raw = self.root / 'common.sqlite'
        writer = RawCacheWriter(raw, dict(video_path=str(video), video_fingerprint={'size': 0},
                                          pose_profiles={}, total_frames=1))
        writer.add_frame(1, dict(xywh=[], cls=[], conf=[], id=None))
        writer.finish()
        writer.close()
        roles = lambda label: {'["0","1"]': dict(roles=['thorax','head'], labels=['胸',label])}
        roi = lambda x: dict(schema='annotation-reviewer.roi', version=1, enabled=True,
                             video=dict(width=100, height=80),
                             shapes=[dict(op='include', type='circle', center=[x,40], radius=20)])
        projects = [self.root / name for name in ('a.sqlite', 'b.sqlite')]
        for path, label, x in zip(projects, ('旧头', '头B'), (25,75)):
            with ResultStore(path) as store:
                store.raw_source(raw)
                store.set_metadata(dict(pose_profiles=roles(label), inference_roi=roi(x)))
                store.db.commit()
        self.main.session.metadata = dict(raw_cache=str(projects[0]), raw_metadata=read_metadata(raw),
                                          pose_profiles=roles('头A'), inference_roi=roi(30))
        panel = self.main.region_panel = Mock()
        panel.for_video.return_value = roi(30)
        self.batch.run_mode = 'replay'
        self.batch.jobs = [dict(raw_cache=str(path), video=str(video)) for path in projects]
        for i, (label, x) in enumerate([('头A', 30), ('头B', 75)]):
            self.batch.current_index = i
            job = self.batch.jobs[i]
            resolve(self.batch, job)
            self.assertEqual(job['roi'], roi(x))
            _, _, args, _ = self.main.inference_ui.prepare_launch(video, self.root, self.batch)
            cfg = Path(args[args.index('--postprocess-config')+1])
            self.addCleanup(cfg.unlink, missing_ok=True)
            settings = json.loads(cfg.read_text(encoding='utf-8'))
            self.assertEqual(settings['pose_profiles'], roles(label))
            self.assertEqual(settings['inference_roi'], roi(x))

    def test_priority_delay_and_parallel_limit(self):
        self.assertFalse(self.batch.clear_btn.isEnabled())
        self.select(0, 1)
        self.batch.delay_selected()
        self.assertEqual(self.batch.queue_order, [2, 3, 4, 0, 1])
        self.select(3, 4, 1)
        self.batch.start_batch()
        self.assertEqual([i for i, _, _ in self.launched], [3, 4])
        self.assertEqual(self.batch.queue_order[0], 1)
        self.assertEqual(self.batch.order_text(3), '0')
        self.assertEqual(self.batch.order_text(1), '1')
        self.batch.process_finished(self.launched[0][1], True)
        self.assertEqual([i for i, _, _ in self.launched], [3, 4, 1])
        self.assertEqual(self.batch.order_text(3), '')

    def test_remove_running_waits_for_exit_and_never_shifts_other_indices(self):
        self.batch.start_batch()
        self.select(0, 3)
        self.batch.clear_jobs()
        self.assertEqual(self.batch.jobs[0]['status'], 'removing')
        self.assertTrue(self.batch.jobs[3]['removed'])
        self.assertEqual(Path(self.launched[0][1].property('control_file')).read_text(), 'stop')
        self.assertEqual(self.batch.active_processes[self.launched[1][1]], 1)
        self.batch.process_finished(self.launched[0][1], False)
        self.assertTrue(self.batch.jobs[0]['removed'])
        self.assertIsNone(table_row_for_source_index(self.batch.table, 0))
        self.assertEqual(self.launched[-1][0], 2)

    def test_worker_crash_is_not_a_requested_stop(self):
        self.batch.start_batch()
        first, second = (entry[1] for entry in self.launched[:2])
        self.batch.request_stop(second, 1)
        for proc in (first, second):
            proc.setProperty('worker_error', 'Process crashed')
            self.batch.process_finished(proc, False)
        self.assertEqual(self.batch.jobs[0]['status'], 'error')
        self.assertIn('Process crashed', self.batch.jobs[0]['output'])
        self.assertEqual(self.batch.jobs[1]['status'], 'stopped')

    def test_selected_and_global_pause_resume_stop(self):
        self.batch.start_batch()
        self.select(0, 2)
        self.batch.pause_current()
        self.assertEqual(Path(self.launched[0][1].property('control_file')).read_text(), 'pause')
        self.assertEqual(Path(self.launched[1][1].property('control_file')).read_text(), 'run')
        self.assertEqual(self.batch.jobs[2]['status'], 'paused')
        self.batch.start_batch()
        self.assertEqual(Path(self.launched[0][1].property('control_file')).read_text(), 'run')
        self.batch.handle_worker_event({'event': 'paused'}, self.launched[0][1])
        self.assertEqual(self.batch.jobs[0]['status'], 'running')
        self.assertEqual(self.batch.queue_order[0], 2)
        self.select()
        self.batch.pause_current()
        self.assertTrue(self.batch.stop_requested)
        self.assertTrue(all(j['status'] in {'pausing', 'paused'} for j in self.batch.jobs))
        self.batch.start_batch()
        self.assertFalse(self.batch.stop_requested)
        self.select(1)
        self.batch.stop_current()
        self.assertEqual(Path(self.launched[1][1].property('control_file')).read_text(), 'stop')
        self.assertEqual(Path(self.launched[0][1].property('control_file')).read_text(), 'run')
        self.select()
        self.batch.stop_current()
        self.assertTrue(self.batch.stop_requested)
        self.assertEqual(self.batch.queue_order, [])

    def test_later_launch_uses_new_postprocess_config(self):
        self.batch.start_batch()
        old = self.launched[0][2]['parameters']['MAX_INTERP_SECONDS']
        revised = self.main.inference_ui.effective_config()
        revised['parameters']['MAX_INTERP_SECONDS'] = old + .1
        self.main.inference_ui.set_config(revised)
        self.batch.process_finished(self.launched[0][1], True)
        self.assertEqual(self.launched[-1][2]['parameters']['MAX_INTERP_SECONDS'], old + .1)
        self.assertEqual(self.launched[1][2]['parameters']['MAX_INTERP_SECONDS'], old)

    def test_auto_measures_before_admitting_and_uses_selected_gpu(self):
        import time
        from inference.resources import admission_limit, gpu_uuid
        self.assertEqual(gpu_uuid('GPU-0840A652'), gpu_uuid('0840a652'))
        gib=1<<30;profile=("model",)
        resources=dict(sampled=time.monotonic(), ram_total=64*gib, ram_free=48*gib,
            gpus={"selected":dict(total=12*gib,free=2*gib),"other":dict(total=80*gib,free=75*gib)})
        measured={profile:dict(ram_peak=gib,gpu_peak=4*gib,gpu_uuid="selected")}
        self.assertEqual(admission_limit(4,[],profile,{},resources),1)
        self.assertEqual(admission_limit(4,[dict(warmed=False)],profile,measured,resources),1)
        self.assertEqual(admission_limit(4,[dict(warmed=True)],profile,measured,resources),1)
        resources["gpus"]["selected"]["free"]=10*gib
        self.assertEqual(admission_limit(4,[dict(warmed=True)],profile,measured,resources),2)
        resources["ram_free"]=2*gib
        self.assertEqual(admission_limit(4,[dict(warmed=True)],profile,measured,resources),1)

    def test_oom_retry_halves_batches_without_losing_or_reordering_frames(self):
        from inference.resources import predict_batches
        class Model:
            predictor=None
            calls=[]
            def predict(self, source, batch, **kwargs):
                self.calls.append(batch)
                if batch>2:raise RuntimeError("CUDA out of memory")
                return source if isinstance(source,list) else [source]
        model=Model();changes=[]
        result=predict_batches(model,"predict",list(range(8)),{},resized=changes.append)
        self.assertEqual(result,list(range(8)))
        self.assertEqual(changes,[4,2])
        self.assertEqual(model.calls,[8,4,2,2,2,2])
        class Bad:
            def predict(self, *args, **kw):raise RuntimeError("bad model")
        with self.assertRaisesRegex(RuntimeError,"bad model"):
            predict_batches(Bad(),"predict",[1,2],{})

    def test_delete_key_removes_selected_queued_task(self):
        self.batch.show()
        self.select(2)
        self.batch.table.setFocus()
        self.app.processEvents()
        QTest.keyClick(self.batch.table, Qt.Key.Key_Delete)
        self.assertTrue(self.batch.jobs[2].get('removed'))
        self.assertEqual(self.batch.table.rowCount(), 4)
        self.assertFalse(self.batch.isModal())
