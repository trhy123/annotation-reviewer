"""Exercise pose operations through the same commands used by the editor and replay."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pandas as pd
from core.pose import decode, edit_point, encode, make_pose, point
from core.pose_edit import blank, copy_points, curve_inputs, curve_result, interpolate_nodes, transform
from core.reviewer_core import EditCommand, V5AnnotationSession
from inference.inference_config import load_config
from inference.inference_engine import BeeBehaviorAnalyzer
from inference.postprocess.pose import finalize_poses
import test_reviewer_api as fixtures


def animal(f, names=('center','left','right','rear')):
    return make_pose([[f*2+x, y, .95] for x,y in [(25,20),(16,12),(32,16),(25,35),(36,37)][:len(names)]],
                     names,edges=[[names[0],name] for name in names[1:]])


def record(f):
    return dict(frame=f,x=25.+2*f,y=21.,w=30.,h=30.,track_id=1,analysis_keep=1,
                pose_json=encode(animal(f)),pose_review='',**{'class':'bee'})


class PoseGeometryTests(unittest.TestCase):
    def test_arbitrary_topology_and_protection(self):
        for names in [('a','b'),('joint','L','R','base'),('c','n','s','e','w')]:
            a,b = animal(1,names),animal(5,names)
            rows = [dict(frame=f,pose_json=encode(p)) for f,p in [(1,a),(5,b)]]
            out = interpolate_nodes(rows,[(2,4)])
            self.assertEqual(set(out),{2,3,4})
            pose = decode(out[3])
            self.assertEqual(pose['edges'],a['edges'])
            for k in names:
                self.assertEqual(point(pose,k),point(animal(3,names),k))
                self.assertIsNone(pose['nodes'][k]['score'])
        with self.assertRaises(ValueError):
            interpolate_nodes([record(1),record(1),record(5)],[(2,4)])
        with self.assertRaises(ValueError):
            interpolate_nodes([record(1),rows[-1]],[(2,4)])

    def test_copy_scale_lock_and_geometry(self):
        a,b=record(1),record(3)
        original=decode(b['pose_json'])
        target=blank(original)
        target['nodes']['left']['locked']=True
        target['nodes']['right'].update(origin='manual',state='occluded')
        target['nodes']['center']=original['nodes']['center']
        b['pose_json']=encode(target)
        result=decode(copy_points(a,b,reference='center'))
        self.assertEqual(result['nodes']['center'],target['nodes']['center'])
        self.assertEqual(result['nodes']['left'],target['nodes']['left'])
        self.assertEqual(result['nodes']['right'],target['nodes']['right'])
        self.assertEqual(point(result,'rear'),point(original,'rear'))
        self.assertEqual(result['nodes']['rear']['copied_from'],1)
        self.assertEqual(transform(a,{'w':60},'auto'),{})
        large=decode(transform(a,{'w':60},'scale')['pose_json'])
        self.assertEqual(point(large,'left'),(9.,12.))
        original['nodes']['left']['locked']=True
        b['pose_json']=encode(original)
        with self.assertRaises(ValueError):
            transform(b,{'x':65},'move')
        outside=decode(transform(a,{'x':0},'move',200,100)['pose_json'])
        self.assertLess(point(outside,'left')[0],0)
        self.assertIsNone(curve_result(b,(10,20),'left','point',200,100))

    def test_point_only_interpolation_across_missing_instance(self):
        s=V5AnnotationSession()
        s.width,s.height=200,100
        rows=[record(f) for f in (1,3)]
        s.base_df=pd.DataFrame(rows)
        s.rebuild()
        s.add_command(EditCommand('interpolate',dict(track_id=1,anchors=rows,
            pose_mode='points',pose_keys=['right'],create_point_rows=True)))
        row=s.frame_rows(2).iloc[0]
        self.assertEqual((row.x,row.y,row.w,row.h),(36,16,0,0))
        self.assertIsNone(point(decode(row.pose_json),'left'))
        anchor=s.frame_rows(1).iloc[0]
        updated=edit_point(anchor,'right','place',0.,0.,200,100)
        s.add_command(EditCommand('update_box',dict(target_uids=[str(anchor._review_uid)],ranges=[(1,1)],**updated)))
        self.assertEqual(s.frame_rows(2).iloc[0].x,19.)
        s.undo()
        self.assertEqual(s.frame_rows(2).iloc[0].x,36.)
        s.rebuild()
        self.assertEqual(s.frame_rows(2).iloc[0].x,36.)

    def test_partial_gaps_undo_rebuild_and_sqlite(self):
        s=V5AnnotationSession()
        rows=[record(f) for f in (1,2,4,5)]
        p=animal(2)
        p['nodes']['left']=blank(p)['nodes']['left']
        p['nodes']['right'].update(state='occluded',origin='manual')
        rows[1]['pose_json']=encode(p)
        s.base_df=pd.DataFrame(rows)
        s.rebuild()
        def pose_at(f):
            return decode(s.frame_rows(f).iloc[0].pose_json)
        s.add_command(EditCommand('add',{'ranges':[(3,3)],'track_id':11,'class':'bee','box':record(3)}))
        self.assertFalse(pose_at(3))
        s.undo()
        s.add_command(EditCommand('interpolate',dict(track_id=1,anchors=[rows[0],rows[-1]])))
        self.assertEqual(point(pose_at(2),'left'),(20,12))
        self.assertEqual(pose_at(2)['nodes']['right'],p['nodes']['right'])
        self.assertEqual(point(pose_at(3),'center'),(31,20))
        self.assertEqual(s.frame_rows(2).iloc[0].x,29.)
        r=s.frame_rows(1).iloc[0]
        change=edit_point(r,'left','place',24.,12.,200,100)
        s.add_command(EditCommand('update_box',dict(target_uids=[str(r._review_uid)],ranges=[(1,1)],**change)))
        self.assertEqual(point(pose_at(2),'left'),(24,12))
        self.assertEqual(point(pose_at(3),'left'),(24,12))
        s.undo()
        self.assertEqual(point(pose_at(2),'left'),(20,12))
        s.redo()
        saved=[pose_at(i) for i in range(1,6)]
        s.rebuild()
        self.assertEqual(saved,[pose_at(i) for i in range(1,6)])
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'pose.sqlite'
            snap,_=s.prepare_save(path)
            snap.save_edited_as(path)
            s=V5AnnotationSession()
            s.load_annotation(path)
            self.assertEqual(saved,[pose_at(i) for i in range(1,6)])

    def test_curve_reference_fill_no_source_uid_reuse(self):
        rows={f:record(f) for f in (1,5)}
        path,originals,added=curve_inputs(rows,1,5,'left','whole',True,None)
        self.assertEqual(added,{2,3,4})
        self.assertEqual(path[3]['x'],22.)
        self.assertEqual(originals[3]['x'],31.)
        result=curve_result(originals[3],(25,15),'left','whole',200,100)
        self.assertEqual(result['x'],34.)
        self.assertEqual(point(decode(result['pose_json']),'rear'),(34,38))
        result=curve_result(originals[3],(25,15),'left','point',200,100)
        self.assertEqual(result['x'],31.)
        self.assertEqual(point(decode(result['pose_json']),'rear'),(31,35))

    def test_missing_point_survives_multiple_candidate_check(self):
        engine=BeeBehaviorAnalyzer('',{},load_model=False,postprocess_config=load_config('Circular bumblebee'))
        engine.pose_height=200
        from core.inference_roi import Region
        engine.region=Region(dict(schema='annotation-reviewer.roi',version=1,video=dict(width=200,height=200),
                                 shapes=[dict(type='circle',op='include',center=[x,30],radius=28)
                                         for x in (40,145)]),200,200)
        pose=make_pose([[1,1,.35],[40,30,.98]],['head','thorax'])
        rows=[dict(detected=1,pose_json=encode(pose),track_id=i,x=40,y=25,**{'class':'bee'}) for i in (1,2)]
        finalize_poses(engine,{1:dict(data=rows)})
        self.assertEqual(set(rows[0]['pose_review'].split(',')),{'multiple','low_score'})
        pose['nodes']['head']['state']='missing'
        for row in rows:
            row['pose_json']=encode(pose)
        finalize_poses(engine,{1:dict(data=rows)})
        self.assertEqual(set(rows[0]['pose_review'].split(',')),{'multiple','missing_point'})

    def test_in_flight_region_without_include_count_keeps_legacy_grouping(self):
        from inference.postprocess.pose import pose_group
        previous_region = object()
        self.assertEqual(pose_group(previous_region, 7, 40, 30, None, 200), ('half', False))
        self.assertEqual(pose_group(previous_region, 7, 40, 170, None, 200), ('half', True))
        self.assertEqual(pose_group(None, 7, 40, 170, None), ('track', 7))

    def test_time_limit_is_independent_of_frame_count(self):
        cfg=load_config('Circular bumblebee')
        self.assertEqual(cfg['parameters']['POSE_GAP_MS'],100)
        engine=BeeBehaviorAnalyzer('',{},load_model=False,postprocess_config=cfg)
        engine.pose_height=200
        engine.modules['pose_interpolation']=True
        for fps,n,allowed in [(20,2,True),(25,3,False),(30,3,True),(60,6,True),(60,7,False),(120,12,True)]:
            engine.current_fps=fps
            frames={f:dict(data=[]) for f in range(1,n+5)}
            for f in (1,2,n+3,n+4):
                row=engine._build_track_item('v',1.,f,1,1,1,90,400,'bee','model','visible',50,20,20,20)
                row['pose_json']=encode(make_pose([(75,20,1),(50,20,1)],['head','thorax']))
                frames[f]['data'].append(row)
            finalize_poses(engine,frames)
            self.assertEqual(sum(bool(frames[i]['data']) for i in range(3,3+n)), n if allowed else 0)

class PoseActionTests(unittest.TestCase):
    setUpClass = fixtures.ReviewerTests.__dict__['setUpClass']
    setUp = fixtures.ReviewerTests.setUp

    def test_new_id_without_frames_and_confirm_state(self):
        w = self.w
        w.show()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.pose_panel)
        w.id_edit.setText('99')
        w.pose_panel.project_names = lambda: {'bee': ['center','left','right','rear']}
        w.pose_panel.options()
        dialog = w.pose_panel.edit_options
        self.assertEqual(dialog.source.currentData(), 'empty')
        dialog.source.setCurrentIndex(dialog.source.findData('prev'))
        self.assertEqual(dialog.frame.text(), '')
        dialog.reject()
        w.edit_tabs.setCurrentIndex(0)
        self.app.processEvents()
        from ui.reviewer_controls import describe, operate
        check = w.change_confirm_check
        for value, state in ((True, 2), (False, 0), (True, 2)):
            operate(check, 'check', value)
            self.assertEqual(describe(check)['check_state'], state)
            self.assertEqual(w.edit_confirmation_required('change_position'), value)

    def test_box_add_pose_without_pose_rows(self):
        w=self.w
        w.show()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentIndex(0)
        w.id_edit.setText('99')
        self.app.processEvents()
        self.assertTrue(w.box_pose_mode.isEnabled())
        w.box_pose_mode.setCurrentIndex(w.box_pose_mode.findData('add'))
        d=w.pose_panel.edit_options
        self.assertTrue(d.isVisible())
        self.assertEqual(w.box_pose_mode.currentData(),'auto')
        d.names.setEditText('base, l, r, tail')
        d.ok.click()
        self.assertEqual(w.pose_panel.pending_template[:2],(99,5))
        w.session.working_df['pose_json']=''
        saved=w.operation_input_history.values('position')
        self.assertEqual(saved['pose']['geometry_mode'],'auto')
        self.assertTrue(w.apply_change_btn.isChecked())
        self.assertEqual(w.change_mode_combo.currentData(),'draw_change')
        w.set_change_edit_active(False)
        self.assertIsNone(w.pose_panel.pending_template)

    def test_draw_for_new_pose_uses_typed_id_and_one_shot_template(self):
        w,s = self.w,self.w.session
        s.base_df = pd.DataFrame([record(5)])
        s.rebuild()
        w.id_edit.setText('99')
        w.change_draw_check.setChecked(True)
        w.pending_draw_box = dict(x=25,y=20,w=12,h=10)
        with patch.object(w,'current_active_row',return_value=s.frame_rows(5).iloc[0]), \
             patch.object(w,'command_update_box',return_value=False) as change:
            w.command_apply_change()
            self.assertIsNone(change.call_args.kwargs['preview_override'])
        panel = w.pose_panel
        panel.pending_template = (99,5,animal(5))
        cmd = EditCommand('add',{})
        panel.prepare_box(cmd,99)
        self.assertEqual(len(decode(cmd.params['pose_json'])['nodes']),4)
        cmd = EditCommand('add',{})
        panel.prepare_box(cmd,100)
        self.assertNotIn('pose_json',cmd.params)

    def test_selection_copy_then_adjust_and_interpolate_by_named_point(self):
        w,s=self.w,self.w.session
        w.show()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        s.base_df=pd.DataFrame([record(f) for f in (3,4,6,7)])
        s.rebuild()
        w.id_edit.setText('1')
        w.edit_tabs.setCurrentWidget(w.pose_panel)
        w.pose_panel.refresh()
        self.app.processEvents()
        api=w.reviewer_api
        def use(name,verb='click',value=None):
            api.call('control',name=name,verb=verb,value=value,allow_actions=True,revision=api.revision())
            self.app.processEvents()
        def now():
            return decode(s.frame_rows(5).iloc[0].pose_json)
        with patch.object(w,'require_video_index',return_value=True), patch.object(w,'prepare_for_annotation_edit',return_value=True), \
             patch.object(w,'sync_video_to_frame'), patch.object(w,'show_frame'), patch.object(w,'ask_confirm_edit',return_value='apply'):
            self.assertFalse(w.id_interpolate_between_check.isChecked())
            use('pose.add')
            use('pose.options.source','index',2)
            self.assertEqual(w.pose_panel.edit_options.frame.text(),'6')
            use('pose.options.ok')
            self.assertEqual(point(now(),'center'),(37,20))
            self.assertEqual(now()['nodes']['center']['copied_from'],6)
            uid=s.frame_rows(5).iloc[0]._review_uid
            api.call('edit',kind='pose',uid=uid,node='left',action='place',x=14.,y=10.,
                     allow_actions=True,revision=api.revision())
            api.call('edit',kind='pose',uid=uid,node='right',action='place',x=33.,y=15.,
                     allow_actions=True,revision=api.revision())
            self.assertEqual(len(s.commands),1)
            self.assertEqual(len(s.commands[0].params['commands']),3)
            self.assertNotIn('pose_json',s.commands[0].describe())
            self.assertIn('Copy pose', w.command_history_details_text(s.commands[0]))
            s.undo()
            self.assertTrue(s.frame_rows(5).empty)
            s.redo()
            self.assertEqual(point(now(),'left'),(14,10))
            self.assertEqual(point(now(),'right'),(33,15))
            w.pose_panel.edit.setChecked(False)
            api.call('edit',kind='pose',uid=uid,node='right',action='place',x=31.,y=16.,
                     allow_actions=True,revision=api.revision())
            self.assertEqual(len(s.commands),2)
            w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
            for key,f in zip('ab',(6,4)):
                w.set_anchor_from_row(key,s.frame_rows(f).iloc[0])
            use('interp_scope','index',1)
            use('interp_replace','index',1)
            use('interp_expand.a')
            for i in (0,2,3):
                use('pose_endpoints','check_cell',[i,0,False])
            use('pose_endpoints','set_cell',[1,1,'34.5'])
            use('interp_expand.a')
            self.assertFalse(w.pose_endpoints.isVisible())
            use('interpolate_btn')
            self.assertEqual(point(now(),'left'),(29.25,12))
            self.assertEqual(point(decode(s.frame_rows(6).iloc[0].pose_json),'left'),(28,12))
            self.assertEqual(point(now(),'center'),(37,20))
            self.assertEqual(s.frame_rows(5).iloc[0].x,37.)
            s.undo()
            self.assertEqual(point(now(),'left'),(14,10))
            s.redo()
            self.assertEqual(point(now(),'left'),(29.25,12))
            self.assertEqual(point(decode(s.frame_rows(6).iloc[0].pose_json),'left'),(28,12))

    def test_interpolation_entry_stays_visible_without_pose(self):
        w = self.w
        w.show()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        self.app.processEvents()
        for button in [*w.interp_expand.values(),w.interp_scope,w.interp_replace]:
            self.assertTrue(button.isVisible())
            self.assertFalse(button.isEnabled())
        self.assertFalse(w.pose_endpoints.isVisible())

    def test_scrollable_endpoints_missing_lock_and_manual_pair(self):
        w,s = self.w,self.w.session
        w.show()
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        names = [f'p{i}' for i in range(15)]
        pose = make_pose([(20+i,25) for i in range(15)],names,edges=[['p0',k] for k in names[1:]])
        pose['nodes']['p0']['locked'] = True
        s.base_df = pd.DataFrame([dict(record(f),pose_json=encode(pose) if f==1 else '') for f in range(1,6)])
        s.rebuild()
        for side,f in zip('ab',(1,5)):
            w.set_anchor_from_row(side,s.frame_rows(f).iloc[0])
        w.interp_expand['a'].click()
        self.app.processEvents()
        table = w.pose_endpoints
        self.assertEqual(table.rowCount(),15)
        self.assertGreater(table.verticalScrollBar().maximum(),0)
        self.assertFalse(table.cellWidget(0,3).isEnabled())
        table.cellWidget(1,3).setCurrentIndex(1)
        self.assertEqual(table.item(1,1).text(),'')
        w.set_anchor_from_row('a',s.frame_rows(3).iloc[0])
        table.item(14,1).setText('19')
        with self.assertRaises(ValueError):
            table.overrides(1,(3,5))
        table.item(14,2).setText('21')
        table.item(14,4).setText('29')
        table.item(14,5).setText('31')
        w.interp_scope.setCurrentIndex(1)
        w.interp_replace.setCurrentIndex(1)
        draft = w.operation_input_history.values('interpolate')['pose']
        w.clear_interpolation_fields()
        self.assertFalse(table.drafts)
        for side,f in zip('ab',(3,5)):
            w.set_anchor_from_row(side,s.frame_rows(f).iloc[0])
        table.restore(draft)
        self.assertEqual(len(table.overrides(1,(3,5))),2)
        with patch.object(w,'require_video_index',return_value=True), patch.object(w,'prepare_for_annotation_edit',return_value=True), \
             patch.object(w,'sync_video_to_frame'),patch.object(w,'show_frame'),patch.object(w,'ask_confirm_edit',return_value='apply'):
            w.interpolate_btn.click()
        result = decode(s.frame_rows(4).iloc[0].pose_json)
        self.assertEqual(point(result,'p14'),(24,26))
        self.assertEqual(result['edges'],pose['edges'])
        self.assertNotIn('anchors',result['nodes']['p14'])
        for f in (3,5):
            self.assertFalse(decode(s.frame_rows(f).iloc[0].pose_json))

    def test_pose_move_continuous_undo_and_detection_isolation(self):
        w,s=self.w,self.w.session
        s.base_df=pd.DataFrame([record(5),dict(record(6),pose_json='')])
        s.rebuild()
        w.id_edit.setText('1')
        w.current_frame=5
        w.change_continuous_check.setChecked(True)
        w.x_edit.setText('45')
        w.y_edit.setText('23')
        with patch.object(w,'require_video_index',return_value=True),patch.object(w,'prepare_for_annotation_edit',return_value=True), \
             patch.object(w,'sync_video_to_frame'),patch.object(w,'show_frame'),patch.object(w,'ask_confirm_edit',return_value='apply'):
            self.assertTrue(w.command_update_box(['x','y']))
            def current():
                return point(decode(s.frame_rows(5).iloc[0].pose_json),'center')
            self.assertEqual(current(),(45,22))
            w.undo_continuous_step()
            self.assertEqual(current(),(35,20))
            w.undo_continuous_step(redo=True)
            self.assertEqual(current(),(45,22))
            w.finalize_continuous_change()
            s.rebuild()
            self.assertEqual(current(),(45,22))
            self.assertFalse(decode(s.frame_rows(6).iloc[0].pose_json))

    def test_pose_delete_only_selected_points_and_preserve_lock(self):
        w,s=self.w,self.w.session
        rows=[record(f) for f in range(1,8)]
        p=animal(4)
        p['nodes']['left']['locked']=True
        rows[3]['pose_json']=encode(p)
        s.base_df=pd.DataFrame(rows)
        s.rebuild()
        w.pose_panel.interp_mode='selected'
        w.pose_panel.interp_keys=['left']
        with patch.object(w,'require_video_index',return_value=True), patch.object(w,'prepare_for_annotation_edit',return_value=True), \
             patch.object(w,'sync_video_to_frame'),patch.object(w,'show_frame'),patch.object(w,'ask_confirm_edit',return_value='apply'):
            self.assertTrue(w.interpolate_pose(1,[(1,5)],remove=True))
        self.assertEqual(len(s.working_df),7)
        for f in range(1,8):
            r=s.frame_rows(f).iloc[0]
            result=decode(r.pose_json)
            self.assertEqual(point(result,'left'),None if f in (1,2,3,5) else point(animal(f),'left'))
            self.assertEqual(point(result,'right'),point(animal(f),'right'))
            self.assertEqual(r.x,rows[f-1]['x'])
        s.undo()
        self.assertEqual(s.frame_rows(1).iloc[0].pose_json,rows[0]['pose_json'])

    def test_single_point_trajectory_fill_keeps_observed_boxes(self):
        rows={f:record(f) for f in (2,3,5)}
        p=animal(3)
        p['nodes']['left']=blank(p)['nodes']['left']
        rows[3]['pose_json']=encode(p)
        path,source,added=curve_inputs(rows,2,5,'left','point',True,None)
        self.assertEqual(added,{3})
        self.assertNotIn(4,path)
        self.assertEqual(path[3]['x'],22)
        self.assertEqual(source[3]['x'],rows[3]['x'])
        self.assertEqual(decode(source[3]['pose_json'])['nodes']['left']['origin'],'interpolated')
        self.assertEqual(decode(source[3]['pose_json'])['nodes']['center'],p['nodes']['center'])

    def test_mixed_data_and_range_only_touch_requested_instances(self):
        w,s=self.w,self.w.session
        s.base_df=pd.DataFrame([record(1),record(5),dict(record(3),pose_json='',track_id=2)])
        s.rebuild()
        command=w.reviewer_api._range_command('interpolate',1,2,4)
        s.add_command(command)
        self.assertEqual(len(s.working_df),6)
        self.assertEqual(point(decode(s.track_rows(1).sort_values('frame').iloc[2].pose_json),'center'),(31,20))
        self.assertEqual(s.track_rows(2).iloc[0].pose_json,'')
        s.undo()
        self.assertEqual(len(s.working_df),3)
