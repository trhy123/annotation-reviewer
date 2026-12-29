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

    def test_combined_pose_flags_and_tracking_origins(self):
        w = self.w
        panel = w.pose_panel
        rows = w.session.working_df
        frames = sorted(rows.frame.unique())
        self.assertGreaterEqual(len(frames),3)
        w.current_frame = int(frames[0])
        rows['pose_review'] = 'model'
        rows.loc[rows.frame==frames[2], 'pose_review'] = 'multiple,missing_point'
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(panel)
        with patch.object(w, 'seek_frame') as seek:
            for action in ('','missing_point','multiple'):
                panel.issue.setCurrentIndex(panel.issue.findData(action))
                self.assertEqual(len(w.slider.extra_bands),1 if action else 2)
                if not action:
                    self.assertEqual({b[2] for b in w.slider.extra_bands},{10,15})
                self.assertEqual(w.slider.extra_bands[0][0],[(frames[2],frames[2])])
                self.assertTrue(panel.issue.currentText().endswith('(1)'))
                self.assertFalse(panel.previous.isEnabled())
                self.assertTrue(panel.next.text().endswith('(1)'))
                panel.jump(True)
                seek.assert_called_once_with(int(frames[2]),preserve_playback=False)
                seek.reset_mock()
        w.edit_tabs.setCurrentWidget(w.events_tab_widget)
        self.assertFalse(w.slider.extra_bands)

    def test_boris_reference_is_separate_until_mapped(self):
        from PySide6.QtCore import Qt
        w=self.w
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.events_tab_widget)
        before=w.normalized_info_events()
        ref=[dict(type='BORIS · LED_A',start=3,end=3,boris=dict(behavior='LED_A',kind='Point event'))]
        w.set_boris_reference(ref)
        column=len(before)
        item=w.info_events_table.item(0,column)
        self.assertEqual(item.text(),'LED_A')
        self.assertFalse(item.flags() & Qt.ItemIsEditable)
        self.assertIn((3,3,'BORIS · LED_A'),w.slider.event_ranges)
        w.select_info_event_columns([column])
        w.delete_selected_info_events()
        self.assertEqual(w.normalized_info_events(),before)
        self.assertEqual(w.boris_events(),ref)
        w.info_event_types_btn.click()
        w.event_types_dialog.match_boris.click()
        dialog=w.boris_match_dialog
        self.assertFalse(dialog.apply.isEnabled())
        dialog.pattern.setText('BORIS*')
        self.assertFalse(dialog.table.selectionModel().selectedRows())
        dialog.pattern.setText('LED_?')
        self.assertEqual(len(dialog.table.selectionModel().selectedRows()),1)
        dialog.mode.setCurrentIndex(1)
        dialog.pattern.setText('[')
        self.assertFalse(dialog.assign.isEnabled())
        self.assertFalse(dialog.table.selectionModel().selectedRows())
        dialog.pattern.setText('LED_[AB]')
        self.assertEqual(len(dialog.table.selectionModel().selectedRows()),1)
        dialog.target.setCurrentIndex(1)
        dialog.assign.click()
        target=dialog.target.currentData()
        self.assertEqual(dialog.preview(),[dict(type=target,start=3,end=3)])
        with patch.object(w,'prepare_for_annotation_edit',return_value=True):
            dialog.apply.click()
        self.assertIn(dict(type=target,start=3,end=3),w.normalized_info_events())
        w.set_boris_reference([])
        self.assertEqual(len(w.normalized_info_events()),len(before)+1)

    def test_match_state_to_two_points(self):
        w=self.w
        data=dict(behavior='freeze',kind='State event',subject='A',modifier='up',
                  records=[[0,'A','freeze','up','a'],[1,'A','freeze','up','b']])
        ref=[dict(type='BORIS · freeze',start=1,end=3,boris=data)]
        w.set_boris_reference(ref)
        w.info_event_types_btn.click()
        w.event_types_dialog.match_boris.click()
        dlg=w.boris_match_dialog
        dlg.tabs.setCurrentIndex(2)
        dlg.split_pattern.setText('fr*')
        self.assertEqual(dlg.split_table.rowCount(),1)
        dlg.split_start.setCurrentIndex(1)
        self.assertFalse(dlg.apply.isEnabled())
        dlg.split_end.setCurrentIndex(2)
        expected=[dict(type=dlg.split_start.currentData(),start=1,end=1,note='A · up · a'),
                  dict(type=dlg.split_end.currentData(),start=3,end=3,note='A · up · b')]
        self.assertEqual(dlg.preview(),expected)
        dlg.split_mode.setCurrentIndex(1)
        dlg.split_pattern.setText('[')
        self.assertFalse(dlg.apply.isEnabled())
        dlg.split_pattern.setText('fr.*')
        before=w.normalized_info_events()
        with patch.object(w,'prepare_for_annotation_edit',return_value=True):
            dlg.apply.click()
        for event in expected:
            self.assertIn(event,w.normalized_info_events())
        self.assertEqual(w.boris_events(),ref)
        self.assertEqual(len(w.normalized_info_events()),len(before)+2)

    def test_sleap_pack_error_message(self):
        from ui.inference_dialogs import sleap_pack_error
        message = 'Centered-instance needs a matching centroid checkpoint.'
        output = 'Loading model\n' + json.dumps({'event': 'error', 'error': message}) + '\r\n'
        self.assertEqual(sleap_pack_error(output, ''), message)
        self.assertEqual(sleap_pack_error('loading...', 'Missing configuration'), 'Missing configuration')
        self.assertEqual(sleap_pack_error('Missing weights\n', ''), 'Missing weights')

    def test_sleap_one_file_finds_sibling_without_second_picker(self):
        w=self.w
        with tempfile.TemporaryDirectory() as tmp:
            paths=[Path(tmp).resolve()/stage/'best.ckpt' for stage in ('centroid','centered_instance')]
            for path in paths:
                path.parent.mkdir()
                path.touch()
            with patch.object(w,'pack_selected_sleap') as pack, \
                 patch('ui.operations.inference.QFileDialog.getOpenFileNames',return_value=([str(paths[1])],'')), \
                 patch('ui.operations.inference.get_open_file_name',return_value=('','')) as second:
                w.choose_sleap_sources(False)
                second.assert_not_called()
                pack.assert_called_once_with(list(map(str,paths)))
                paths[0].unlink()
                w.choose_sleap_sources(False)
                second.assert_called_once()
                self.assertEqual(pack.call_count,1)

    def test_match_point_pairs_commits_only_intervals(self):
        w=self.w
        ref=[]
        for frame,key in enumerate(('T2-1','T3-1','T2-2','T4-2'),1):
            data=dict(behavior=key,kind='Point event',subject='A',modifier='',records=[[0,'A',key,'','']])
            ref.append(dict(type='BORIS · '+key,start=frame,end=frame,boris=data))
        w.set_boris_reference(ref)
        w.info_event_types_btn.click()
        w.event_types_dialog.match_boris.click()
        dlg=w.boris_match_dialog
        dlg.tabs.setCurrentIndex(1)
        dlg.pair_target.setCurrentIndex(1)
        dlg.start_pattern.setText('T*-1')
        dlg.end_pattern.setText('T*-2')
        target=dlg.pair_target.currentData()
        interval=dict(type=target,start=1,end=3,note='A')
        self.assertEqual(dlg.preview(),[interval])
        self.assertEqual(dlg.pair_table.rowCount(),3)
        dlg.pair_mode.setCurrentIndex(1)
        dlg.start_pattern.setText('[')
        self.assertFalse(dlg.apply.isEnabled())
        dlg.start_pattern.setText(r'T(\d+)-1')
        dlg.end_pattern.setText(r'T(\d+)-2')
        self.assertEqual(dlg.preview(),[interval])
        self.assertNotIn(interval,w.normalized_info_events())
        with patch.object(w,'prepare_for_annotation_edit',return_value=True):
            dlg.apply.click()
        self.assertIn(interval,w.normalized_info_events())
        self.assertEqual(w.boris_events(),ref)

    def test_import_detect_override_and_restore(self):
        panel, api = self.w.pose_panel, self.w.reviewer_api
        panel.open_import('demo.slp')
        self.addCleanup(panel.import_dialog.reject)
        self.app.processEvents()
        def control(name, verb='click', value=None):
            api.call('control', name='pose.'+name, verb=verb, value=value,
                     allow_actions=True, revision=api.revision())
            self.app.processEvents()
        self.assertEqual(panel.import_format.currentData(), 'slp')
        self.assertEqual(panel.output.text(), 'demo.sqlite')
        def geometry():
            return [widget.geometry() for widget in (panel.import_dialog,panel.pick_source,
                    panel.detect_format,panel.pick_output,panel.convert,panel.boris_alignment)]
        initial=geometry()
        control('import_format', 'index', 0)
        self.assertFalse(panel.output.isEnabled())
        self.assertFalse(panel.output.text())
        control('detect_format')
        self.assertTrue(panel.output.isEnabled())
        self.assertEqual(panel.import_format.currentData(), 'slp')
        control('source', 'text', '000000.npz')
        self.assertEqual(panel.import_format.currentData(), 'npz')
        control('source', 'text', 'tracks.csv')
        self.assertEqual(panel.import_format.currentData(), 'tracker')
        control('import_format', 'index', panel.import_format.findData('csv'))
        self.assertEqual(panel.output.text(), 'tracks.sqlite')
        control('source', 'text', 'clip.boris')
        self.assertEqual(panel.import_format.currentData(), 'boris')
        self.assertTrue(panel.boris_observation.isVisible())
        self.assertTrue(panel.output.isVisible())
        self.assertFalse(panel.output.isEnabled())
        self.assertTrue(panel.boris_observation.isEnabled())
        self.assertLess(panel.boris_observation.y(),panel.output.y())
        self.assertEqual(initial,geometry())
        control('boris_alignment', 'index', 1)
        self.assertEqual(panel.boris_alignment.currentData(), 'frame')
        control('source', 'text', 'demo.slp')
        self.assertTrue(panel.output.isVisible())
        self.assertTrue(panel.boris_observation.isVisible())
        self.assertFalse(panel.boris_observation.isEnabled())
        self.assertEqual(initial,geometry())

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
        control('pose.scores','reveal')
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

    def test_point_roles_named_display_arrow_settings_and_reopen(self):
        from PySide6.QtWidgets import QDialogButtonBox
        import test_settings_roundtrip
        w, api = self.w, self.w.reviewer_api
        nodes = make_pose([[60,20,1], [50,20,1], [35,20,1]])
        w.session.base_df = w.session.base_df.assign(pose_json=encode(nodes), detected=1, confidence=90.)
        w.session.rebuild()
        w.show()
        panel = w.pose_panel

        def control(name, verb='click', value=None):
            api.call('control', name='pose.'+name, verb=verb, value=value, allow_actions=True,
                     revision=api.revision())
            self.app.processEvents()

        control('definitions', 'reveal')
        control('definitions')
        def cell(r, c, value):
            control('setup.table', 'cell_control', [r, c, 'text', value])
        cell(0, 1, 'head')
        cell(1, 1, 'head')
        control('setup.save')
        self.assertTrue(panel.names_dialog.error.text())
        self.assertIsNone(w.session.metadata.get('pose_profiles'))
        cell(1, 1, 'thorax')
        cell(2, 1, 'abdomen')
        cell(0, 2, 'Head label')
        control('setup.save')
        profiles = api.call('project', section='pose_profiles')['pose_profiles']
        self.assertEqual(panel.labels(nodes), {'0':'Head label', '1':'thorax', '2':'abdomen'})
        self.assertEqual(panel.links_for(nodes), ([['0','1'],['1','2']], ['1','0']))
        control('node', 'reveal')
        self.assertEqual(panel.node.currentText(), 'Head label')
        self.assertEqual(panel.node.currentData(), '0')
        self.assertEqual(panel.point_roles['0'], 'head')
        control('style_btn')
        control('style.fields.fill', 'text', '#71ab12')
        panel.style_dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        self.assertEqual(panel.styles['head']['fill'], '#71ab12')
        self.assertEqual(decode(w.session.frame_rows(5).iloc[0]['pose_json']), nodes)
        before = api.revision()
        control('arrow_btn', 'reveal')
        control('arrow_btn')
        control('arrow_style.fields.start', 'index', 2)
        control('arrow_style.fields.size', 'text', '17')
        control('arrow_style.fields.fill', 'text', '#ee1144')
        panel.arrow_dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
        control('arrow', 'check', False)
        self.assertEqual(api.revision(), before)
        self.assertEqual(panel.arrow_style['start'], 'circle')
        self.assertEqual(panel.arrow_style['size'], 17.)
        self.assertEqual(panel.arrow_style['fill'], '#ee1144')
        path = Path(w.settings.fileName())
        w.settings.sync()
        with test_settings_roundtrip.SettingsRoundtripTests.window(self, path) as other:
            self.assertFalse(other.pose_panel.arrow.isChecked())
            self.assertEqual(other.pose_panel.arrow_style, panel.arrow_style)
        with tempfile.TemporaryDirectory() as folder:
            result = Path(folder)/'profile.sqlite'
            snap, _ = w.session.prepare_save(result)
            snap.save_edited_as(result)
            loaded = V5AnnotationSession()
            loaded.load_annotation(result)
            self.assertEqual(loaded.metadata['pose_profiles'], profiles)
            self.assertEqual(decode(loaded.frame_rows(5).iloc[0]['pose_json']), nodes)
        roi = dict(schema='annotation-reviewer.roi', version=1, video=dict(width=200,height=100),
                   shapes=[dict(type='circle',op='include',center=[50,20],radius=3)],
                   apply=dict(filter='thorax'))
        self.assertFalse(Region(roi,200,100).group((0,0),encode(nodes)))
        self.assertTrue(Region(roi,200,100,profiles).group((0,0),encode(nodes)))
        engine = BeeBehaviorAnalyzer('',{},load_model=False,postprocess_config=load_config('Circular bumblebee'))
        engine.pose_height, engine.pose_profiles = 100, profiles
        row = dict(detected=1, pose_json=encode(nodes), track_id=1, y=20, **{'class':'animal'})
        finalize_poses(engine, {1:dict(data=[row])})
        self.assertEqual(row['pose_review'], 'short_axis')

    def test_export_uses_display_pose_roles_style_camera_crop_and_retained_rows(self):
        from rendering.export_annotations import pose_frames, finish_export_frame
        w, panel = self.w, self.w.pose_panel
        nodes = make_pose([[65,20,1], [30,20,1], [10,20,1]])
        data = w.session.working_df
        data['pose_json'] = encode(nodes)
        data['analysis_keep'] = (data.track_id == 1).astype(int)
        w.session.metadata['pose_profiles'] = {encode(list(nodes['nodes'])):
            dict(roles=['head','thorax','abdomen'],labels=['H','T','A'])}
        panel.edges.setChecked(False)
        panel.points.setChecked(False)
        panel.arrow.setChecked(True)
        rows = pose_frames(data, [(5,5)])
        self.assertEqual(list(rows), [5])
        self.assertEqual(len(rows[5]), 1)
        opts = w.export_display_options()['pose']
        panel.arrow.setChecked(False)
        self.assertIsNone(panel.export_options())
        self.assertTrue(opts['arrow'])
        matrix = np.array([[1.,0.,40.],[0.,1.,10.],[0.,0.,1.]])
        def render(flag):
            details = {'pose_rows': [(rows[5][0][0], flag)]}
            return finish_export_frame(np.zeros((100,200,3),np.uint8),5,{},details,
                                       dict(pose=opts,show_hud=False),(10,5,130,60),matrix)
        output = render(None)
        self.assertTrue(output[25,75].any())
        self.assertFalse(output[20,35].any())
        self.assertFalse(render('short_axis').any())
        panel.points.setChecked(True)
        panel.ensure_styles(['head'])
        panel.styles['head']['fill'] = '#cc2211'
        opts = panel.export_options()
        np.testing.assert_array_equal(render(None)[25,95], [17,34,204])
        self.assertEqual(pose_frames(data.drop(columns='pose_json'), [(1,10)]), {})

    def test_close_point_names_keep_the_arrowhead_visible(self):
        from rendering.export_annotations import draw_export_poses
        from rendering.hud_renderer import draw_text
        panel = self.w.pose_panel
        panel.names.setChecked(True)
        panel.arrow.setChecked(True)
        nodes = make_pose([[158.3,43.6],[139.1,51.3],[58.5,156.]],
                          ['head','thorax','abdomen'])
        options = panel.display_options({})
        frame = np.zeros((200, 230, 3), np.uint8)
        with patch('rendering.pose_overlay.draw_text', wraps=draw_text) as text:
            draw_export_poses(frame, [(encode(nodes),None)], options, None)
        self.assertEqual(text.call_count, 3)
        # The thorax label would cover the head only 21 px away at the usual right-hand offset.
        self.assertLess(text.call_args_list[1].args[1], 139)
        yellow = frame[39:44,162:168]
        self.assertTrue(((yellow[:,:,2] > 160) & (yellow[:,:,1] > 130) & (yellow[:,:,0] < 130)).any())

    def test_model_defaults_and_named_links_cannot_cross_numeric_skeletons(self):
        from ui.pose_profiles import profiles_for
        w, panel = self.w, self.w.pose_panel
        w.show()
        names = ['0', '1', '2']
        key = encode(names)
        pose = make_pose([[1, 2], [3, 4], [5, 6]], names)
        models = [dict(pose_names={'0': names}, pose_model_id=v*64) for v in ('a','b')]
        w.inference_ui.model_info = models[0]
        panel.open_definitions(model=True)
        dialog = panel.names_dialog
        for (_, role, _), value in zip(dialog.groups[key], ['head', 'thorax', 'abdomen']):
            role.setText(value)
        w.inference_ui.model_info = models[1]
        dialog.apply()
        self.assertTrue(dialog.error.text())
        self.assertEqual(profiles_for(w, models[1]), {})
        dialog.reject()
        w.inference_ui.model_info = models[0]
        panel.open_definitions(model=True)
        dialog = panel.names_dialog
        for (_, role, _), value in zip(dialog.groups[key], ['head', 'thorax', 'abdomen']):
            role.setText(value)
        dialog.apply()
        saved = profiles_for(w, models[0])
        self.assertEqual(profiles_for(w, models[1]), {})
        self.assertIsNone(w.session.metadata.get('pose_profiles'))
        w.session.metadata['pose_profiles'] = saved
        self.assertEqual(panel.links_for(pose)[1], ['1','0'])
        panel.save_links(pose, [['1','0']], ['2','0'])
        saved[key]['labels'][0] = 'Head label'
        self.assertEqual(panel.links_for(pose)[1], ['2','0'])
        w.session.metadata['pose_profiles'] = {}
        self.assertEqual(panel.links_for(pose), ([], []))

    def test_branching_skeleton_swap_preview_lock_undo_and_display_only_links(self):
        import test_settings_roundtrip
        w, api = self.w, self.w.reviewer_api
        names = ['center', 'antenna/L', 'antenna/R', 'leg1', 'leg2', 'leg3']
        links = [['center', name] for name in names[1:]]
        values = [[50,40,1.], [30,10,.93], [70,10,.91], [20,40,1.], [40,60,1.], [80,60,1.]]
        original = make_pose(values, names, edges=links)
        original['nodes']['antenna/L']['state'] = 'occluded'
        original['nodes']['leg3']['locked'] = True
        w.session.base_df = w.session.base_df.assign(pose_json=encode(original))
        w.session.rebuild()
        w.show()
        panel = w.pose_panel

        def control(name, verb='click', value=None):
            api.call('control', name='pose.'+name, verb=verb, value=value, allow_actions=True,
                     revision=api.revision())
            self.app.processEvents()

        def read():
            return decode(w.session.frame_rows(5).iloc[0]['pose_json'])

        control('node', 'reveal')
        control('node', 'index', 1)
        control('swap')
        self.assertFalse(panel.swap_dialog.swap.isEnabled())
        control('pair.second', 'index', 5)
        self.assertFalse(panel.swap_dialog.swap.isEnabled())
        control('pair.second', 'index', 2)
        self.assertEqual(panel.highlight[1:], ('antenna/L', 'antenna/R'))
        self.assertEqual(read(), original)
        control('pair.cancel')
        self.assertIsNone(panel.highlight)
        self.assertEqual(read(), original)
        control('swap')
        control('pair.second', 'index', 2)
        with patch.object(w, 'require_video_index', return_value=True), \
             patch.object(w, 'prepare_for_annotation_edit', return_value=True), \
             patch.object(w, 'sync_video_to_frame'):
            control('pair.swap')
            edited = read()
            self.assertEqual(edited['edges'], links)
            self.assertEqual(list(edited['nodes']), names)
            self.assertEqual(point(edited, names[1]), (70, 10), w.statusBar().currentMessage())
            self.assertEqual(edited['nodes'][names[2]]['state'], 'occluded')
            self.assertIsNone(edited['nodes'][names[1]]['score'])
            for name in [names[0], *names[3:]]:
                self.assertEqual(edited['nodes'][name], original['nodes'][name])
            api.call('undo', allow_actions=True, revision=api.revision())
            self.assertEqual(read(), original)
            api.call('redo', allow_actions=True, revision=api.revision())
            self.assertEqual(read(), edited)
            for other in (None, names[1], 'absent', 'leg3'):
                with self.assertRaises(ValueError):
                    api.call('edit', kind='pose', uid=str(panel.current()['_review_uid']), node=names[1],
                             action='swap', other_node=other, allow_actions=True, revision=api.revision())
        self.assertEqual(panel.links_for(edited), (links, []))
        revision = api.revision()
        control('links', 'reveal')
        control('links')
        control('links.first', 'index', 3)
        control('links.second', 'index', 4)
        control('links.add')
        self.assertFalse(panel.links_dialog.add.isEnabled())
        control('links.set_arrow')
        control('links.save')
        self.assertEqual(api.revision(), revision)
        self.assertEqual(read(), edited)
        custom = (links+[['leg1','leg2']], ['leg1','leg2'])
        self.assertEqual(panel.links_for(edited), custom)
        with test_settings_roundtrip.SettingsRoundtripTests.window(self, Path(w.settings.fileName())) as new:
            self.assertEqual(new.pose_panel.links_for(edited), custom)
            self.assertEqual(new.pose_panel.links_for(decode(pose()))[1], ['thorax','head'])

    def test_pose_settings_scope_and_source_defaults(self):
        from ui.pose_profiles import profiles_for
        import test_settings_roundtrip
        w = self.w
        panel = w.pose_panel
        w.session.metadata['pose_model_id'] = 'a'*64
        w.session.base_df = w.session.base_df.assign(pose_json=pose())
        w.session.rebuild()
        w.show()
        self.app.processEvents()
        self.assertGreaterEqual(w.settings_scope_combo.findText('Pose'),0)
        panel.open_definitions()
        dialog = panel.names_dialog
        key = encode(['head','thorax','abdomen'])
        dialog.groups[key][0][2].setText('Head A')
        dialog.apply()
        panel.names.setChecked(True)
        panel.edges.setChecked(False)
        panel.save_links(decode(pose()),[['head','abdomen']],['abdomen','head'])
        w.save_display_settings(scope='Pose')
        path = Path(w.settings.fileName())
        with test_settings_roundtrip.SettingsRoundtripTests.window(self,path) as other:
            self.assertTrue(other.pose_panel.names.isChecked())
            self.assertFalse(other.pose_panel.edges.isChecked())
            self.assertEqual(other.pose_panel.links_for(decode(pose())),([['head','abdomen']],['abdomen','head']))
            self.assertEqual(profiles_for(other,dict(pose_model_id='a'*64))[key]['labels'][0],'Head A')
            self.assertEqual(profiles_for(other,dict(pose_model_id='b'*64)),{})
            self.assertEqual(profiles_for(other,dict(pose_model_id='a'*64,pose_profiles={})),{})
            self.assertEqual(profiles_for(other,dict(pose_import='one.slp')),{})

    def test_box_and_pose_canvas_share_reference_and_selection(self):
        w = self.w
        api, s = w.reviewer_api,w.session
        s.base_df = s.base_df.assign(pose_json=[pose(y=i*20) for i in s.base_df.track_id],w=60,h=18)
        s.rebuild()
        w.show()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentIndex(0)
        self.app.processEvents()

        def draw(*points):
            w.canvas.overlay_frame_id = w.current_frame
            api.call('canvas',frame=5,points=list(points),revision=api.revision(),allow_actions=True)
            self.app.processEvents()

        with patch.object(w,'require_video_index',return_value=True), \
                patch.object(w,'prepare_for_annotation_edit',return_value=True), patch.object(w,'sync_video_to_frame'):
            draw([75,40])
            self.assertEqual((w.active_track_id,w.pose_panel.reference),(2,'head'))
            draw([75,40])
            self.assertEqual((w.active_track_id,w.pose_panel.reference),(2,None))
            self.assertEqual(w.trajectory_panel.pose_scope.currentData(),'whole')
            draw([75,40])
            self.assertEqual(w.trajectory_panel.pose_scope.currentData(),'point')
            self.assertEqual(float(w.x_edit.text()),75)
            w.apply_change_btn.click()
            draw([75,40],[80,43])
            self.assertTrue(w.apply_change_btn.isChecked())
            self.assertEqual(len(s.commands),1)
            draw([24,40])
            self.assertEqual(w.pose_panel.reference,'abdomen')
            draw([38,40])
            self.assertIsNone(w.pose_panel.reference)
            self.assertEqual(w.trajectory_panel.pose_scope.currentData(),'whole')
            w.edit_tabs.setCurrentWidget(w.pose_panel)
            draw([75,20])
            self.assertEqual((w.active_track_id,w.pose_panel.node.currentData()),(1,'head'))
            uid=w.active_uid
            draw([75,20])
            self.assertIsNone(w.pose_panel.reference)
            self.assertIsNone(w.pose_panel.node.currentData())
            self.assertEqual((w.active_uid,w.active_track_id),(uid,1))
            w.pose_panel.refresh()
            self.assertIsNone(w.pose_panel.node.currentData())
            for tab in (w.trajectory_panel,w.interpolate_tab_widget,w.id_tab_widget,w.events_tab_widget):
                w.edit_tabs.setCurrentWidget(tab)
                draw([75,20])
                self.assertEqual(w.pose_panel.reference,'head')
                draw([75,20])
                self.assertEqual((w.active_uid,w.active_track_id,w.pose_panel.reference),(uid,1,None))
            panel=w.tracking_controller.panel
            w.command_mode_tabs.setCurrentWidget(panel)
            panel.box_mode.setCurrentIndex(4)
            self.app.processEvents()
            for tid in (2,1):
                row = s.track_rows(tid).query("frame == 5").iloc[0]
                xy = list(point(decode(row['pose_json']),'head'))
                for expected in ('head',None):
                    draw(xy)
                    self.assertEqual((w.active_track_id,panel.point_name.currentData()),(tid,expected))
                    self.assertEqual(w.pose_panel.reference,expected)
                    if expected:
                        self.assertIsNone(w.canvas.pending_box)
            self.assertEqual(len(s.commands),1)

    def test_external_pose_attachment_keeps_workspace_and_export_in_sync(self):
        import sqlite3
        from rendering.export_annotations import pose_frames
        w,s = self.w,self.w.session
        before = s.working_df.copy()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'external.sqlite'
            db = sqlite3.connect(path)
            db.execute('CREATE TABLE reviewed_detections(frame INTEGER, pose_json TEXT)')
            db.execute('INSERT INTO reviewed_detections VALUES(5,?)',(pose(),))
            db.commit()
            db.close()
            w.pose_panel.attach(path.with_suffix('.slp'),path)
            with self.assertRaises(sqlite3.OperationalError):
                w.pose_panel.external_db.execute('DELETE FROM reviewed_detections')
            self.assertEqual(w.pose_panel.display_rows()[0]['pose_json'],pose())
            frames = pose_frames(before,[(5,6)],w.pose_panel.export_options()['external_path'])
            self.assertEqual(frames[5],[(pose(),None)])
            w.close_current_import()
            self.assertFalse(w.pose_panel.display_rows())
            self.assertTrue(before.equals(s.working_df))

    def test_pose_uses_shared_id_but_edits_only_the_current_instance(self):
        w = self.w
        s = w.session
        s.base_df = s.base_df.assign(pose_json=pose())
        s.rebuild()
        w.show()
        api = w.reviewer_api

        def control(name, verb, value=None):
            api.call('control', name=name, verb=verb, value=value, allow_actions=True, revision=api.revision())
            self.app.processEvents()

        control('pose.instance', 'reveal')
        w.range_edit.setText('2-8')
        with patch.object(w, 'sync_video_to_frame', side_effect=lambda *a,**k: w.pose_panel.refresh()), \
                patch.object(w, 'prepare_for_annotation_edit', return_value=True), \
                patch.object(w, 'require_video_index', return_value=True):
            control('pose.instance', 'index', 1)
            self.assertEqual(w.active_track_id, 2)
            self.assertEqual(w.selected_track_ids, {2})
            self.assertEqual(w.range_edit.text(), '2-8')
            control('pose.occlude', 'click')
            changed = [(r.frame, r.track_id) for r in s.working_df.itertuples()
                       if decode(r.pose_json)['nodes']['head']['state'] == 'occluded']
            self.assertEqual(changed, [(5, 2)])
            w.id_edit.setText('1')
            w.jump_select_id()
            self.assertEqual(int(w.pose_panel.current()['track_id']), 1)
            self.assertEqual(w.range_edit.text(), '2-8')

    def test_roi_search_preferences_preview_and_batch(self):
        from types import SimpleNamespace
        from ui.batch_roi import resolve
        from ui.roi_search import search_preferences
        w = self.w
        panel = w.region_panel
        api = w.reviewer_api
        def control(name,verb='click',value=None):
            api.call('control', name='roi.'+name, verb=verb, value=value,
                     allow_actions=True, revision=api.revision())
            self.app.processEvents()
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder)/'clip.mp4'
            video.write_bytes(b'fixture')
            w.session.set_video_info(str(video),fps=30,total_frames=100,width=200,height=100)
            w.show()
            self.app.processEvents()
            control('fit','reveal')
            control('count','value',2)
            self.assertEqual((panel.maximum.minimum(),panel.maximum.value()),(2,2))
            control('maximum','value',4)
            self.assertEqual(panel.count.value(),2)
            self.assertEqual(panel.apply_options()['max_total'],4)
            control('settings_btn')
            control('search.limits.minimum','value',35)
            control('search.limits.maximum','value',25)
            control('search.ok')
            self.assertTrue(panel.search_dialog.isVisible())
            control('search.limits.maximum','value',55)
            control('search.priority','index',2)
            control('search.sensitivity','value',65)
            control('search.samples','value',5)
            control('search.ok')
            job = dict(video=video,roi_mode='fit')
            resolve(SimpleNamespace(main=w),job)
            snapshot = job['roi_search']['search']
            self.assertEqual(snapshot['priority'],'small')
            self.assertEqual(snapshot['sensitivity'],65)
            self.assertEqual(snapshot['samples'],5)
            self.assertEqual(snapshot['maximum'],55)
            self.assertEqual(search_preferences(w.settings)['minimum'],35)
            rows = [dict(type='circle',center=[x,50],radius=20) for x in (30,90,150)]
            with patch('ui.region_panel.find_shapes',return_value=rows):
                control('fit')
                limit = time.monotonic()+3
                while panel.poll.isActive() and time.monotonic()<limit:
                    self.app.processEvents()
                    time.sleep(.01)
            self.assertEqual(panel.selected_candidates,[0,1])
            control('cycle')
            self.assertEqual(panel.selected_candidates,[1,0])
            control('slot','index',1)
            control('cycle')
            self.assertEqual(panel.selected_candidates,[0,1])
            self.assertFalse(panel.config)
            control('slot','index',1)
            control('cycle')
            self.assertEqual(panel.selected_candidates,[0,2])
            for scale in (85,110,100):
                control('scale_percent','value',scale)
                self.assertEqual(panel.selected_candidates,[0,2])
                self.assertAlmostEqual(panel.drafts[2]['radius'],scale/5)
            control('use')
            self.assertEqual([s['center'][0] for s in panel.config['shapes']],[30,150])
            self.assertEqual(panel.kind.currentData(),'circle')
            self.assertTrue(panel.rotation.isVisible())
            self.assertFalse(panel.rotation.isEnabled())
            control('count','value',3)
            self.assertEqual(panel.maximum.value(),3)
            self.assertEqual(snapshot['count'],2)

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
            with patch('ui.region_panel.find_shapes',return_value=[dict(shape)]):
                control('roi.fit')
                key = api.call('jobs')['tasks'][-1]['job_id']
                api.call('cancel_job',job_id=key,allow_actions=True,revision=api.revision())
                timeout = time.monotonic()+3
                while w.region_panel.poll.isActive() and time.monotonic()<timeout:
                    self.app.processEvents()
                    time.sleep(.005)
            self.assertEqual(api.call('jobs',job_id=key)['status'],'cancelled')
            self.assertEqual(api.revision(),revision)
            self.assertEqual(len(w.region_panel.config['shapes']),1)

    def test_shape_properties_lock_copy_and_language_via_shared_controls(self):
        from app.i18n import install
        from PySide6.QtWidgets import QScrollArea
        w = self.w
        install(self.app, 'en')
        self.addCleanup(install, self.app, 'en')
        w.session.set_video_info('', fps=30, total_frames=100, width=200, height=100)
        w.show()
        self.app.processEvents()
        api = w.reviewer_api

        def operate(name, verb='click', value=None):
            api.call('control', name=name, verb=verb, value=value, revision=api.revision(), allow_actions=True)
            self.app.processEvents()

        operate('roi.geometry', 'reveal')
        panel = w.region_panel
        self.assertFalse(isinstance(panel, QScrollArea))
        config = dict(schema='annotation-reviewer.roi', version=1, enabled=True, video=dict(width=200, height=100),
                      shapes=[dict(type='circle', op='include', center=[40, 50], radius=32.12)])
        operate('roi.geometry', 'text', json.dumps(config))
        operate('roi.apply')
        self.assertIn('32.12', panel.geometry.placeholderText())
        self.assertFalse(panel.geometry.text())
        operate('roi.apply')
        operate('roi.shape.name', 'text', 'upper')
        operate('roi.shape.fields.radius0', 'value', 29.5)
        operate('roi.shape.opacity', 'value', 35)
        operate('roi.shape.locked', 'check', True)
        operate('roi.shape.save')
        edited = api.call('project', section='roi')['roi']['shapes'][0]
        self.assertEqual(edited['radius'], 29.5)
        self.assertEqual(edited['name'], 'upper')
        self.assertTrue(edited['locked'])
        self.assertFalse(panel.remove.isEnabled())
        self.assertFalse(panel.clear.isEnabled())
        self.assertEqual(panel.opacity, 35)
        operate('roi.copy_shape')
        self.assertEqual(len(panel.config['shapes']), 2)
        operate('roi.apply')
        operate('roi.shape.exclude', 'check', True)
        operate('roi.shape.save')
        self.assertEqual(panel.config['shapes'][1]['op'], 'exclude')
        self.assertFalse(panel.allows(40,50))
        install(self.app, 'zh_CN')
        self.app.processEvents()
        self.assertIn('圆形', panel.shapes.currentText())
        self.assertEqual(panel.maximum.prefix().strip(), '最多')
        operate('roi.remove')
        self.assertTrue(panel.allows(40,50))
        self.assertEqual(len(panel.config['shapes']), 1)
        operate('roi.apply')
        operate('roi.shape.locked', 'check', False)
        operate('roi.shape.save')
        self.assertTrue(panel.remove.isEnabled())
        operate('roi.clear')
        self.assertFalse(panel.config['enabled'])
        self.assertFalse(panel.config['shapes'])

    def test_guided_roi_preview_cycle_cancel_apply_and_alt_bypass(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        w = self.w
        panel, api = w.region_panel, w.reviewer_api
        frame = np.zeros((100, 200, 3), np.uint8)
        cv2.circle(frame, (100,50), 30, (240,240,240), -1)
        w.show()
        self.app.processEvents()
        def control(name,verb='click',value=None):
            api.call('control',name='roi.'+name,verb=verb,value=value,allow_actions=True,revision=api.revision())
            self.app.processEvents()
        def draw(modifiers=()):
            w.frame_cache[5] = frame
            w.canvas.overlay_frame_id = 5
            api.call('canvas',frame=5,points=[[101,51],[129,51]],modifiers=list(modifiers),
                     allow_actions=True,revision=api.revision())
            self.app.processEvents()
        control('snap','reveal')
        control('snap','check',True)
        control('kind','index',panel.kind.findData('circle'))
        control('draw')
        initial = api.revision()
        draw()
        self.assertTrue(panel.drafts)
        self.assertEqual(initial,api.revision())
        self.assertIsNone(panel.config)
        QTest.keyClick(w.canvas, Qt.Key_Tab)
        self.assertEqual(panel.draft_index, 1)
        control('discard')
        self.assertFalse(panel.drafts)
        self.assertIsNone(panel.config)
        draw()
        self.assertIn('roi.use', api.call('controls', visible_only=True))
        control('use')
        self.assertAlmostEqual(panel.config['shapes'][0]['radius'],30,delta=1.)
        self.assertFalse(panel.drafts)
        with patch.object(w.tracking_controller, 'alt_point') as correction:
            draw(['alt'])
            correction.assert_not_called()
            control('draw')
            draw(['alt'])
            correction.assert_called_once()
        self.assertEqual(len(panel.config['shapes']),2)
        self.assertAlmostEqual(panel.config['shapes'][1]['radius'],28,delta=.5)
        self.assertFalse(panel.drafts)

    def test_fitted_roi_shapes_keep_kind_and_exclusion(self):
        from core.inference_roi import outline
        from core.roi_snap import snap_candidates
        for kind in ('circle', 'ring', 'rectangle', 'rotated_rectangle', 'ellipse', 'polygon', 'freehand'):
            with self.subTest(kind=kind):
                frame = np.zeros((180, 220, 3), np.uint8)
                shape = dict(type=kind, op='exclude')
                if kind in ('polygon', 'freehand'):
                    shape['points'] = [[20,20],[70,100],[100,20]]
                    guide = dict(shape, points=(np.array(shape['points']) + [2, 1]).tolist())
                else:
                    shape.update(center=[110,90])
                    if kind in ('circle', 'ring'):
                        shape.update(radius=54)
                        if kind == 'ring':
                            shape['inner_radius'] = 27.
                    elif kind == 'ellipse':
                        shape.update(radii=[50.,34.], angle=18)
                    else:
                        shape.update(size=[80.,70.], angle=0 if kind=='rectangle' else 27)
                    guide = dict(shape, center=[113,88])
                self.assertEqual(snap_candidates(frame, guide), [])
                cv2.fillPoly(frame, [np.rint(outline(shape)).astype(np.int32)], (210,)*3)
                if kind == 'ring':
                    cv2.circle(frame, (110,90), 27, (0,)*3, -1)
                fit = snap_candidates(frame, guide)[0]
                self.assertEqual((fit['type'], fit['op']), (kind, 'exclude'))
                if 'center' in shape:
                    np.testing.assert_allclose(fit['center'],shape['center'],atol=1)
                else:
                    self.assertNotEqual(fit['points'],guide['points'])

    def test_roi_overlay_states_and_region_numbers(self):
        from PySide6.QtCore import Qt, QPointF
        from PySide6.QtGui import QImage, QPainter
        panel = self.w.region_panel
        self.w.session.set_video_info('', fps=30, total_frames=10, width=200, height=100)
        panel.refresh()
        panel.modify('draw',[dict(type='circle',op='include',center=[60,50],radius=30,id='upper')])
        self.assertEqual(panel.shapes.currentData(),1)
        self.assertNotIn('upper', panel.shapes.currentText())
        panel.anchor.setCurrentIndex(panel.anchor.findData('fit_box'))
        self.assertEqual(panel.region.anchor, 'fit_box')
        with patch('ui.region_panel.pixel',side_effect=lambda c,x,y: QPointF(x,y)):
            for state in (Qt.Unchecked, Qt.PartiallyChecked, Qt.Checked):
                panel.display.setCheckState(state)
                image = QImage(200,100,QImage.Format_ARGB32)
                image.fill(Qt.transparent)
                with QPainter(image) as painter:
                    panel.paint(painter)
                self.assertEqual(image.pixelColor(30,50).alpha()>0,state!=Qt.Unchecked)
                self.assertEqual(image.pixelColor(10,10).alpha()>0,state==Qt.Checked)

            panel.enabled.setChecked(False)
            panel.mask_options = dict(fill='gray',feather=0)
            panel.mask.setChecked(True)
            self.assertFalse(panel.enabled.isChecked())
            for state in (Qt.Checked,Qt.PartiallyChecked,Qt.Unchecked):
                panel.display.setCheckState(state)
                image.fill(Qt.transparent)
                with QPainter(image) as painter:
                    panel.paint_mask(painter)
                    panel.paint(painter)
                self.assertEqual(image.pixelColor(10,10).red(),114 if state==Qt.Checked else 0)
                self.assertEqual(image.pixelColor(60,50).alpha(),0)

    def test_final_flags_ignore_obsolete_competitors_and_turns(self):
        from ui.pose_panel import current_pose_flags
        import pandas as pd
        df = pd.DataFrame([dict(frame=f,track_id=3,y=20,pose_json=pose(),detected=1,
                                 pose_review=flag) for f,flag in enumerate(
                                     ('multiple,short_axis','turn','low_score','interpolated'),1)])
        df['class'] = 'bee'
        flags = current_pose_flags(df,{},100)
        self.assertEqual(flags,{0:set(),1:set(),2:set(),3:{'interpolated'}})
        df.loc[1,'pose_json'] = encode(make_pose([[20,20,1],[50,20,1]],['head','thorax']))
        df.loc[1,'track_id'] = 4
        self.assertFalse(current_pose_flags(df,{},100)[1])
        df.loc[1,'track_id'] = 3
        df.loc[1,'pose_json'] = encode(make_pose([[20,20,1],[50,20,1],[80,20,1]],['head','thorax','abdomen']))
        self.assertEqual(current_pose_flags(df,{},100)[1],{'turn'})

    def test_current_flags_use_roi_not_image_halves(self):
        from ui.pose_panel import current_pose_flags
        import pandas as pd
        df = pd.DataFrame([dict(frame=1,track_id=i,x=x,y=20,pose_json=pose(x),detected=1,
                                pose_review='multiple') for i,x in enumerate((40,140))])
        df['class'] = 'bee'
        roi = dict(schema='annotation-reviewer.roi',version=1,enabled=True,video=dict(width=200,height=100),
                   shapes=[dict(type='circle',op='include',center=[x,25],radius=35) for x in (40,140)])
        meta = dict(postprocess_config=load_config('Circular bumblebee'),inference_roi=roi)
        self.assertFalse(any(current_pose_flags(df,meta,100).values()))
        df.loc[1,'x']=39
        df.loc[1,'pose_review']='manual'
        self.assertIn('multiple',current_pose_flags(df,meta,100)[1])
        df['analysis_keep']=[1,0]
        self.assertFalse(any(current_pose_flags(df,meta,100).values()))
        df['analysis_keep']=1
        roi['enabled']=False
        self.assertIn('multiple',current_pose_flags(df,meta,100)[0])
        self.assertEqual(meta['postprocess_config']['preset'],'Bumblebee (upper and lower circles)')
        meta['postprocess_config'] = load_config('Bumblebee')
        self.assertFalse(any(current_pose_flags(df,meta,100).values()))

    def test_roi_anatomy_matches_non_bumblebee_model_and_legacy_file(self):
        w, panel = self.w, self.w.region_panel
        w.inference_ui.model_info = dict(pose_names={'1':['left_eye','right_eye','nose']})
        panel.refresh_anchors()
        self.assertEqual(panel.anchor.findData('thorax'), -1)
        self.assertEqual(panel.anchor.findData('left_eye'), 2)
        panel.anchor.setCurrentIndex(2)
        panel.modify('draw', [dict(type='circle', op='include', center=[50,30], radius=15)])
        self.assertEqual(panel.config['apply']['keypoint'], 'left_eye')
        legacy = dict(panel.config, apply=dict(filter='thorax'))
        panel.restore(legacy)
        self.assertEqual(panel.anchor.currentData(), 'thorax')
        self.assertTrue(panel.region.group((50,30), pose=None))

    def test_legacy_project_definitions_available_on_empty_frame(self):
        w = self.w
        w.session.base_df = w.session.base_df.assign(pose_json=pose())
        w.session.rebuild()
        w.current_frame = int(w.session.working_df['frame'].max()) + 1
        self.assertFalse(w.pose_panel.display_rows())
        self.assertEqual(list(w.pose_panel.project_names().values()), [list(NAMES)])
        w.region_panel.refresh_anchors()
        self.assertGreaterEqual(w.region_panel.anchor.findData('head'), 2)

    def test_roi_anchor_uses_point_role_independently_of_display_label(self):
        w, api, panel = self.w, self.w.reviewer_api, self.w.region_panel
        native = make_pose([[80,30,1],[90,30,1],[20,20,1]])
        w.session.base_df = w.session.base_df.assign(pose_json=encode(native))
        w.session.rebuild()
        names = encode(list(native['nodes']))
        w.session.metadata['pose_profiles'] = {names: dict(roles=['antenna/L','antenna/R','thorax'],
                                                          labels=['左触角','右触角','胸'])}
        w.show()
        def control(verb, value=None):
            api.call('control', name='roi.anchor', verb=verb, value=value,
                     revision=api.revision(), allow_actions=True)
            self.app.processEvents()
        control('reveal')
        idx = panel.anchor.findData('antenna/L')
        self.assertGreaterEqual(idx, 2)
        self.assertIn('左触角',panel.anchor.itemText(idx))
        self.assertIn('胸',panel.anchor.itemText(panel.anchor.findData('thorax')))
        control('index', idx)
        panel.modify('draw', [dict(type='circle', op='include', center=[80,30], radius=4)])
        cfg = api.call('project',section='roi')['roi']
        self.assertEqual((cfg['apply']['filter'], cfg['apply']['keypoint']), ('keypoint','antenna/L'))
        self.assertTrue(panel.region.group((5,5),encode(native)))
        panel.restore(json.loads(json.dumps(cfg)))
        self.assertEqual(panel.anchor.currentData(), 'antenna/L')
        w.pose_panel.open_definitions()
        dialog = w.pose_panel.names_dialog
        dialog.groups[names][0][2].setText('左侧触角')
        dialog.apply()
        self.assertIn('左侧触角', panel.anchor.currentText())
        self.assertEqual(panel.region.profiles, w.session.metadata['pose_profiles'])
        control('index', 0)
        self.assertEqual(panel.config['apply']['filter'],'candidate_center')
        self.assertNotIn('keypoint', panel.config['apply'])
        w.inference_ui.model_info = dict(pose_names={'0':['left_eye','right_eye']})
        panel.refresh_anchors()
        self.assertGreaterEqual(panel.anchor.findData('left_eye'), 2)
        self.assertEqual(panel.anchor.currentIndex(),0)
        self.assertEqual(decode(w.session.frame_rows(5).iloc[0].pose_json),native)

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
        control('pose.edit','reveal')
        self.assertIs(w.command_mode_tabs.currentWidget(), w.edit_tab_widget)
        self.assertIs(w.edit_tabs.currentWidget(), w.pose_panel)
        self.assertTrue(w.id_edit.isVisible())
        self.assertTrue(w.range_edit.isVisible())
        self.assertTrue(w.x_edit.isVisible())
        self.assertEqual(w.edit_tabs.indexOf(w.pose_panel), 1)
        self.assertEqual(w.pose_panel.layout().rowCount(), 3)
        self.assertIn('pose.edit',api.call('controls',visible_only=True))
        with patch.object(w,'require_video_index',return_value=True), patch.object(w,'prepare_for_annotation_edit',return_value=True), patch.object(w,'sync_video_to_frame'):
            args = dict(kind='pose',uid=str(s.frame_rows(5).iloc[0]['_review_uid']),
                        node='head',action='place',x=74,y=21)
            previous = api.revision()
            with self.assertRaises(PermissionError):
                api.call('edit',revision=previous,**args)
            with self.assertRaises(ValueError):
                do('edit',**dict(args,x=float('nan')))
            self.assertEqual(api.revision(),previous)
            do('edit',**dict(args,x=-2.5))
            self.assertEqual(head(),(-2.5,21))
            do('undo')
            do('edit',**args)
            self.assertEqual(head(),(74,21))
            with self.assertRaises(ValueError):
                api.call('edit',allow_actions=True,revision=previous,**args)
            do('undo')
            control('pose.edit','check',True)
            draw([75,20],[87,29])
            self.assertAlmostEqual(head()[0],87,delta=.6,msg=str((s.commands,w.pose_panel.node.toolTip(),w.statusBar().currentMessage())))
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
    def test_fit_box_holes_and_boundaries(self):
        config = dict(schema='annotation-reviewer.roi',version=1,video=dict(width=120,height=100),
                      shapes=[dict(type='circle',op='include',center=[50,50],radius=45),
                              dict(type='circle',op='exclude',center=[65,50],radius=3)],
                      apply=dict(filter='fit_box'))
        region = Region(config,120,100)
        for x in (50,85):
            row = dict(x=x,y=50,w=40,h=20,area=800,x1=x-20,pose_json=pose())
            region.constrain(row)
            self.assertTrue(0 < row['w'] < 40)
            self.assertAlmostEqual(row['area'],row['w']*row['h'])
            self.assertEqual(row['pose_json'],pose())
            self.assertTrue(region.allowed[round(row['y1']):round(row['y2'])+1,
                                           round(row['x1']):round(row['x2'])+1].all())
        self.assertFalse(region.group((65,50)))

    def test_search_ranking_size_units_and_sensitivity(self):
        from core.inference_roi import find_shapes
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder)/'boxes.png')
            image = np.zeros((200,400,3),np.uint8)
            for x,size in ((15,40),(105,70),(235,100)):
                cv2.rectangle(image,(x,30),(x+size,70),(255,255,255),-1)
            cv2.imwrite(path,image)
            best = find_shapes(path,'rectangle',1,priority='large')[0]
            self.assertGreater(best['center'][0],200)
            small = find_shapes(path,'rectangle',1,priority='small')[0]
            self.assertLess(small['center'][0],80)
            middle = find_shapes(path,'rectangle',1,minimum=30,maximum=40,scale_percent=50)[0]
            self.assertAlmostEqual(middle['size'][0],35,delta=2)
            near = find_shapes(path,'rectangle',1,priority='nearest',references=[[.35,.25]],unit='px',max_short=45)[0]
            self.assertAlmostEqual(near['center'][0],140,delta=2)
            with self.assertRaises(ValueError):
                find_shapes(path,'rectangle',1,unit='px',min_short=60)
            with patch('cv2.Canny',wraps=cv2.Canny) as edge:
                find_shapes(path,'rectangle',1,sensitivity=80)
                self.assertLess(edge.call_args.args[2],100)

    def test_generic_shape_search_and_count(self):
        from core.inference_roi import find_shapes
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder)/'sample.avi')
            image = np.zeros((240,480,3),np.uint8)
            for x in (10,170,330):
                cv2.rectangle(image,(x,40),(x+120,180),(255,255,255),-1)
            writer = cv2.VideoWriter(path,cv2.VideoWriter_fourcc(*'MJPG'),10,(480,240))
            writer.write(image)
            writer.release()
            for kind in ('rectangle','rotated_rectangle','polygon','freehand'):
                shapes = find_shapes(path,kind,3)
                self.assertEqual([s['type'] for s in shapes],[kind]*3)
                small = find_shapes(path,kind,3,scale_percent=80)
                from core.inference_roi import outline
                for a,b in zip(shapes,small):
                    np.testing.assert_allclose(np.ptp(outline(b),axis=0), .8*np.ptp(outline(a),axis=0),atol=.01)
            with self.assertRaises(ValueError):
                find_shapes(path,'rectangle',4)

    def test_custom_point_filter_visibility_score_and_absent_role_fallback(self):
        cfg = dict(schema='annotation-reviewer.roi', version=1, video=dict(width=100,height=80),
                   shapes=[dict(type='circle',op='include',center=[80,30],radius=4)],
                   apply=dict(filter='keypoint', keypoint='antenna/L'))
        profile = {'["0","1"]': dict(roles=['antenna/L','nose'], labels=['左触角','鼻'])}
        region = Region(cfg, 100, 80, profile)
        pose = make_pose([[80,30,.5],[60,30,.9]])
        self.assertEqual(region.group((50,30),encode(pose)), 1)
        self.assertEqual(Region(cfg,100,80).group((50,30),encode(pose)), 0)
        pose['nodes']['0']['x'] = 50
        self.assertEqual(region.group((80,30),encode(pose)), 0)
        for state,score in [('visible',.49),('missing',.9),('occluded',1)]:
            pose['nodes']['0'].update(state=state,score=score)
            self.assertEqual(region.group((80,30),encode(pose)),1)
        self.assertEqual(region.group((80,30)),1)
        for bad in ('', '  ', None, []):
            with self.assertRaises(ValueError):
                Region(dict(cfg,apply=dict(filter='keypoint', keypoint=bad)),100,80)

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
            self.assertEqual(read_metadata(dest)['pose_names'], {'0':list(NAMES)})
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
            from inference.pose_import import source_format
            self.assertEqual(source_format(csv),'csv')
            alternate = csv.rename(root/'predictions.txt')
            self.assertEqual(import_project(alternate,video,root/'forced.sqlite',format_hint='csv'),1)
            alternate.write_text('frame0,head_x,thorax_x,abdomen_x\n',encoding='utf8')
            self.assertEqual(source_format(alternate),'tracker')
            with self.assertRaisesRegex(ValueError,'Missing Pose CSV columns'):
                import_project(alternate,video,root/'retry.sqlite',format_hint='csv')
            self.assertFalse((root/'retry.sqlite').exists())
