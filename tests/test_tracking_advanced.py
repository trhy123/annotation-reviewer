from dataclasses import replace
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from tracking.tracking_candidates import candidate_positions, color_descriptor, color_similarity
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_matcher import Match, match_template
from tracking.tracking_models import TrackingSettings
from test_tracking_pose import pattern, scene
import test_tracking_interactive as fixtures


class TrackingAdvancedTests(unittest.TestCase):
    def test_multichannel_color_proposal_works_when_luma_and_gradient_are_disabled(self):
        template = pattern()[:16,:16]
        image = np.zeros((60,90,3),np.uint8)
        image[20:36,40:56] = template
        response = np.zeros((45,75),np.float32)
        response[2,2] = 1
        edge = cv2.Canny(image,60,140)
        te = cv2.Canny(template,60,140)
        settings = TrackingSettings(weights=(0,0,1,0,0),candidate_strategy='Multi-channel',candidate_budget=1)
        self.assertEqual(list(candidate_positions(response,response,image,template,edge,te,settings)),[(40,20)])
        classic = replace(settings,candidate_strategy='Combined')
        self.assertEqual(list(candidate_positions(response,response,image,template,edge,te,classic)),[(2,2)])

    def test_candidate_budget_and_cross_channel_suppression_are_bounded(self):
        template = pattern()[:16,:16]
        image = scene(template)
        settings = TrackingSettings(candidate_strategy='Multi-channel',candidate_budget=24)
        result = match_template(image,template,(90,70),settings)
        self.assertAlmostEqual(result.x,90,delta=1)
        self.assertAlmostEqual(result.y,70,delta=1)
        points = [(x,y) for x,y,_scores in result.evidence]
        self.assertLessEqual(len(points),24)
        self.assertEqual(len(points),len(set(points)))
        for index,(x,y) in enumerate(points):
            for xx,yy in points[index+1:]:
                self.assertTrue(abs(xx-x)>8 or abs(yy-y)>8)

    def test_histogram_distinguishes_distributions_with_identical_mean_colors(self):
        a = np.zeros((12,12,3),np.uint8)
        b = np.zeros_like(a)
        a[:6],a[6:] = (0,0,255),(255,255,0)
        b[:6],b[6:] = (0,255,0),(255,0,255)
        self.assertEqual(color_similarity(b,color_descriptor(a,'Mean'),'Mean'),1)
        self.assertAlmostEqual(color_similarity(a,color_descriptor(a,'HSV histogram'),'HSV histogram'),1)
        self.assertLess(color_similarity(b,color_descriptor(a,'HSV histogram'),'HSV histogram'),.1)
        mask = np.zeros((12,12),np.uint8)
        mask[:6] = 1
        changed = a.copy()
        changed[6:] = (255,0,0)
        self.assertAlmostEqual(color_similarity(changed,color_descriptor(a,'HSV histogram',mask),'HSV histogram',mask),1)

    def engine(self, **options):
        settings = TrackingSettings(evolution=1,tether=0,guard_update=True,**options)
        template = pattern()
        engine = TrackingEngine(scene(template),1,dict(x=90,y=70,w=32,h=24),settings)
        altered = scene(np.clip(template.astype(int)+12,0,255).astype(np.uint8))
        return engine,altered

    def test_accepted_position_can_hold_template_below_update_threshold(self):
        engine,image = self.engine(update_score=.9)
        original = engine.template.copy()
        with patch('tracking.tracking_engine.match_templates',return_value=[Match(90,70,.8,.1,.7)]):
            box,match,stop = engine.step(image,2)
        self.assertIsNotNone(box)
        self.assertFalse(stop)
        self.assertEqual(engine.template_update_reason,'confidence')
        np.testing.assert_array_equal(engine.template,original)

    def test_guard_requires_consecutive_matches_and_resets_after_manual_correction(self):
        engine,image = self.engine(update_streak=3)
        original = engine.template.copy()
        with patch('tracking.tracking_engine.match_templates',return_value=[Match(90,70,.98,.1,.88)]):
            for frame in (2,3):
                engine.step(image,frame)
                np.testing.assert_array_equal(engine.template,original)
            engine.step(image,4)
            self.assertEqual(engine.template_update_reason,'updating')
            self.assertFalse(np.array_equal(engine.template,original))
            engine.correct_position(90,70,4)
            self.assertEqual(engine.update_trusted,0)
            engine.step(image,5)
            self.assertEqual(engine.template_update_reason,'collecting')

    def test_switching_winning_template_resets_learning_streak(self):
        engine,image = self.engine(update_streak=3)
        engine.add_template(image,5,engine.box)
        for frame in (6,7):
            with patch('tracking.tracking_engine.match_templates',return_value=[Match(90,70,.99,.1,.89),Match(90,70,.8,.1,.7)]):
                engine.step(image,frame)
        self.assertEqual(engine.update_trusted,2)
        with patch('tracking.tracking_engine.match_templates',return_value=[Match(90,70,.8,.1,.7),Match(90,70,.99,.1,.89)]):
            engine.step(image,8)
        self.assertEqual(engine.active_template,1)
        self.assertEqual(engine.update_trusted,1)
        self.assertEqual(engine.template_update_reason,'collecting')

    def test_multichannel_histogram_supports_rotation_and_scale_search(self):
        template = pattern()
        settings = TrackingSettings(candidate_strategy='Multi-channel',candidate_budget=18,
                                     color_method='HSV histogram',rotation_range=20,scale_range=.1)
        result = match_template(scene(template,20,1.1),template,(90,70),settings)
        self.assertAlmostEqual(result.x,90,delta=2)
        self.assertAlmostEqual(result.y,70,delta=2)
        self.assertAlmostEqual(result.rotation,20,delta=5)
        self.assertAlmostEqual(result.scale,1.1,delta=.06)


class TrackingAdvancedGuiTests(unittest.TestCase):
    setUpClass = fixtures.TrackingInteractiveTests.__dict__['setUpClass']
    tearDown = fixtures.TrackingInteractiveTests.tearDown

    def setUp(self):
        from pathlib import Path
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = Path(folder.name) / 'settings.ini'
        for target in ('ui.window.SETTINGS_INI_PATH', 'app.config.SETTINGS_INI_PATH'):
            patcher = patch(target, settings)
            patcher.start()
            self.addCleanup(patcher.stop)
        fixtures.TrackingInteractiveTests.setUp(self)

    def test_advanced_is_scrollable_and_uses_percentages_without_changing_default_behavior(self):
        panel,w = self.panel,self.window
        self.assertEqual([panel.subtabs.tabText(i) for i in range(4)],['Track Motion','Templates','Weights','Advanced'])
        self.assertTrue(panel.advanced_page.widgetResizable())
        self.assertFalse(panel.guard_update.isChecked())
        self.assertFalse(panel.update_score.isEnabled())
        self.assertTrue(all(not label.isEnabled() for label in panel.update_labels))
        panel.guard_update.setChecked(True)
        panel.update_score.setValue(91)
        panel.update_margin.setValue(12)
        panel.update_streak.setValue(4)
        settings = w.tracking_settings()
        self.assertEqual((settings.update_score,settings.update_margin,settings.update_streak),(.91,.12,4))
        self.assertTrue(panel.update_score.isEnabled())
        self.assertTrue(all(label.isEnabled() for label in panel.update_labels))
        self.assertEqual(float(w.settings.value('tracking/update_score')),91)
        self.assertEqual(w.command_mode_tabs.minimumHeight(),250)
        self.assertEqual(w.command_mode_tabs.maximumHeight(),250)

    def run_preview_frames(self, frames):
        ctrl, w = self.ctrl, self.window
        ctrl.running = True
        ctrl._preview_pose = (w.current_frame, ctrl.template_area_box(), ctrl.search_box())
        for frame in frames:
            result = fixtures.TrackingInteractiveTests.result(self, frame)
            result['origin'] = frame - 1
            result['engine'].correct_position(92, 70, frame)
            ctrl.accept(result, paced=True)

    def test_preview_stride_records_all_frames_and_flushes_pause_and_runtime_change(self):
        ctrl, panel, w = self.ctrl, self.panel, self.window
        self.assertEqual(panel.preview_stride.value(), 1)
        panel.preview_stride.setValue(4)
        self.assertEqual(int(w.settings.value('tracking/preview_stride')), 4)
        from PySide6.QtCore import QSettings
        w.settings.sync()
        saved = QSettings(w.settings.fileName(), QSettings.IniFormat)
        self.assertEqual(int(saved.value('tracking/preview_stride')), 4)
        def display(frame, image):
            w.current_frame = frame
        with patch.object(ctrl, 'display', side_effect=display) as shown, \
                patch.object(ctrl.worker, 'submit'):
            self.run_preview_frames(range(2, 8))
            self.assertEqual(sorted(ctrl.buffer.rows), list(range(2, 8)))
            self.assertEqual([call.args[0] for call in shown.call_args_list], [5])
            self.assertEqual(w.current_frame, 5)
            ctrl.pause()
            self.assertEqual([call.args[0] for call in shown.call_args_list], [5, 7])
            self.assertEqual(w.current_frame, 7)
            self.run_preview_frames([8])
            generation = ctrl.generation
            panel.preview_stride.setValue(1)
            self.assertEqual(w.current_frame, 8)
            self.assertTrue(ctrl.running)
            self.assertEqual(ctrl.generation, generation)
            self.run_preview_frames([9])
            self.assertEqual(w.current_frame, 9)

    def test_stride_failure_and_end_of_video_show_the_last_frame(self):
        ctrl, panel, w = self.ctrl, self.panel, self.window
        panel.preview_stride.setValue(4)
        with patch.object(ctrl, 'display', side_effect=lambda frame,image:setattr(w,'current_frame',frame)) as shown, \
                patch.object(ctrl.worker, 'submit'):
            self.run_preview_frames([2])
            failure = fixtures.TrackingInteractiveTests.result(self, 3)
            failure.update(origin=2, box=None, stop=True)
            ctrl.accept(failure, paced=True)
            self.assertFalse(ctrl.running)
            self.assertEqual(w.current_frame, 3)
            self.assertEqual([call.args[0] for call in shown.call_args_list], [3])
            self.assertIn(2, ctrl.buffer.rows)
            ctrl.failure = None
            w.session.total_frames = 5
            self.run_preview_frames([4, 5])
            self.assertFalse(ctrl.running)
            self.assertEqual(w.current_frame, 5)
            self.assertIn(5, ctrl.buffer.rows)

    def test_stride_reverse_and_guided_keep_frame_order(self):
        ctrl, panel, w = self.ctrl, self.panel, self.window
        panel.preview_stride.setValue(3)
        panel.reverse.setChecked(True)
        w.current_frame = 10
        ctrl.engine.correct_position(92, 70, 10)
        ctrl.running = True
        ctrl._preview_pose = (10, ctrl.template_area_box(), ctrl.search_box())
        with patch.object(ctrl, 'display', side_effect=lambda frame,image:setattr(w,'current_frame',frame)) as shown, \
                patch.object(ctrl.worker, 'submit'):
            for frame in (9, 8, 7, 6):
                result = fixtures.TrackingInteractiveTests.result(self, frame)
                result['origin'] = frame+1
                result['engine'].correct_position(92, 70, frame)
                ctrl.accept(result, paced=True)
            self.assertEqual([call.args[0] for call in shown.call_args_list], [7])
            ctrl.pause()
            self.assertEqual(w.current_frame, 6)
            self.assertEqual(sorted(ctrl.buffer.rows), [6, 7, 8, 9])
            panel.reverse.setChecked(False)
            panel.guided.setChecked(True)
            panel.overwrite.setChecked(True)
            ctrl.held=True;ctrl.cursor=(92,70)
            self.run_preview_frames([7])
            self.assertEqual(w.current_frame, 6)
            ctrl.pause()  # Releasing Mouse guided displays the accepted frame.
            self.assertEqual(w.current_frame, 7)

    def test_stride_navigation_keeps_requested_frame_and_cancels_pending_preview(self):
        ctrl, panel, w = self.ctrl, self.panel, self.window
        panel.preview_stride.setValue(4)
        with patch.object(ctrl.worker, 'submit'):
            self.run_preview_frames([2])
        self.assertEqual(w.current_frame, 1)
        w.show_frame(20, update_panels=False, frame_override=scene(pattern()))
        self.assertEqual(w.current_frame, 20)
        self.assertFalse(ctrl.running)
        self.assertIsNone(ctrl._preview_pending)
        self.assertIn(2, ctrl.buffer.rows)

    def test_manual_decode_without_a_template_is_always_displayed(self):
        ctrl, panel, w = self.ctrl, self.panel, self.window
        panel.preview_stride.setValue(4)
        ctrl.engine = ctrl.template_box = None
        ctrl.buffer.mode = 'Manual'
        ctrl.manual_active = True
        ctrl.accept(dict(action='decode', frame=2, origin=1, generation=ctrl.generation, image=scene(pattern())))
        self.assertEqual(w.current_frame, 2)
        self.assertIsNone(ctrl._preview_pending)
        self.assertIsNone(ctrl._preview_pose[2])

    def test_stride_holds_search_overlay_at_the_visible_frame(self):
        from PySide6.QtGui import QImage, QPainter
        ctrl, panel, w = self.ctrl, self.panel, self.window
        panel.preview_stride.setValue(4)
        initial = ctrl.search_box()
        with patch.object(ctrl.worker, 'submit'):
            self.run_preview_frames([2])
        image = QImage(720, 560, QImage.Format.Format_ARGB32)
        painter = QPainter(image)
        try:
            with patch.object(w.tracking_input, 'paint_box') as boxes, \
                    patch.object(w.tracking_input, 'paint_trail'):
                w.tracking_input.paint(painter)
            self.assertTrue(any(call.args[1] == initial for call in boxes.call_args_list))
        finally:
            painter.end()

    def test_feature_change_pauses_and_invalidates_pending_result_then_recalibrates(self):
        ctrl,panel,w = self.ctrl,self.panel,self.window
        ctrl.running = True
        generation = ctrl.generation
        with patch.object(ctrl.worker,'submit') as submit:
            panel.color_method.setCurrentText('HSV histogram')
        self.assertFalse(ctrl.running)
        self.assertGreater(ctrl.generation,generation)
        self.assertEqual(submit.call_args.args[0]['action'],'weights')
        self.assertEqual(ctrl.engine.settings.color_method,'HSV histogram')
        self.assertEqual(len(ctrl.buffer.rows),0)


if __name__ == '__main__':
    unittest.main()
