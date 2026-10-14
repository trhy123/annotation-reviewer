from dataclasses import replace
import copy
import unittest
import cv2
import numpy as np
from tracking.tracking_matcher import Match, match_template
from tracking.tracking_models import TrackingSettings
from tracking.tracking_engine import TrackingEngine
from tracking.tracking_weights import WeightState, calibrated_weights


class TrackingWeightTests(unittest.TestCase):
    def image(self):
        image = np.full((100,150,3),90,np.uint8)
        template = np.random.default_rng(124).integers(10,240,(16,16,3),dtype=np.uint8)
        image[42:58,52:68] = template
        return image,template

    def test_fixed_scoring_matches_existing_weighted_components(self):
        image,template = self.image()
        settings = TrackingSettings(weight_mode='Fixed',search_width=100,search_height=90)
        match = match_template(image,template,(60,50),settings)
        self.assertEqual((match.x,match.y),(60,50))
        self.assertAlmostEqual(match.best_score,np.dot(np.array(settings.weights)/sum(settings.weights),match.components),14)
        self.assertEqual(match.support_size,(16,16))
        self.assertLessEqual(len(match.evidence),12)

    def test_calibrated_is_default_and_holds_weights_across_frames(self):
        image,_ = self.image()
        engine = TrackingEngine(image,1,dict(x=60,y=50,w=16,h=16),TrackingSettings())
        self.assertEqual(engine.settings.weight_mode,'Calibrated')
        self.assertEqual(engine.weight_state.reason,'calibrated')
        weights = engine.weight_state.effective
        self.assertAlmostEqual(sum(weights),1)
        for frame in range(2,8):
            engine.step(image,frame)
            self.assertEqual(engine.weight_state.effective,weights)

    def test_disabled_channels_and_weak_motion_prior_are_retained(self):
        values = calibrated_weights((1,1,0,1,9),(.01,1,1,.01))
        self.assertEqual(values[2],0)
        self.assertLessEqual(values[4],.1)
        self.assertAlmostEqual(sum(values),1)
        self.assertLessEqual(max(values[:4])/(1-values[4]),.75+1e-12)

    def trusted(self):
        values = (.99,.95,.92,.90,1.)
        negative = (.2,.3,.8,.2,.7)
        return Match(50,50,.96,.2,.76,components=values,competitor_components=negative,
                     evidence=((80,50,negative),),support_size=(16,16))

    def test_adaptive_updates_only_after_twenty_reliable_accepted_matches(self):
        settings = TrackingSettings(weight_mode='Adaptive')
        state = WeightState(settings)
        before = state.effective
        for _ in range(19):
            state.observe(self.trusted(),settings,(50,50),True)
        self.assertEqual(state.effective,before)
        state.observe(self.trusted(),settings,(50,50),True)
        self.assertNotEqual(state.effective,before)
        self.assertLessEqual(max(abs(a-b) for a,b in zip(state.effective,before)),.05)

    def test_failure_borderline_and_correction_freeze_learning(self):
        settings = TrackingSettings(weight_mode='Adaptive')
        state = WeightState(settings)
        before = state.effective
        for _ in range(30):
            state.observe(self.trusted(),settings,(50,50),False)
        self.assertEqual(state.effective,before)
        self.assertEqual(state.reason,'poor')
        state.observe(replace(self.trusted(),margin=.065),settings,(50,50),True)
        self.assertEqual(state.reason,'borderline')
        state.corrected()
        for _ in range(3):
            state.observe(self.trusted(),settings,(50,50),True)
        self.assertEqual(state.trusted,0)
        self.assertEqual(state.effective,before)

    def test_worker_copy_learning_does_not_mutate_accepted_engine(self):
        image,_ = self.image()
        engine = TrackingEngine(image,1,dict(x=60,y=50,w=16,h=16),TrackingSettings(weight_mode='Adaptive'))
        worker = copy.deepcopy(engine)
        worker.weight_state.observe(self.trusted(),worker.settings,(50,50),True)
        self.assertEqual(engine.weight_state.trusted,0)
        self.assertEqual(worker.weight_state.trusted,1)

    def test_automatic_assist_reanchors_without_freezing_adaptive_learning(self):
        image,_ = self.image()
        engine = TrackingEngine(image,1,dict(x=60,y=50,w=16,h=16),TrackingSettings(weight_mode='Adaptive'))
        engine.weight_state.trusted = 12
        engine.correct_position(61,50,2,human=False)
        self.assertEqual(engine.weight_state.trusted,12)
        engine.correct_position(60,50,2)
        self.assertEqual(engine.weight_state.trusted,0)
        self.assertEqual(engine.weight_state.cooldown,3)

    def test_multi_template_weights_are_shared_and_enabling_recalibrates(self):
        image,_ = self.image()
        engine = TrackingEngine(image,1,dict(x=60,y=50,w=16,h=16),TrackingSettings())
        engine.add_template(image,2,dict(x=60,y=50,w=16,h=16))
        engine.templates[1]['weight_contrast'] = (0,0,1,0)
        engine.rebuild_weights()
        both = engine.weight_state.effective
        engine.templates[1]['enabled'] = False
        engine.rebuild_weights()
        self.assertNotEqual(engine.weight_state.effective,both)

    def test_explicit_background_uses_existing_matcher_and_falls_back_if_small(self):
        image,_ = self.image()
        settings = TrackingSettings(background_box=(115,50,30,40))
        engine = TrackingEngine(image,1,dict(x=60,y=50,w=16,h=16),settings)
        self.assertEqual(engine.weight_state.reason,'calibrated')
        engine.settings = replace(settings,background_box=(115,50,2,2))
        engine.calibrate_weights(image,1)
        self.assertEqual(engine.weight_state.reason,'calibrated')


if __name__ == '__main__':
    unittest.main()
