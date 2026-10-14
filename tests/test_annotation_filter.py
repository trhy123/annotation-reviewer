import unittest
import numpy as np
import pandas as pd
from core.annotation_filter import (apply_filter, condition_mask, evaluate_rules, filter_records,
                                    interpolation_mask, motion_metrics)


def condition(field, op, value='', value2=''):
    return dict(field=field,operator=op,value=value,value2=value2)


class AnnotationFilterTests(unittest.TestCase):
    def records(self, coordinates=None):
        coordinates = coordinates or [(float(i),0.) for i in range(6)]
        return filter_records(pd.DataFrame([
            dict(_review_uid=f'u{i}',frame=i+1,track_id=1,x=x,y=y,source='detected',custom='a' if i<3 else 'b')
            for i,(x,y) in enumerate(coordinates)]))

    def test_all_any_and_nested_groups_keep_conditions_on_one_row(self):
        frame = self.records()
        frame.loc[0,'source'] = 'drop_interp'
        rules = dict(mode='all',conditions=[condition('source','equals','drop_interp'),condition('x','>',3)])
        self.assertEqual(len(apply_filter(frame,dict(rows=rules),fps=25).records),0)
        rules['mode'] = 'any'
        self.assertEqual(len(apply_filter(frame,dict(rows=rules),fps=25).records),3)
        nested = dict(mode='all',conditions=[rules,condition('custom','equals','a')])
        self.assertEqual(apply_filter(frame,dict(rows=nested),fps=25).records['_filter_uid'].tolist(),['u0'])

    def test_custom_columns_numeric_comparisons_sets_strings_and_missing(self):
        frame = pd.DataFrame(dict(custom=[1.,2.,3.,np.nan],name=['abc','abd','x','']))
        for op, value, expected in [('>',1,[False,True,True,False]),('in','1,3',[True,False,True,False]),
                                    ('not equals',2,[True,False,True,False])]:
            self.assertEqual(condition_mask(frame,condition('custom',op,value)).tolist(),expected)
        self.assertEqual(condition_mask(frame,condition('name','starts with','ab')).sum(),2)
        self.assertEqual(condition_mask(frame,condition('name','is missing')).tolist(),[False,False,False,True])
        with self.assertRaises(ValueError):
            condition_mask(frame,condition('missing field','equals','x'))
        with self.assertRaises(ValueError):
            condition_mask(frame,condition('custom','>', 'oops'))

    def test_direction_range_wraps_at_zero(self):
        frame = pd.DataFrame({'@direction':[355.,5.,180.,np.nan]})
        self.assertEqual(condition_mask(frame,condition('@direction','between',350,10)).tolist(),[True,True,False,False])

    def test_explicit_interpolation_flags_and_curve_fill_do_not_guess_from_detection(self):
        frame = pd.DataFrame(dict(interpolated=['true','false','',None],detected=[1,0,0,0],
                                  position_source=['manual_point','manual_point','curve_fill','manual_point']))
        self.assertEqual(interpolation_mask(frame).tolist(),[True,False,True,False])
        truth = pd.DataFrame(dict(flag=['true','false','unknown','']))
        self.assertEqual(condition_mask(truth,condition('flag','is false')).tolist(),[False,True,False,False])

    def test_id_statistics_count_distinct_frames_after_raw_conditions(self):
        frame = self.records()
        frame.loc[:2,'source'] = 'drop_interp'
        duplicate = frame.iloc[[0]].copy()
        duplicate['_filter_uid'] = 'duplicate'
        frame = pd.concat((frame,duplicate),ignore_index=True)
        query = dict(rows=dict(conditions=[condition('source','equals','drop_interp')]),
                     ids=dict(conditions=[condition('@frames','>=',3)]))
        result = apply_filter(frame,query,fps=25)
        self.assertEqual(len(result.records),4)
        self.assertEqual(result.summary.iloc[0]['@frames'],3)
        self.assertEqual(result.summary.iloc[0]['@interpolated_frames'],3)
        query['ids']['conditions'][0]['value'] = 4
        self.assertTrue(apply_filter(frame,query,fps=25).records.empty)

    def test_speed_direction_and_segment_geometry(self):
        result = motion_metrics(self.records(),fps=10)
        np.testing.assert_allclose(result['@speed'],10)
        np.testing.assert_allclose(result['@direction'],0)
        np.testing.assert_allclose(result['@overall_direction'],0)
        np.testing.assert_allclose(result['@path_length'],5)
        np.testing.assert_allclose(result['@displacement'],5)
        np.testing.assert_allclose(result['@tortuosity'],1)
        np.testing.assert_allclose(result['@acceleration'],0,atol=1e-10)

    def test_quadratic_acceleration_and_signed_braking(self):
        frame = self.records([(float(t*t),0) for t in range(6)])
        result = motion_metrics(frame,fps=1)
        np.testing.assert_allclose(result['@acceleration'],2)
        np.testing.assert_allclose(result['@ax'],2)
        np.testing.assert_allclose(result['@tangential_acceleration'][1:],2)

    def test_curvature_and_vertical_acceleration_on_a_known_parabola(self):
        frame = self.records([(float(t),float(t*t)) for t in range(6)])
        result = motion_metrics(frame,fps=1)
        np.testing.assert_allclose(result['@curvature'],2/(1+4*np.arange(6,dtype=float)**2)**1.5)
        np.testing.assert_allclose(result['@ay'],-2)
        self.assertTrue((result['@tortuosity']>1).all())

    def test_measurement_smoothing_uses_picture_span_for_manual_sampling(self):
        manual = pd.DataFrame([dict(manual_track_name='M',manual_frame_aligned=f,point_order=i,x_px=x,y_px=0)
            for i,(f,x) in enumerate(((1,0),(5,100),(9,8)))])
        records = filter_records(pd.DataFrame(),manual)
        original = records.copy(deep=True)
        a,b = motion_metrics(records,fps=1),motion_metrics(records,fps=1,window=3)
        pd.testing.assert_frame_equal(a,b)
        pd.testing.assert_frame_equal(records,original)

    def test_gaps_duplicate_times_and_excluded_interpolation_are_not_bridged(self):
        frame = self.records()
        frame.loc[3:,'frame'] += 20
        result = motion_metrics(frame,fps=1)
        np.testing.assert_allclose(result['@path_length'],2)
        frame = self.records()
        frame.loc[2,'source'] = 'interp'
        result = motion_metrics(frame,fps=1,include_interpolated=False)
        self.assertTrue(np.isnan(result.loc[2,'@speed']))
        self.assertEqual(result.loc[0,'@path_length'],1)
        duplicate = frame.iloc[[4]].copy()
        frame = pd.concat((frame,duplicate),ignore_index=True)
        self.assertTrue(motion_metrics(frame,fps=1).loc[frame.frame.eq(5),'@speed'].isna().all())

    def test_stationary_closed_paths_and_short_segments_are_undefined_where_needed(self):
        stationary = motion_metrics(self.records([(1.,1.)]*6),fps=1)
        self.assertTrue(stationary['@direction'].isna().all())
        self.assertTrue(stationary['@tortuosity'].isna().all())
        square = motion_metrics(self.records([(0,0),(1,0),(1,1),(0,1),(0,0)]),fps=1)
        self.assertTrue(square['@overall_direction'].isna().all())
        self.assertEqual(square.loc[0,'@path_length'],4)
        np.testing.assert_allclose(square['@turning_angle'].iloc[1:-1],90)
        pair = motion_metrics(self.records([(0,0),(1,0)]),fps=1)
        self.assertTrue(pair['@acceleration'].isna().all())

    def test_cm_and_camera_coordinates_reuse_existing_scale_mapping(self):
        frame = self.records()
        result = motion_metrics(frame,fps=10,unit='cm',calibration=2.)
        np.testing.assert_allclose(result['@speed'],5)
        matrices = {f:np.array([[1,0,-(f-1)],[0,1,0],[0,0,1]],float) for f in range(1,7)}
        result = motion_metrics(frame,fps=10,matrices=matrices)
        np.testing.assert_allclose(result['@speed'],0,atol=1e-10)
        with self.assertRaises(ValueError):
            motion_metrics(frame,fps=10,unit='cm')

    def test_manual_records_keep_actual_columns_and_distinct_identity(self):
        manual = pd.DataFrame([dict(manual_track_name='bee',manual_frame_aligned=f,point_order=i,
            x_px=i,y_px=0,custom_note='checked') for i,f in enumerate((1,3,5))])
        frame = filter_records(self.records(),manual)
        result = apply_filter(frame,dict(source='Manual points',rows=dict(conditions=[condition('custom_note','equals','checked')])),fps=10)
        self.assertEqual(len(result.records),3)
        self.assertTrue(result.records['_filter_uid'].str.startswith('manual:').all())
        self.assertEqual(len(result.summary),1)


if __name__ == '__main__':
    unittest.main()
