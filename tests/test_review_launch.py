from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import os
import pandas as pd

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QCoreApplication, QEvent
from app.review_launch import open_documents, open_review_queue, open_review_target, queue_from_args, launch_args, install
from core.review_queue import read_queue, target_ids
from ui.review_queue import ReviewQueue, DEFAULT_QUEUE_WIDTH
from core.annotation_store import ResultStore


class InferenceLaunchTests(unittest.TestCase):
    def test_main_command_validates_all_inputs_before_starting_worker(self):
        import json
        from app import inference_launch as cli
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'ANNOTATION_REVIEWER_LAUNCH_CWD':folder}):
            root=Path(folder);(root/'one.mp4').touch();(root/'model.pt').touch()
            with patch.object(cli,'SETTINGS_INI_PATH',root/'settings.ini'),patch.object(cli.subprocess,'Popen') as started:
                code=cli.main(['--video','one.mp4','--video','missing.mp4','--model','model.pt','--report','report.json'])
                self.assertEqual(code,1);started.assert_not_called()
                report=json.loads((root/'report.json').read_text(encoding='utf-8'))
                self.assertFalse(report['ok']);self.assertEqual(report['jobs'],[])
                self.assertIn('missing.mp4',report['error'])
                self.assertEqual(cli.main(['--video','one.mp4','--model','missing.pt']),1)
                started.assert_not_called()

    def test_batch_reuses_worker_settings_and_relative_list_with_deduplication(self):
        import json
        from unittest.mock import MagicMock
        from app import inference_launch as cli
        from PySide6.QtCore import QSettings
        from app.settings import write_postprocess_settings
        from inference.inference_config import load_config,default_preset
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'ANNOTATION_REVIEWER_LAUNCH_CWD':folder}):
            root=Path(folder);(root/'lists').mkdir()
            for name in ('one.mp4','two.mp4','model.pt'):(root/name).touch()
            (root/'lists/videos.txt').write_text('../two.mp4\n../one.mp4\n',encoding='utf-8-sig')
            settings=QSettings(str(root/'settings.ini'),QSettings.IniFormat)
            settings.setValue('inference/model_path',str(root/'model.pt'))
            settings.setValue('inference/device','cpu');settings.setValue('inference/yolo_batch_size',3)
            settings.setValue('inference/decode_backend','opencv')
            config=load_config(default_preset());write_postprocess_settings(settings,config);settings.sync()
            worker=MagicMock();worker.__enter__.return_value=worker;worker.stdout=['started\n'];worker.wait.return_value=0
            with patch.object(cli,'SETTINGS_INI_PATH',root/'settings.ini'), \
                    patch.object(cli,'worker_command',return_value=('Worker',[])), \
                    patch.object(cli,'load_class_catalog',return_value=({4:'ant',7:'fly'},())), \
                    patch.object(cli.subprocess,'Popen',return_value=worker) as started:
                code=cli.main(['--video','one.mp4','--input-list','lists/videos.txt','--output-dir','results','--report','report.json'])
            self.assertEqual(code,0);self.assertEqual(started.call_count,2)
            for call in started.call_args_list:
                command=call.args[0]
                self.assertEqual(command[command.index('--device')+1],'cpu')
                self.assertEqual(command[command.index('--yolo-batch-size')+1],'3')
                self.assertEqual(json.loads(command[command.index('--class-names')+1]),{'4':'ant','7':'fly'})
                saved=Path(command[command.index('--postprocess-config')+1])
                self.assertEqual(json.loads(saved.read_text(encoding='utf-8')),config)
            report=json.loads((root/'report.json').read_text(encoding='utf-8'))
            self.assertTrue(report['ok']);self.assertEqual(len(report['jobs']),2)
            self.assertTrue(all(Path(job['output']).is_relative_to((root/'results').resolve()) for job in report['jobs']))

    def test_inference_and_legacy_detect_dispatch_has_no_gui_or_inference_import(self):
        import subprocess,sys
        code="""import sys
from app.launch import main
sys.argv=['Reviewer',sys.argv[1],'--help']
try:main()
except SystemExit as result:assert result.code==0
assert 'ui.window' not in sys.modules
assert 'torch' not in sys.modules
assert 'ultralytics' not in sys.modules
"""
        for command in ('inference', 'detect'):
            with self.subTest(command=command):
                result = subprocess.run([sys.executable, '-c', code, command],
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('--input-list', result.stdout)


class ReviewLaunchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])

    def test_relative_queue_and_multiple_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'queue.csv'
            same_file=(Path(folder)/'data.sqlite').resolve()
            p.write_text(f'annotation_file,detection_file,start_frame,end_frame,track_id,other_track_id\ndata.sqlite,{same_file},10,20,4,5.0\n',encoding='utf-8-sig')
            rows=read_queue(p)
            self.assertEqual(Path(rows[0]['annotation_file']),(Path(folder)/'data.sqlite').resolve())
            self.assertEqual(target_ids(rows[0]),[4,5])

    def test_explicit_boutlist_cli_path_and_row_default(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'ANNOTATION_REVIEWER_LAUNCH_CWD':folder}):
            root=Path(folder).resolve()
            args=launch_args(['--review-queue','queue.csv','--boutlist','new.csv'])
            self.assertEqual(args.boutlist,root/'new.csv')
            queue=root/'queue.csv'
            queue.write_text('annotation_file,bout_id,boutlist_path\ndata.sqlite,B1,row.csv\n',encoding='utf-8')
            row=read_queue(queue)[0]
            self.assertEqual(Path(row['boutlist_file']),root/'row.csv')
            self.assertEqual(row['bout_id'],'B1')

    def test_direct_review_passes_explicit_boutlist_and_regular_open_rejects_it(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'ANNOTATION_REVIEWER_LAUNCH_CWD':folder}):
            root=Path(folder).resolve()
            with patch('ui.review_queue.open_review_queue',return_value='review') as attach:
                self.assertEqual(install(SimpleNamespace(),['--annotation','a.sqlite','--review',
                    '--start','3','--end','5','--boutlist','new.csv']),'review')
                attach.assert_called_once()
                self.assertEqual(attach.call_args.kwargs['boutlist'],root/'new.csv')
                self.assertEqual(attach.call_args.kwargs['target']['annotation_file'],str(root/'a.sqlite'))
            with patch('PySide6.QtWidgets.QMessageBox.warning') as warning:
                self.assertIsNone(install(SimpleNamespace(),['--annotation','a.sqlite','--boutlist','new.csv']))
                self.assertIn('--review or --review-queue',warning.call_args.args[2])

    def test_direct_files_and_target_flags_work_in_either_order_with_relative_paths(self):
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'ANNOTATION_REVIEWER_LAUNCH_CWD':folder}):
            root=Path(folder).resolve()
            for argv in (['标注 数据.sqlite','视频 1.mp4'],['视频 1.mp4','标注 数据.sqlite'],
                         ['--annotation','标注 数据.sqlite','--video','视频 1.mp4']):
                args=launch_args(argv)
                self.assertEqual(args.annotation,root/'标注 数据.sqlite');self.assertEqual(args.video,root/'视频 1.mp4')
                self.assertFalse(args.review)
            args=launch_args(['视频 1.mp4','--review','--ids','4,5','标注 数据.sqlite','--start','10','--end-frame','20'])
            self.assertTrue(args.review);self.assertEqual((args.start,args.end,args.ids),(10,20,'4,5'))
            self.assertEqual(args.annotation,root/'标注 数据.sqlite');self.assertEqual(args.video,root/'视频 1.mp4')
            self.assertTrue(launch_args(['标注 数据.sqlite','--start-frame','10']).review)
            with self.assertRaises(ValueError):launch_args(['--review-queue','queue.csv','标注 数据.sqlite'])
            with self.assertRaises(ValueError):launch_args(['--review','视频 1.mp4'])

    def test_manual_track_and_raw_cache_use_the_same_cross_platform_arguments(self):
        import sys
        with tempfile.TemporaryDirectory() as folder,patch.dict(os.environ,{'ANNOTATION_REVIEWER_LAUNCH_CWD':folder}):
            root=Path(folder).resolve()
            for platform in ('win32','darwin','linux'):
                with self.subTest(platform=platform),patch.object(sys,'platform',platform):
                    args=launch_args(['视频 1.mp4','人工.trk','标注.sqlite','--raw-cache','raw.sqlite'])
                    self.assertEqual((args.video,args.manual_track,args.annotation,args.raw_cache),
                                     (root/'视频 1.mp4',root/'人工.trk',root/'标注.sqlite',root/'raw.sqlite'))
                    self.assertFalse(args.review)
                    self.assertEqual(launch_args(['--trk','人工.csv']).manual_track,root/'人工.csv')
                    self.assertEqual(launch_args(['--manual-track','人工.tsv']).manual_track,root/'人工.tsv')
            with self.assertRaises(ValueError):launch_args(['--review-queue','queue.csv','--trk','人工.trk'])
            with self.assertRaises(ValueError):launch_args(['人工.trk','--manual-track','other.trk'])

    def test_extra_sources_reuse_normal_loaders_and_resolve_queue_relative_files(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve();trk=root/'manual.trk';cache=root/'raw.sqlite'
            trk.touch();cache.touch()
            window=SimpleNamespace(session=SimpleNamespace(annotation_path=None,video_path=None),
                playback_is_running=lambda:False,manual_track_path=None,
                inference_ui=SimpleNamespace(raw_cache=None,mount_cache=Mock(return_value=True)),
                open_manual_track_with_metadata_dialog=Mock())
            self.assertTrue(open_documents(window,manual_track=trk,raw_cache=cache))
            window.inference_ui.mount_cache.assert_called_once_with(cache)
            window.open_manual_track_with_metadata_dialog.assert_called_once_with(trk)
            queue=root/'queue.csv'
            queue.write_text('annotation_file,start_frame,end_frame,trk_file,raw_cache\n'
                'data.sqlite,3,5,manual.trk,raw.sqlite\ndata.sqlite,8,9,,\n',encoding='utf-8')
            rows=read_queue(queue)
            self.assertEqual(len(rows),2)
            self.assertEqual(Path(rows[0]['manual_track_file']),trk)
            self.assertEqual(Path(rows[0]['raw_cache']),cache)
            with patch('app.review_launch.application_data_root',return_value=root), \
                    patch('app.review_launch.open_review_queue',return_value='queue') as opened, \
                    patch.dict(os.environ,{'ANNOTATION_REVIEWER_LAUNCH_CWD':str(root)}):
                self.assertEqual(install(window,['--review-queue',str(queue),'--review-index','1','--boutlist','b.csv']),'queue')
                opened.assert_called_once_with(window,queue,1,boutlist=root/'b.csv')

    def test_invalid_queue_does_not_replace_existing_panel(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'bad.csv';previous=Mock();window=SimpleNamespace(external_review_queue=previous)
            for body in ('wrong_header\nx\n','annotation_file,start_frame\nx.sqlite,1.5\n',
                         'annotation_file,start_frame,end_frame\nx.sqlite,8,2\n',
                         'annotation_file,target_ids\nx.sqlite,nan\n'):
                path.write_text(body,encoding='utf-8')
                with self.assertRaises(ValueError):open_review_queue(window,path)
                previous.initial_jump.stop.assert_not_called()

    def test_unsuccessful_direct_open_reports_error_and_keeps_gui_running(self):
        with patch('app.review_launch.open_documents',side_effect=RuntimeError('Video loading did not complete.')), \
                patch('PySide6.QtWidgets.QMessageBox.warning') as warning:
            self.assertIsNone(install(None,['data.sqlite','video.mp4']))
            warning.assert_called_once_with(None,'Cannot open startup files','Video loading did not complete.')

    def test_default_queue_and_explicit_override_in_source_and_packaged_layout(self):
        import sys
        from app.paths import application_data_root
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve()
            with patch('app.review_launch.application_data_root',return_value=root):
                self.assertEqual(queue_from_args([]),(None,0))
                default=root/'review_queue.csv';default.touch()
                self.assertEqual(queue_from_args([]),(default,0))
                self.assertEqual(queue_from_args(['--review-queue','explicit.csv','--review-index','1']),
                                 (Path('explicit.csv'),1))
            with patch.object(sys,'frozen',True,create=True),patch.object(sys,'executable',str(root/'AnnotationReviewer.exe')):
                self.assertEqual(application_data_root(),root)
                self.assertEqual(queue_from_args([]),(root/'review_queue.csv',0))

    def test_real_window_load_seek_select_and_progress(self):
        from ui.window import MainWindow
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'data.sqlite';queue=root/'queue.csv'
            rows=pd.DataFrame([dict(frame=f,track_id=tid,x=30+tid*20,y=50,w=10,h=10,detected=1,confidence=.9,
                _review_uid=f'{tid}-{f}',**{'class':'bee'}) for f in range(1,21) for tid in (4,5)])
            with ResultStore(source) as store:store.save(rows)
            queue.write_text('detection_file,start_frame,end_frame,track_id,other_track_id,trial_id,kind,reason\n'
                'data.sqlite,10,15,4,5,bout1,身份重连,检查间隙前后是否为同一只蜜蜂\n'
                'data.sqlite,3,8,5,,bout2,短暂漏框,检查蜜蜂是否在画面中可见\n',encoding='utf-8-sig')
            with patch('ui.window.SETTINGS_INI_PATH',root/'settings.ini'), \
                 patch('app.config.SETTINGS_INI_PATH',root/'settings.ini'), \
                 patch('ui.window.DEFAULT_RECOVERY_DIR',root/'recovery'), \
                 patch('ui.recovery.DEFAULT_RECOVERY_DIR',root/'recovery'):
                window=MainWindow()
                try:
                    with patch.object(window,'auto_open_annotation_video'), \
                         patch.object(window,'schedule_recovery_snapshot'), \
                         patch('ui.review_queue.QMessageBox.warning') as failed, \
                         patch('ui.operations.file.QMessageBox.critical') as load_failed:
                        dock=open_review_queue(window,queue);dock.go(0)
                        load_failed.assert_not_called();failed.assert_not_called()
                        self.assertEqual(window.session.annotation_path.resolve(),source.resolve())
                        self.assertEqual(window.current_frame,10)
                        self.assertEqual(window.range_edit.text(),'10-15')
                        self.assertFalse(window.all_frames_check.isChecked())
                        self.assertEqual(window.selected_track_ids,{4,5})
                        self.assertEqual(dock.table.rowCount(),2)
                        self.assertEqual(dock.table.currentRow(),0)
                        self.assertEqual(dock.table.item(0,2).text(),'身份重连')
                        window.all_ids_check.setChecked(True);window.all_frames_check.setChecked(True)
                        self.assertTrue(open_review_target(window,dict(annotation_file=source,start_frame=7,end_frame=9,track_id=4)))
                        self.assertEqual(window.selected_track_ids,{4});self.assertEqual(window.range_edit.text(),'7-9')
                        self.assertFalse(window.all_ids_check.isChecked());self.assertFalse(window.all_frames_check.isChecked())
                        dock.table.setCurrentCell(1,0)
                        self.assertEqual(window.current_frame,7)
                        dock.table.cellDoubleClicked.emit(1,0)
                        self.assertEqual(window.current_frame,3)
                        self.assertEqual(window.selected_track_ids,{5})
                        self.assertEqual(dock.index,1)
                        dock.table.setCurrentCell(0,0)
                        self.assertEqual(window.current_frame,3)
                        from PySide6.QtGui import QColor
                        from PySide6.QtWidgets import QPushButton, QStyleOptionViewItem
                        style = QStyleOptionViewItem()
                        dock.table.itemDelegate().initStyleOption(style, dock.table.model().index(1, 0))
                        self.assertEqual(style.backgroundBrush.color(), QColor(255, 230, 0, 48))
                        dock.table.cellDoubleClicked.emit(0,0)
                        self.assertEqual(window.current_frame,10)
                        dock.seek_end();self.assertEqual(window.current_frame,15)
                        dock.mark('normal');self.assertEqual(read_queue(queue)[0]['status'],'normal')
                        self.assertTrue(queue.read_text(encoding='utf-8-sig').startswith('detection_file,'))
                        self.assertEqual(dock.table.item(0,4).text(),'Normal')
                        self.assertEqual(dock.table.currentRow(),0)
                        self.assertEqual(window.current_frame,15)
                        next(button for button in dock.findChildren(QPushButton) if button.text() == 'Next').click()
                        self.assertEqual(dock.index,1)
                        window.session.dirty=True;dock.mark('corrected')
                        self.assertEqual(read_queue(queue)[0]['status'],'normal')
                        self.assertEqual(read_queue(queue)[1]['status'],'pending')
                        with patch('ui.review_queue.os.replace',side_effect=PermissionError('locked')):
                            dock.mark('normal')
                        self.assertEqual(dock.index,1);self.assertEqual(dock.rows[1]['status'],'pending')
                        self.assertEqual(read_queue(queue)[1]['status'],'pending')
                        failed.assert_called_once();failed.reset_mock()
                        different=root/'different.sqlite'
                        different.write_bytes(source.read_bytes())
                        dock.rows[0]['annotation_file']=str(different)
                        with patch.object(window,'confirm_save_if_dirty',return_value=False) as confirm:
                            dock.table.cellDoubleClicked.emit(0,0)
                            confirm.assert_called_once()
                        self.assertEqual(dock.index,1)
                        self.assertEqual(dock.table.currentRow(),1)
                        self.assertEqual(window.session.annotation_path.resolve(),source.resolve())
                        self.app.processEvents()
                        window.session.dirty=False;dock.close()
                        other=root/'other.sqlite';video=root/'explicit.mp4';video.write_bytes(b'test video')
                        with ResultStore(other) as store:store.save(rows)
                        (root/'review_queue.csv').write_bytes(queue.read_bytes())
                        def load_video(path,**kwargs):window.session.set_video_info(path,fps=25,total_frames=20,width=200,height=100)
                        with patch('app.review_launch.application_data_root',return_value=root), \
                                patch.object(window,'read_mapped_boutlist',side_effect=AssertionError('Explicit pairs do not need Boutlist')), \
                                patch.object(window,'auto_open_annotation_video',side_effect=AssertionError('Video is explicit')), \
                                patch.object(window,'load_video',side_effect=load_video):
                            self.assertTrue(install(window,[str(other),str(video)]))
                            self.assertEqual(window.session.annotation_path.resolve(),other.resolve())
                            self.assertFalse(dock.isVisible());self.assertFalse(window.selected_track_ids)
                            target=install(window,[str(other),str(video),'--review','--start','6','--end','9','--ids','4'])
                            target.go(0)
                            self.assertIsNone(target.path);self.assertEqual(window.current_frame,6)
                            self.assertEqual(window.range_edit.text(),'6-9');self.assertEqual(window.selected_track_ids,{4})
                            target.mark('normal');self.assertEqual(target.rows[0]['status'],'normal')
                            self.assertIn('Session only',target.label.text())
                            target.close()
                finally:
                    window.session.dirty=False;window.close();window.deleteLater()
                    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);self.app.processEvents()

    def test_dock_keeps_right_panel_width_and_allows_more_than_half_window(self):
        from ui.window import MainWindow
        from PySide6.QtCore import Qt
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);queue=root/'queue.csv'
            queue.write_text('annotation_file,start_frame,end_frame\n',encoding='utf-8-sig')
            with patch('ui.window.SETTINGS_INI_PATH',root/'settings.ini'), \
                 patch('app.config.SETTINGS_INI_PATH',root/'settings.ini'), \
                 patch('ui.window.DEFAULT_RECOVERY_DIR',root/'recovery'), \
                 patch('ui.recovery.DEFAULT_RECOVERY_DIR',root/'recovery'):
                window=MainWindow()
                try:
                    window.ui_window_width_spin.setValue(1400)
                    window.ui_window_height_spin.setValue(900)
                    window.ui_right_width_spin.setValue(550)
                    window.show()
                    for _ in range(4):self.app.processEvents()
                    self.assertEqual(window.main_splitter.sizes()[1],550)
                    video_width=window.main_splitter.sizes()[0]
                    dock=open_review_queue(window,queue)
                    for _ in range(4):self.app.processEvents()
                    self.assertEqual(window.dockWidgetArea(dock),Qt.DockWidgetArea.RightDockWidgetArea)
                    self.assertGreaterEqual(dock.width(),220)
                    self.assertGreater(dock.maximumWidth(),1000)
                    self.assertEqual(window.main_splitter.sizes()[1],550)
                    self.assertLess(window.main_splitter.sizes()[0],video_width)
                    from PySide6.QtWidgets import QPushButton
                    from PySide6.QtCore import QPoint
                    button=next(b for b in dock.findChildren(QPushButton) if b.text()=='Pending')
                    for control in dock.findChildren(QPushButton):
                        self.assertGreaterEqual(control.width(),control.fontMetrics().horizontalAdvance(control.text())+14)
                    bottom=lambda:dock.widget().height()-(button.mapTo(dock.widget(),QPoint(0,0)).y()+button.height())
                    self.assertLessEqual(bottom(),8)
                    window.ui_right_width_spin.setValue(900)
                    for _ in range(4):self.app.processEvents()
                    self.assertEqual(window.main_splitter.sizes()[1],900)
                    self.assertGreater(900,window.width()/2)
                    window.resize(1600,900)
                    for _ in range(4):self.app.processEvents()
                    self.assertEqual(window.main_splitter.sizes()[1],900)
                    window.ui_right_width_spin.setValue(1000)
                    for _ in range(4):self.app.processEvents()
                    self.assertEqual(window.width(),1600)
                    self.assertEqual(window.main_splitter.sizes()[1],1000)
                    self.assertLessEqual(bottom(),8)
                    dock.close()
                    for _ in range(4):self.app.processEvents()
                    self.assertEqual(window.main_splitter.sizes()[1],1000)
                finally:
                    window.close();window.deleteLater()
                    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);self.app.processEvents()


if __name__=='__main__':unittest.main()
