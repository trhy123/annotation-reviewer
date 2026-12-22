"""Exercise shared actions, storage and inference, without a live Reviewer session."""
from pathlib import Path
import tempfile
import json
import time
import unittest
from unittest.mock import patch
import numpy as np
import cv2
from inference.pose_import import import_project, NAMES
from inference.raw_inference_cache import preview_frame, read_metadata
import test_reviewer_api as fixtures
from core.inference_roi import Region
from core.pose import decode, encode, make_pose, point
from core.reviewer_core import V5AnnotationSession
from inference.inference_config import load_config
from inference.inference_engine import BeeBehaviorAnalyzer
from inference.postprocess.pose import finalize_poses


def pose(x=50, y=20):
    return encode(make_pose([[x+25,y,1],[x,y,1],[x-26,y,1]], ['head','thorax','abdomen']))


class PoseWorkflowTests(unittest.TestCase):
    setUpClass = fixtures.ReviewerTests.__dict__['setUpClass']
    setUp = fixtures.ReviewerTests.setUp

    def test_named_styles_survive_reopen_and_do_not_edit_class_or_coordinates(self):
        import test_settings_roundtrip
        from PySide6.QtWidgets import QDialogButtonBox
        from PySide6.QtGui import QImage,QPainter
        from ui.region_panel import pixel
        w = self.w
        s = w.session
        s.base_df = s.base_df.assign(pose_json=pose())
        s.rebuild()
        w.show()
        self.app.processEvents()
        api = w.reviewer_api
        def control(name,verb='click',value=None):
            api.call('control',name=name,verb=verb,value=value,allow_actions=True,revision=api.revision())
            self.app.processEvents()
        control('pose.style_btn','reveal')
        original = w.settings.value('classes/0')
        before = s.working_df.copy()
        control('pose.style_btn')
        changes = dict(symbol='■',fill='#de13cc',size='14',outline='2',border='#112233')
        for key,value in changes.items():
            control('pose.style.fields.'+key,'text',value)
        buttons = w.pose_panel.style_dialog.findChild(QDialogButtonBox)
        buttons.button(QDialogButtonBox.Ok).click()
        self.app.processEvents()
        current = api.call('project',section='pose_styles')['pose_styles']
        self.assertEqual(current['head'],dict(changes,size=14.,outline=2.))
        self.assertNotEqual(current['thorax']['fill'],changes['fill'])
        self.assertTrue(before.equals(s.working_df))
        image = QImage(w.canvas.size(),QImage.Format_RGB32)
        image.fill(0)
        painter = QPainter(image)
        try:
            w.pose_panel.paint(painter)
        finally:
            painter.end()
        pos = pixel(w.canvas,75,20).toPoint()
        self.assertEqual(image.pixelColor(pos).name(),changes['fill'])
        control('pose.style_btn')
        control('pose.style.fields.fill','text','#000000')
        w.pose_panel.style_dialog.reject()
        control('pose.scores','check',True)
        w.settings.sync()
        path = Path(w.settings.fileName())
        text = path.read_text(encoding='utf-8-sig')
        self.assertLess(text.index('[classes]'),text.index('[pose_styles]'))
        self.assertLess(text.index('[pose_styles]'),text.index('[id_groups]'))
        with test_settings_roundtrip.SettingsRoundtripTests.window(self,path) as other:
            panel = other.pose_panel
            panel.ensure_styles(['abdomen','head','thorax','extra/key'])
            self.assertEqual(panel.styles['head'],current['head'])
            self.assertEqual(panel.styles['thorax'],current['thorax'])
            self.assertTrue(panel.scores.isChecked())
            self.assertEqual(other.settings.value('classes/0'),original)
            self.assertFalse(other.settings.contains('pose_styles/extra/key/symbol'))

    def test_roi_configuration_and_deferred_fit_obey_project_revision(self):
        w = self.w
        api = w.reviewer_api
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder)/'clip.mp4'
            video.write_bytes(b'fixture')
            w.session.set_video_info(str(video),fps=30,total_frames=100,width=200,height=100)
            w.show()
            self.app.processEvents()
            def control(name,verb='click',value=None):
                api.call('control',name=name,verb=verb,value=value,allow_actions=True,revision=api.revision())
                self.app.processEvents()
            control('roi.geometry','reveal')
            shape = dict(type='rectangle',op='include',center=[100,50],size=[60,80])
            config = dict(schema='annotation-reviewer.roi',version=1,enabled=True,
                          video=dict(width=200,height=100),shapes=[shape])
            control('roi.geometry','text',json.dumps(config))
            control('roi.apply')
            self.assertEqual(api.call('project',section='roi')['roi']['shapes'],[shape])
            revision = api.revision()
            config['video']['width'] = 900
            control('roi.geometry','text',json.dumps(config))
            control('roi.apply')
            self.assertEqual(api.revision(),revision)
            self.assertFalse(w.region_panel.allows(50,20))
            with patch('ui.region_panel.fit_arenas',return_value=[dict(shape)]):
                control('roi.dual')
                key = api.call('jobs')['tasks'][-1]['job_id']
                api.call('cancel_job',job_id=key,allow_actions=True,revision=api.revision())
                timeout = time.monotonic()+3
                while w.region_panel.poll.isActive() and time.monotonic()<timeout:
                    self.app.processEvents()
                    time.sleep(.005)
            self.assertEqual(api.call('jobs',job_id=key)['status'],'cancelled')
            self.assertEqual(api.revision(),revision)
            self.assertEqual(len(w.region_panel.config['shapes']),1)

    def test_draw_filter_edit_outside_save_reopen(self):
        w = self.w
        api = w.reviewer_api
        s = w.session
        s.base_df = s.base_df.assign(pose_json=[pose(y=i*20) for i in s.base_df.track_id],detected=1,confidence=95.)
        s.original_columns = list(s.base_df.columns)
        s.rebuild()
        w.show()
        self.app.processEvents()
        def do(method, **kw):
            api.call(method,allow_actions=True,revision=api.revision(),**kw)
            self.app.processEvents()
        def control(name,verb='click',value=None):
            do('control',name=name,verb=verb,value=value)
        def draw(*pts):
            w.canvas.overlay_frame_id = w.current_frame
            do('canvas',frame=5,points=list(pts))
        def head():
            return point(decode(s.frame_rows(5).iloc[0]['pose_json']),'head')
        control('command_mode_tabs','index',w.command_mode_tabs.indexOf(w.calibrate_tab_widget))
        control('calibrate_tab_widget','index',2)
        self.assertIn('roi.draw',api.call('controls',visible_only=True))
        control('roi.kind','index',2)
        control('roi.draw')
        draw([150,50],[178,50])
        self.assertEqual(api.call('project',section='roi')['roi']['shapes'][0]['type'],'circle')
        self.assertTrue(w.region_panel.allows(150,50))
        self.assertFalse(w.tracking_controller.inside_region(dict(x=50,y=20)))
        self.assertEqual(len(s.working_df),20)
        self.assertEqual(head(),(75,20))
        control('command_mode_tabs','index',3)
        control('inference_tabs','index',2)
        self.assertIn('pose.edit',api.call('controls',visible_only=True))
        with patch.object(w,'require_video_index',return_value=True), patch.object(w,'prepare_for_annotation_edit',return_value=True), patch.object(w,'sync_video_to_frame'):
            args = dict(kind='pose',uid=str(s.frame_rows(5).iloc[0]['_review_uid']),
                        node='head',action='place',x=74,y=21)
            previous = api.revision()
            with self.assertRaises(PermissionError):
                api.call('edit',revision=previous,**args)
            with self.assertRaises(ValueError):
                do('edit',**dict(args,x=-2))
            self.assertEqual(api.revision(),previous)
            do('edit',**args)
            self.assertEqual(head(),(74,21))
            with self.assertRaises(ValueError):
                api.call('edit',allow_actions=True,revision=previous,**args)
            do('undo')
            control('pose.edit','check',True)
            draw([75,20],[87,29])
            self.assertAlmostEqual(head()[0],87,delta=.6,msg=str((s.commands,w.pose_panel.status.text(),w.statusBar().currentMessage())))
            control('pose.lock')
            control('pose.remove')
            self.assertIsNotNone(head())
            control('pose.lock')
            control('pose.remove')
            self.assertIsNone(head())
            do('undo')
            self.assertIsNotNone(head())
            do('redo')
            self.assertIsNone(head())
            do('undo')
        with tempfile.TemporaryDirectory() as folder:
            from core.script_replay import Replay
            snap = api.call('snapshot',history=True)
            bundle = Path(folder)/'history'
            report = snap.export(bundle,mode='history')
            self.assertTrue(report['history']['matches_reviewed'])
            replay = Replay(bundle)
            replay.seek(len(replay.steps))
            before,after = replay.view(5)
            self.assertNotEqual(before,after)
            self.assertIn('manual',str(after))
            path = Path(folder)/'copy.sqlite'
            snapshot,_ = s.prepare_save(path)
            snapshot.save_edited_as(path)
            loaded = V5AnnotationSession()
            loaded.load_annotation(path)
            self.assertEqual(loaded.metadata['inference_roi'],s.metadata['inference_roi'])
            self.assertEqual(point(decode(loaded.frame_rows(5).iloc[0]['pose_json']),'head'),head())
            self.assertAlmostEqual(loaded.frame_rows(5).iloc[0]['x'],50)


class PoseProcessingTests(unittest.TestCase):
    def test_exclusion_and_thorax(self):
        roi = dict(schema='annotation-reviewer.roi',version=1,video=dict(width=200,height=100),
                   shapes=[dict(type='ring',op='include',center=[50,40],radius=38,inner_radius=10),
                           dict(type='polygon',op='exclude',points=[[50,50],[80,50],[50,85]])],
                   apply=dict(filter='thorax'))
        region = Region(roi,200,100)
        self.assertEqual(region.group((50,40)),0)
        self.assertEqual(region.group((50,40),pose()),1)
        self.assertEqual(region.group((54,55)),0)
        with self.assertRaises(ValueError):
            Region(roi,200,90)

    def test_short_gap_stable_only(self):
        cfg = load_config('Circular bumblebee')
        engine = BeeBehaviorAnalyzer('',{},load_model=False,postprocess_config=cfg)
        engine.pose_height, engine.current_fps = 200,30
        engine.modules['pose_interpolation'] = True
        def run(offset,partial=None):
            frames = {i:dict(data=[]) for i in range(1,6)}
            for f in (1,2,4,5):
                x = 50 if f<3 else 50+offset
                row = engine._build_track_item('video',1.,f,1,1,1,90,400,'bee','model','visible',x,20,20,20)
                row.update(pose_json=pose(x))
                frames[f]['data'].append(row)
            if partial:
                frames[3]['data'].append(dict(row,frame=3,x=53,pose_json=encode(partial)))
            finalize_poses(engine,frames)
            return frames[3]['data']
        self.assertFalse(run(90))
        row, = run(6)
        self.assertFalse(row['detected'])
        self.assertEqual(point(decode(row['pose_json']),'thorax'),(53,20))
        self.assertEqual(decode(row['pose_json'])['nodes']['head']['origin'],'interpolated')
        partial = decode(pose(54))
        partial['nodes']['head'].update(state='missing',x=None,y=None)
        row, = run(6,partial)
        nodes = decode(row['pose_json'])['nodes']
        self.assertTrue(row['detected'])
        self.assertEqual(nodes['thorax'],partial['nodes']['thorax'])
        self.assertEqual(nodes['head']['origin'],'interpolated')
        partial['nodes']['head']['locked'] = True
        row, = run(6,partial)
        self.assertEqual(decode(row['pose_json']),partial)

    def test_import_zero_based_chunks_preserves_rejected_candidates_and_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            video = root/'clip.avi'
            writer = cv2.VideoWriter(str(video),cv2.VideoWriter_fourcc(*'MJPG'),30,(200,100))
            for _ in range(3):
                writer.write(np.zeros((100,200,3),np.uint8))
            writer.release()
            obs = [1,1,99,49,.95,75,20,1,50,20,.99,24,20,.91]
            np.savez(root/'000000.npz',counts=[2,0],boxes=[obs,obs],kept=[True,False])
            np.savez(root/'000002.npz',counts=[1],boxes=[obs],kept=[True])
            dest = root/'clip.sqlite'
            self.assertEqual(import_project(root/'000000.npz',video,dest,True),2)
            with self.assertRaises(FileExistsError):
                import_project(root/'000000.npz',video,dest,True)
            self.assertEqual(read_metadata(dest)['detection_count'],3)
            self.assertEqual(len(preview_frame(dest,1)),2)
            self.assertEqual(len(preview_frame(dest,2)),0)
            first = preview_frame(dest,1)[0]['pose_json']
            s = V5AnnotationSession()
            s.load_annotation(dest)
            self.assertEqual(s.working_df['frame'].tolist(),[1,3])
            self.assertEqual(s.working_df['track_id'].tolist(),[1,1])
            self.assertEqual(s.working_df.iloc[0]['pose_json'],first)
            copy = root/'copy.sqlite'
            snapshot,_ = s.prepare_save(copy)
            snapshot.save_edited_as(copy)
            self.assertEqual(preview_frame(copy,1)[0]['pose_json'],first)
            csv = root/'predictions.csv'
            keys = ['frame0','x1','y1','x2','y2','conf']+[k+'_'+part for k in NAMES for part in ('x','y','score')]
            csv.write_text(','.join(keys)+'\n1,'+','.join(map(str,obs))+'\n',encoding='utf8')
            self.assertEqual(import_project(csv,video,root/'csv.sqlite'),1)
            self.assertEqual(preview_frame(root/'csv.sqlite',2)[0]['pose_json'],first)
            self.assertEqual(read_metadata(root/'csv.sqlite')['last_frame'],3)
