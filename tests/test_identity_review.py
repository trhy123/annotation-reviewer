import unittest
import numpy as np
import pandas as pd
from core.identity_review import merge_fragment_candidates, duplicate_box_candidates, reference_fragment_candidates, merge_overlap_intervals, position_identity_plan


def tracks(points, count=21, permutations=None):
    rows=[]
    for frame in range(1,count+1):
        ids=(permutations or {}).get(frame,list(range(1,len(points)+1)))
        for index,(x,y) in enumerate(points):
            rows.append(dict(frame=frame,track_id=ids[index],x=x,y=y,w=10,h=10,
                _review_uid=f'{frame}-{index}',_review_keep=True,raw_track_id=ids[index],**{'class':'bee'}))
    return pd.DataFrame(rows)


def find_candidates(df, roots, **kwargs):
    frame=kwargs.pop('start_frame')
    rows=df[df.track_id.eq(next(iter(roots)))]
    row=rows.loc[(rows.frame-frame).abs().idxmin()].to_dict();row['frame']=frame
    return merge_fragment_candidates(df,row,**kwargs)


class IdentityReviewTests(unittest.TestCase):
    def test_rectangle_uses_reference_diagonal_offsets_direction_and_optional_iou(self):
        rows=[]
        for frame in range(1,8):
            rows.extend([dict(frame=frame,track_id=1,x=frame*10,y=20,w=6,h=8,**{'class':'bee'}),
                         dict(frame=frame,track_id=2,x=frame*10+24,y=34,w=50,h=30,**{'class':'hornet'})])
        df=pd.DataFrame(rows);seed=df[df.frame.eq(4)&df.track_id.eq(1)].iloc[0].to_dict()
        def find(**kwargs):
            return duplicate_box_candidates(df,seed,ranges=[(1,7)],area=(1,1),offset=(20,10),
                                            direction='forward',same_class=False,**kwargs)
        found=find(min_iou=None)
        self.assertEqual([(r['id'],r['start'],r['end']) for r in found],[(2,4,7)])
        self.assertAlmostEqual(found[0]['distance'],np.hypot(4,4)/10)
        self.assertFalse(find(min_iou=.02))
        backward=duplicate_box_candidates(df,seed,ranges=[(2,6)],area=(1,1),offset=(20,10),
            direction='backward',same_class=False,min_iou=None)
        self.assertEqual([(r['start'],r['end']) for r in backward],[(2,4)])
        refs=reference_fragment_candidates(df,seed,direction='backward',ranges=[(2,6)])
        self.assertEqual([(r['id'],r['start'],r['end'],r['reference']) for r in refs],[(1,2,4,True)])

    def test_nearby_search_can_ignore_iou_and_follow_a_moving_relative_offset(self):
        rows=[]
        for frame in range(1,8):
            rows.extend([dict(frame=frame,track_id=1,x=10*frame,y=20,w=20,h=20,**{'class':'wasp'}),
                         dict(frame=frame,track_id=2,x=10*frame+40,y=25,w=5,h=5,**{'class':'bee'})])
        df=pd.DataFrame(rows);seed=df.iloc[0].to_dict();bounds=[(1,7)]
        self.assertFalse(duplicate_box_candidates(df,seed,ranges=bounds,offset=(40,5),same_class=False))
        self.assertFalse(duplicate_box_candidates(df,seed,ranges=bounds,offset=(40,5),min_iou=None))
        found=duplicate_box_candidates(df,seed,ranges=bounds,offset=(40,5),min_iou=None,same_class=False,distance=.1)
        self.assertEqual([(row['id'],row['start'],row['end']) for row in found],[(2,1,7)])
        self.assertEqual(found[0]['distance'],0);self.assertEqual(found[0]['iou'],0)
        self.assertFalse(duplicate_box_candidates(df,seed,ranges=bounds,min_iou=None,same_class=False,distance=.1))

    def test_duplicates_compare_same_frame_class_geometry_and_exact_ranges(self):
        rows=[]
        for tid,x,cls in ((1,0,'ant'),(2,2,'ant'),(3,0,'wasp'),(4,80,'ant')):
            rows.extend(dict(frame=f,track_id=tid,x=x,y=0,w=10,h=10,analysis_keep=0 if tid==2 and f==2 else 1,
                             _review_keep=True,**{'class':cls}) for f in range(1,11))
        df=pd.DataFrame(rows);before=df.copy(deep=True);seed=df.iloc[0].to_dict()
        found=duplicate_box_candidates(df,seed,ranges=[(1,3),(7,9)])
        self.assertEqual([(r['id'],r['start'],r['end']) for r in found],[(2,1,1),(2,3,3),(2,7,9)])
        self.assertTrue(all(r['duplicate'] and r['from_id']==1 for r in found))
        self.assertAlmostEqual(found[0]['distance'],2/np.hypot(10,10));self.assertAlmostEqual(found[0]['iou'],2/3)
        self.assertFalse(duplicate_box_candidates(df,seed,ranges=[(1,10)],distance=.1))
        self.assertFalse(duplicate_box_candidates(df,seed,ranges=[(1,10)],min_iou=.8))
        with self.assertRaises(InterruptedError):duplicate_box_candidates(df,seed,ranges=[(1,10)],cancelled=lambda:True)
        pd.testing.assert_frame_equal(df,before)

    def test_merge_fast_path_preserves_distinct_source_ranges_and_undo(self):
        from unittest.mock import patch
        from core.reviewer_core import EditCommand,V5AnnotationSession
        session=V5AnnotationSession();session.base_df=tracks([(0,0),(40,0),(80,0)],count=10);session.rebuild()
        command=EditCommand('batch_edit',dict(commands=[
            dict(op='delete',params=dict(track_id=1,ranges=[(2,3),(7,8)])),
            dict(op='merge',params=dict(source_id=2,target_id=1,ranges=[(2,3)])),
            dict(op='merge',params=dict(source_id=3,target_id=1,ranges=[(7,8)]))]))
        with patch.object(session,'rebuild',wraps=session.rebuild) as rebuild:
            session.add_command(command);rebuild.assert_not_called()
        self.assertTrue(session.last_incremental)
        actual=session.working_df.set_index('_review_uid').sort_index()
        self.assertEqual(actual.loc['4-1','track_id'],2);self.assertEqual(actual.loc['2-2','track_id'],3)
        self.assertEqual(actual.loc['2-1','track_id'],1);self.assertEqual(actual.loc['7-2','track_id'],1)
        self.assertEqual(actual.loc['2-1','raw_track_id'],2)
        session.rebuild();pd.testing.assert_frame_equal(actual,session.working_df.set_index('_review_uid').sort_index())
        session.undo();self.assertEqual(len(session.working_df),30)
        session.redo();pd.testing.assert_frame_equal(actual,session.working_df.set_index('_review_uid').sort_index())

    def test_merge_batch_fast_path_matches_replay_with_conflict_and_interpolation(self):
        from unittest.mock import patch
        from core.reviewer_core import EditCommand,V5AnnotationSession
        session=V5AnnotationSession()
        session.base_df=pd.DataFrame([dict(frame=f,track_id=tid,x=f*10,y=20,w=10,h=10,raw_track_id=tid,**{'class':'bee'})
            for tid,frames in ((9,[1,2,3]),(1,[3,4,5]),(2,[7,10,11,12]),(8,[2,8,12])) for f in frames])
        session.rebuild()
        commands=[dict(op='delete',params=dict(track_id=9,ranges=[(3,3)])),
            dict(op='merge',params=dict(source_id=1,target_id=9,ranges=[(1,12)])),
            dict(op='merge',params=dict(source_id=2,target_id=9,ranges=[(1,12)])),
            dict(op='interpolate',params=dict(track_id=9,gap_ranges=[(6,6),(8,9)],
                anchors=[dict(frame=f,x=f*10,y=20,w=10,h=10) for f in (5,7,10)]))]
        command=EditCommand('batch_edit',dict(commands=commands))
        with patch.object(session,'rebuild',wraps=session.rebuild) as rebuild,patch.object(session,'rebuild_indexes',wraps=session.rebuild_indexes) as indexes:
            session.add_command(command)
            rebuild.assert_not_called();self.assertLessEqual(indexes.call_count,2)
        self.assertTrue(session.last_incremental)
        actual=session.working_df.set_index('_review_uid').sort_index()
        session.rebuild()
        pd.testing.assert_frame_equal(actual,session.working_df.set_index('_review_uid').sort_index())
        session.undo();self.assertEqual(set(session.working_df.track_id),{1,2,8,9})
        session.redo();pd.testing.assert_frame_equal(actual,session.working_df.set_index('_review_uid').sort_index())

    def test_preview_and_affected_rows_use_track_index_instead_of_all_frames(self):
        from unittest.mock import patch
        from core.reviewer_core import EditCommand,V5AnnotationSession
        session=V5AnnotationSession();session.base_df=tracks([(0,0),(40,0)]);session.rebuild()
        command=EditCommand('set_id',dict(track_ids=[2],ranges=[(3,6)],new_id=9))
        with patch.object(session,'_index_for_ranges',side_effect=AssertionError('all-frame scan')),patch.object(session,'_affected_mask',side_effect=AssertionError('whole-table mask')):
            self.assertEqual(len(session.affected_index(command)),4)
            self.assertIn('4 row(s)',session.preview_command(command))

    def test_intermittent_pair_swaps_change_only_wrong_result_ids(self):
        wrong={3,5,7,8,9,10,11,12,15}
        df=tracks([(0,0),(40,0)],permutations={frame:[2,1] for frame in wrong})
        original=df.copy(deep=True)
        plan=position_identity_plan(df,[1,2],[1,21],[(1,21)])
        self.assertEqual(set(plan['changed_frames']),wrong)
        self.assertEqual(len(plan['updates']),2*len(wrong))
        self.assertFalse(plan['uncertain'])
        for uid,tid in plan['updates'].items():self.assertEqual(tid,int(uid.split('-')[1])+1)
        pd.testing.assert_frame_equal(df,original)

    def test_wave_permutations_of_four_2d_targets_preserve_one_to_one_identity(self):
        wrong={5:[2,1,3,4],6:[2,3,1,4],7:[2,3,4,1],11:[1,3,4,2]}
        df=tracks([(0,0),(40,0),(40,40),(40,80)],permutations=wrong)
        plan=position_identity_plan(df.sample(frac=1,random_state=5),[4,2,1,3],[1,21],[(1,21)])
        self.assertEqual(set(plan['changed_frames']),set(wrong))
        self.assertFalse(plan['uncertain'])
        for uid,tid in plan['updates'].items():self.assertEqual(tid,int(uid.split('-')[1])+1)

    def test_vertical_and_diagonal_neighbors_do_not_use_global_x_sorting(self):
        for points in ([(0,0),(0,40)],[(0,0),(25,35)]):
            df=tracks(points,permutations={8:[2,1],9:[2,1]})
            plan=position_identity_plan(df,[1,2],[1,21],[(1,21)])
            self.assertEqual(plan['changed_frames'],[8,9])

    def test_curved_group_motion_is_not_replaced_by_anchor_interpolation(self):
        df=tracks([(0,0),(40,0)])
        df['x']+=np.sin(df.frame*.2)*15;df['y']+=np.cos(df.frame*.2)*15
        plan=position_identity_plan(df,[1,2],[1,21],[(1,21)])
        self.assertFalse(plan['updates']);self.assertFalse(plan['uncertain'])

    def test_missing_and_duplicate_boxes_are_uncertain_and_never_partially_reassigned(self):
        df=tracks([(0,0),(40,0)],permutations={6:[2,1],8:[2,1]})
        df=df[df._review_uid.ne('6-1')]
        df=pd.concat([df,df[df._review_uid.eq('8-0')].assign(_review_uid='duplicate')],ignore_index=True)
        plan=position_identity_plan(df,[1,2],[1,21],[(1,21)])
        self.assertIn(6,plan['uncertain']);self.assertIn(8,plan['uncertain'])
        self.assertFalse(any(uid.startswith(('6-','8-')) for uid in plan['updates']))

    def test_nearly_coincident_targets_are_not_forced_to_swap(self):
        df=tracks([(0,0),(40,0)],permutations={10:[2,1]})
        df.loc[df.frame.eq(10),'x']=[20,21]
        plan=position_identity_plan(df,[1,2],[1,21],[(1,21)])
        self.assertIn(10,plan['uncertain'])
        self.assertFalse(any(uid.startswith('10-') for uid in plan['updates']))

    def test_contradictory_anchors_require_review(self):
        df=tracks([(0,0),(40,0)],permutations={21:[2,1]})
        plan=position_identity_plan(df,[1,2],[1,21],[(1,21)])
        self.assertEqual(set(plan['uncertain']),set(range(2,21)))
        self.assertFalse(plan['updates'])

    def test_intermediate_anchor_can_resolve_gradual_group_rotation(self):
        df=tracks([(-30,0),(30,0)])
        angle=(df.frame-1)*np.pi/20
        x=df.x.copy();df['x']=x*np.cos(angle);df['y']=x*np.sin(angle)
        without=position_identity_plan(df,[1,2],[1,21],[(1,21)])
        with_mid=position_identity_plan(df,[1,2],[1,11,21],[(1,21)])
        self.assertTrue(without['uncertain'])
        self.assertFalse(with_mid['updates']);self.assertFalse(with_mid['uncertain'])

    def test_explicit_disjoint_range_and_selected_id_boundary_are_respected(self):
        df=tracks([(0,0),(40,0),(80,0)],permutations={4:[2,1,3],8:[2,1,3],15:[2,1,3]})
        plan=position_identity_plan(df,[1,2],[1,21],[(3,5),(14,16)])
        self.assertEqual(plan['changed_frames'],[4,15])
        self.assertFalse(any(uid.endswith('-2') for uid in plan['updates']))

    def test_invalid_anchor_is_rejected_without_guessing(self):
        df=tracks([(0,0),(40,0)])
        with self.assertRaises(ValueError):position_identity_plan(df[df._review_uid.ne('1-1')],[1,2],[1,21],[(1,21)])
        with self.assertRaises(ValueError):position_identity_plan(df,[1],[1,21],[(1,21)])

    def test_candidates_find_chain_and_small_overlap_but_reject_far_and_other_class(self):
        pieces=[]
        for tid,start,end,x,cls in ((1,1,5,0,'bee'),(2,6,10,2,'bee'),(3,12,16,4,'bee'),
                                    (4,7,12,300,'bee'),(5,6,10,2,'hornet'),(6,3,7,1,'bee')):
            pieces.extend(dict(frame=frame,track_id=tid,x=x,y=0,w=10,h=10,**{'class':cls}) for frame in range(start,end+1))
        df=pd.DataFrame(pieces);original=df.copy(deep=True)
        found=find_candidates(df,{1},start_frame=4,direction='forward',max_gap=5,distance=2,overlap=3)
        self.assertEqual({r['id'] for r in found},{2,6})
        self.assertTrue(all(r['branch'] for r in found))
        pd.testing.assert_frame_equal(df,original)

    def test_candidate_distance_and_gap_parameters_are_effective(self):
        df=pd.DataFrame([dict(frame=f,track_id=tid,x=x,y=0,w=10,h=10,**{'class':'bee'})
            for tid,frames,x in ((1,range(1,4),0),(2,range(9,12),20)) for f in frames])
        self.assertFalse(find_candidates(df,{1},start_frame=3,direction='forward',max_gap=4,distance=2))
        self.assertFalse(find_candidates(df,{1},start_frame=3,direction='forward',max_gap=8,distance=.4))
        found=find_candidates(df,{1},start_frame=3,direction='forward',max_gap=8,distance=2)
        self.assertEqual([r['id'] for r in found],[2]);self.assertAlmostEqual(found[0]['distance'],2**.5)
        df[['w','h']]=1000
        self.assertEqual([r['id'] for r in find_candidates(df,{1},start_frame=3,direction='forward',max_gap=8)],[2])

    def test_candidates_stop_at_first_branch_after_unique_prefix_in_both_directions(self):
        df=pd.DataFrame([dict(frame=f,track_id=tid,x=x,y=0,w=10,h=10,**{'class':'bee'})
            for tid,start,end,x in ((1,1,3,0),(2,4,6,1),(3,7,10,2),(4,7,10,3),(5,11,15,3))
            for f in range(start,end+1)])
        found=find_candidates(df,{1},start_frame=3,direction='forward')
        self.assertEqual({r['id'] for r in found},{2,3,4})
        self.assertEqual({r['id'] for r in found if not r['branch']},{2})
        self.assertEqual({r['id'] for r in find_candidates(df,{3},start_frame=10,direction='forward')},{5})
        backward=find_candidates(df,{5},start_frame=11,direction='backward')
        self.assertEqual({r['id'] for r in backward},{3,4})
        self.assertTrue(all(r['branch'] for r in backward))

    def test_candidate_search_is_rooted_at_current_fragment_and_runs_one_direction(self):
        df=pd.DataFrame([dict(frame=f,track_id=tid,x=x,y=0,w=10,h=10,**{'class':'bee'})
            for tid,start,end,x in ((1,1,5,0),(2,6,10,1),(1,100,105,300),
                                    (3,106,110,301),(4,94,99,299)) for f in range(start,end+1)])
        forward=find_candidates(df,{1},start_frame=3,direction='forward')
        self.assertEqual({row['id'] for row in forward},{2})
        backward=find_candidates(df,{1},start_frame=102,direction='backward')
        self.assertEqual({row['id'] for row in backward},{4})
        self.assertFalse(find_candidates(df,{1},start_frame=50,direction='forward'))
        with self.assertRaises(ValueError):find_candidates(df,{1},start_frame=3,direction='both')

    def test_candidate_search_can_continue_through_a_nearby_gap_in_the_same_id(self):
        df=pd.DataFrame([dict(frame=f,track_id=tid,x=0,y=0,w=10,h=10,**{'class':'bee'})
            for tid,frames in ((1,[1,2,3,6,7]),(2,[8,9]),(3,[2])) for f in frames])
        found=find_candidates(df,{1},start_frame=2,direction='forward',overlap=0)
        self.assertEqual({row['id'] for row in found},{2})
        df=df[df.frame.le(3) | df.track_id.eq(2)].copy()
        self.assertEqual({row['id'] for row in find_candidates(df,{1},start_frame=8,direction='forward')},{2})

    def test_overlap_intervals_split_at_id_changes_and_count_only_needed_choices(self):
        intervals=merge_overlap_intervals({9:{1,2,3,4},1:{2,3,4,8},2:{3,4,8}})
        self.assertEqual(intervals,[(2,2,(1,9)),(3,4,(1,2,9)),(8,8,(1,2))])
        self.assertEqual(sum(len(ids)-1 for _,_,ids in intervals),4)

    def test_deleted_annotation_rows_are_not_proposed_or_used_as_anchors(self):
        df=tracks([(0,0),(40,0)],permutations={5:[2,1]})
        deleted=df[df._review_uid.eq('1-0')].assign(_review_uid='deleted',analysis_keep=0)
        df=pd.concat([df,deleted],ignore_index=True)
        plan=position_identity_plan(df,[1,2],[1,21],[(1,21)])
        self.assertEqual(plan['changed_frames'],[5])
        fragments=pd.DataFrame([dict(frame=f,track_id=tid,x=0,y=0,w=10,h=10,analysis_keep=keep,**{'class':'bee'})
            for tid,frames,keep in ((1,[1,2],1),(2,[3,4],0)) for f in frames])
        self.assertFalse(find_candidates(fragments,{1},start_frame=2,direction='forward'))

    def test_background_calculations_can_be_cancelled(self):
        df=tracks([(0,0),(40,0)])
        with self.assertRaises(InterruptedError):position_identity_plan(df,[1,2],[1,21],[(1,21)],lambda:True)
        with self.assertRaises(InterruptedError):find_candidates(df,{1},start_frame=1,direction='forward',cancelled=lambda:True)


if __name__ == '__main__':unittest.main()
