import unittest
from types import SimpleNamespace

import cv2
import numpy as np
import pandas as pd

from core.pose import decode, encode, make_pose, point
from tracking.pose_tracking import apply_points, stored_pose, moved_pose, template_step, choose_instance
from tracking.tracking_models import TrackingBuffer, TrackingSettings


def fixture():
    session = SimpleNamespace(width=240, height=150, track_rows=lambda _: pd.DataFrame())
    buf = TrackingBuffer(session, 3, 'bee', 'Manual')
    pose = make_pose([[40,40],[60,60],[80,40],[60,90]], ['left','root','right','tail'],
                     edges=[['root',key] for key in ('left','right','tail')])
    return buf, pose


class TestPoseTrack(unittest.TestCase):
    def test_point_only_undo_derived_box_and_locked_node(self):
        b,p = fixture()
        p['nodes']['left']['locked'] = True
        row = apply_points(b,1,p,'manual',240,150)
        self.assertEqual((row['w'],row['h']),(0,0))
        moved = moved_pose(p,'root',65,65,240,150)
        self.assertEqual(point(moved,'left'),(40,40))
        self.assertEqual(point(moved,'tail'),(65,95))
        row = apply_points(b,1,moved,'copied',240,150,box_nodes=['root','tail','right'],padding=.2)
        self.assertGreater(row['w'],20)
        self.assertEqual(b.undo(),1)
        self.assertEqual(stored_pose(b,1),dict(p,box_source='none'))
        b.undo(redo=True)
        self.assertEqual(point(stored_pose(b,1),'tail'),(65,95))
        self.assertEqual(b.command().params['added_rows'][0]['pose_json'],row['pose_json'])

    def test_edit_anchor_and_auto_box_at_image_edge(self):
        from core.pose import edit_point
        from core.pose_edit import curve_result
        buf,pose = fixture()
        row = apply_points(buf,1,pose,'manual',240,150)
        update = edit_point(row,'root','place',0,0,240,150)
        self.assertEqual(update['box'],dict(x=50,y=40,w=0,h=0))
        row = apply_points(buf,2,pose,'manual',240,150,box_nodes=['left','root'],padding=.1)
        moved = curve_result(row,(0,0),'left','point',240,150)
        self.assertEqual((moved['x'],moved['y'],moved['w'],moved['h']),(30,30,72,72))
        hidden = edit_point(row,'root','remove',None,None,240,150)
        self.assertEqual(hidden['box']['w'],0)
        restored = edit_point(dict(row,**hidden),'root','place',60,60,240,150)
        self.assertEqual(restored['box']['w'],row['w'])
        beyond=edit_point(row,'root','place',245.5,-12,240,150)
        self.assertEqual(point(decode(beyond['pose_json']),'root'),(245.5,-12))
        with self.assertRaises(ValueError):
            edit_point(row,'root','place',float('inf'),60,240,150)

    def test_ambiguity_and_missing(self):
        _,p=fixture()
        nearby=moved_pose(p,'root',62,63,240,150)
        far=moved_pose(p,'root',160,65,240,150)
        def candidate(p):
            return dict(pose_json=encode(p),assist_confidence=.95)
        self.assertEqual(choose_instance([candidate(nearby),candidate(far)],p,45),candidate(nearby))
        self.assertIsNone(choose_instance([candidate(nearby)]*2,p,45))
        self.assertIsNone(choose_instance([candidate(far)],p,45))

    def test_templates_from_partial_frames(self):
        _,p=fixture()
        image=np.random.default_rng(6).integers(0,256,(150,240,3),np.uint8)
        keys=list(p['nodes'])
        cfg=TrackingSettings(search_width=56,search_height=56,weight_mode='Fixed')
        p['nodes']['tail'].update(x=None,y=None,state='missing')
        active,_=template_step({},image,1,cfg,p,keys,(24,24),True,seed=True)
        self.assertEqual(set(active),{'left','root','right'})
        _,p=fixture()
        p['nodes']['left'].update(x=-10)
        active,_=template_step(active,image,2,cfg,p,keys,(24,24),True,seed=True)
        self.assertEqual(set(active),set(keys))
        self.assertEqual([len(active[k].templates) for k in keys],[1,2,2,1])

    def test_template_branch(self):
        _,p=fixture()
        f=np.random.default_rng(4).integers(0,256,(150,240,3),np.uint8)
        g=cv2.warpAffine(f,np.float32([[1,0,3],[0,1,2]]),(240,150))
        cfg=TrackingSettings(search_width=56,search_height=56,weight_mode='Fixed')
        for linked in (False,True):
            engines,_=template_step({},f,1,cfg,p,list(p['nodes']),(23,23),linked,seed=True)
            engines,results=template_step(engines,g,2,cfg,p,list(p['nodes']),(23,23),linked)
            self.assertEqual(len(results),4)
            np.testing.assert_allclose([results['root'][key] for key in ('x','y')],[63,62],atol=1)


    def test_general_csv(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from inference.pose_import import source_format, predictions
        with TemporaryDirectory() as root:
            path=Path(root)/'two.csv'
            path.write_text('frame0,x1,y1,x2,y2,conf,a_x,a_y,a_score,b_left_x,b_left_y,b_left_score\n'
                            '0,2,3,9,10,.75,6,7,.9,,,\n')
            self.assertEqual(source_format(path),'csv')
            f,rows=next(predictions(path))
            pose=decode(rows[0][2])
            self.assertEqual(f,1)
            self.assertEqual(list(pose['nodes']),['a','b_left'])
            self.assertEqual(point(pose,'a'),(6,7))
            self.assertIsNone(point(pose,'b_left'))


import test_tracking_ui as fixtures
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest


class TestTrackingPointPanel(unittest.TestCase):
    setUpClass = fixtures.TrackingGuiTests.__dict__['setUpClass']
    setUp = fixtures.TrackingGuiTests.setUp
    tearDown = fixtures.TrackingGuiTests.tearDown

    def prepare(self,mode):
        self.window.resize(1460,940)
        self.window.show()
        self.panel.track_id.setText('21')
        self.panel.box_mode.setCurrentIndex(mode)
        self.panel.point_set.click()
        self.panel.point_names.setText('left, root, right, tail')
        self.panel.set_names.click()
        QTest.qWait(50)
        return self.controller.points

    def test_drawer_and_subset(self):
        pt=self.prepare(4)
        p=self.panel
        QTest.mouseClick(p.point_table.viewport(),Qt.LeftButton,pos=p.point_table.visualItemRect(p.point_table.item(1,1)).center())
        self.assertTrue(p.point_set.isChecked())
        self.assertEqual(pt.key,'root')
        p.point_table.item(0,2).setCheckState(Qt.Unchecked)
        p.point_table.item(3,2).setCheckState(Qt.Unchecked)
        p.point_name.setCurrentIndex(0)
        QTest.mouseClick(p.status,Qt.LeftButton)
        self.assertFalse(p.point_set.isChecked())
        p.point_set.click()
        self.window.command_mode_tabs.setCurrentIndex(0)
        self.window.command_mode_tabs.setCurrentWidget(p)
        self.assertFalse(p.point_set.isChecked())
        pt.mark((10,10))
        pt.mark((60,50))
        pt.mark((80,60))
        pt.mark((160,80))
        row=self.controller.buffer.rows[1]
        self.assertEqual((row['x'],row['y'],row['w'],row['h']),(70,55,30,20))
        self.assertEqual(point(decode(row['pose_json']),'tail'),(160,80))

    def test_clearing_point_does_not_lock_or_change_an_id(self):
        pt=self.prepare(4)
        self.panel.point_name.setCurrentIndex(-1)
        self.panel.point_lock.click()
        self.assertIsNone(pt.key)
        self.assertFalse(self.panel.point_table.selectedIndexes())
        self.assertEqual(self.panel.track_id.text(),'21')
        self.assertIsNone(self.controller.buffer)

    def test_partial_mark_preserves_previous_frame_templates(self):
        pt=self.prepare(3)
        pt.mark((40,40))
        image=np.random.default_rng(2).integers(0,256,(150,240,3),np.uint8)
        pt.engines,_=template_step({},image,1,TrackingSettings(),pt.current(),pt.keys(),(24,24),True,seed=True)
        self.window.current_frame=2
        self.panel.point_name.setCurrentIndex(1)
        pt.mark((-15.5,60))
        self.assertEqual(point(pt.current(),'root'),(-15.5,60))
        self.assertIn('left',pt.engines)

    def test_missing_lock_and_copy_both_directions(self):
        pt=self.prepare(3)
        pt.mark(state='occluded')
        self.assertEqual(pt.key,'root')
        pt.mark((50,60))
        pt.mark((80,70))
        pt.mark(state='missing')
        self.assertEqual(stored_pose(self.controller.buffer,1)['nodes']['left']['state'],'occluded')
        self.assertEqual(self.controller.buffer.rows[1]['w'],0)
        self.window.current_frame=2
        pt.copy(-1)
        self.panel.point_name.setCurrentIndex(1)
        pt.lock()
        pt.mark((100,90),drag=True)
        self.assertEqual(point(pt.current(),'root'),(50,60))
        pt.lock()
        pt.mark((100,90),drag=True)
        self.window.current_frame=1
        self.panel.overwrite.setChecked(True)
        pt.copy(1)
        self.assertEqual(point(pt.current(),'root'),(100,90))

    def test_late_model_info_preserves_user_defined_names_and_box_controls(self):
        p=self.panel
        p.box_mode.setCurrentIndex(2)
        pt=self.controller.points
        pt.model_ready({'0':['left','right']})
        self.assertEqual(list(pt.schema['nodes']),['left','right'])
        pt.model_ready({'0':['new']})
        self.assertEqual(list(pt.schema['nodes']),['left','right'])
        p.box_mode.setCurrentIndex(0)
        self.assertTrue(p.point_name.isHidden())
        self.assertFalse(p.manual_width.isHidden())

    def test_reuse(self):
        pt=self.prepare(5)
        self.assertTrue(pt.begin())
        _,p=fixture()
        apply_points(self.controller.buffer,1,p,'manual',180,140,box_nodes=list(p['nodes']))
        self.window.current_frame=2
        pt.mark((46,43))
        self.assertEqual(point(pt.current(),'tail'),(66,93))
        self.assertEqual(self.controller.buffer.rows[2]['x'],self.controller.buffer.rows[1]['x']+6)
        self.assertEqual(self.controller.buffer.rows[2]['w'],self.controller.buffer.rows[1]['w'])
        self.controller.delete_point()
        self.assertIsNone(point(pt.current(),'left'))
        self.assertEqual(point(pt.current(),'tail'),(66,93))
