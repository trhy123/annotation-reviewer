import copy
import unittest
from unittest.mock import Mock
from inference.inference_config import load_config, list_presets
from inference.postprocess.pipeline import validate_pipeline, run_frame
from inference.inference_engine import BeeBehaviorAnalyzer


class PostprocessModulesTests(unittest.TestCase):
    def test_presets_define_pipeline_and_invalid_dependencies_are_rejected(self):
        for _,name,_,preset in list_presets():
            config=load_config(name)
            self.assertEqual(config['pipeline'],preset['pipeline'])
            for group in ('frame','relink','finalize'):
                bad=copy.deepcopy(config);bad['pipeline'][group].append(bad['pipeline'][group][0])
                with self.assertRaises(ValueError):load_config(name,bad)
            bad=copy.deepcopy(config);bad['pipeline']['frame'].reverse()
            with self.assertRaises(ValueError):load_config(name,bad)
            order=list(reversed(config['pipeline']['relink']))
            config['pipeline']['relink']=order
            self.assertEqual(load_config(name,config)['pipeline']['relink'],order)

    def test_relink_priority_really_changes_which_candidate_wins(self):
        config=load_config('revised')
        engine=BeeBehaviorAnalyzer('',{},load_model=False,postprocess_config=config)
        engine._try_hornet_occlusion_resume=Mock(return_value=None)
        engine._try_general_relink=Mock(return_value=11)
        engine._try_drop_relink=Mock(return_value=22)
        engine._try_dormant_static_relink=Mock(return_value=None)
        args=(None,10,{},set(),[],[],{})
        self.assertEqual(engine._run_relink_routes(*args),(11,'general_relink'))
        engine.postprocess_config['pipeline']['relink']=['drop_relink','general_relink','hornet_resume','static_relink']
        self.assertEqual(engine._run_relink_routes(*args),(22,'drop_relink'))

    def test_frame_dispatch_uses_one_shared_context(self):
        config=load_config();engine=Mock();engine.postprocess_config=config
        ctx=object();run_frame(engine,ctx)
        self.assertEqual([c[0] for c in engine.method_calls],['_stage_'+stage for stage in config['pipeline']['frame']])
        self.assertTrue(all(c[1]==(ctx,) for c in engine.method_calls))
        self.assertEqual(BeeBehaviorAnalyzer._try_general_relink.__module__,'inference.postprocess.relink')
        self.assertEqual(BeeBehaviorAnalyzer._retrofit_interpolation_sequence.__module__,'inference.postprocess.interpolation')
