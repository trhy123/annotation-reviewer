import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from core.annotation_store import ResultStore
from core.reviewer_core import EditCommand, V5AnnotationSession, contiguous_ranges
from ui.selection import SelectionMixin
from ui.timeline import TimelineMixin


class TextField:
    def __init__(self):
        self.value = ''
        self.setText = Mock(side_effect=lambda text: setattr(self, 'value', text))
        self.blockSignals = Mock()

    def text(self):
        return self.value


class SelectionHarness(SelectionMixin, TimelineMixin):
    def __init__(self, session):
        self.session = session
        self.selected_track_ids = {1}
        self.current_frame = 2
        self.match_bind_ids_edit = TextField()
        self.match_bind_range_edit = TextField()
        self._match_selection_sync_guard = False
        self._match_binding_field_context = None
        self._match_binding_pair_locked = False
        self._binding_table_selection_active = False
        self.update_match_binding_action_state = Mock()
        self.selected_manual_keys = set()
        self.manual_rows = pd.DataFrame(columns=['manual_track_name', 'manual_frame_aligned'])
        self.merge_target = '1'
        self.merge_source = '2'
        self.merge_target_edit = SimpleNamespace(text=lambda: self.merge_target)
        self.merge_source_edit = SimpleNamespace(text=lambda: self.merge_source)
        self.slider = SimpleNamespace(set_marks=Mock())
        self.camera_tab_widget = object()
        self.command_mode_tabs = SimpleNamespace(currentWidget=lambda: self.camera_tab_widget)
        self.camera_motion_keyframes = {1: {}}
        self.binding_slider_ranges = Mock(return_value=[])
        self.binding_review_slider_ranges = Mock(return_value=[])
        self.update_tracking_timeline = Mock()
        self.events = []
        self.id_active = True
        self.match_active = True

    def id_rgb(self, tid):
        return (int(tid)*30,100,180)

    def manual_track_rows(self, track_name=None):
        rows = self.manual_rows
        return rows.copy() if track_name is None else rows[rows.manual_track_name.eq(track_name)].copy()

    def format_id_set(self, ids):
        return ', '.join(str(value) for value in sorted(ids))

    def parse_id_text(self, text):
        return {int(value) for value in text.split(',') if value.strip()}

    def match_page_active(self):
        return self.match_active

    def id_edit_page_active(self):
        return self.id_active

    def camera_keyframe_marks_visible(self):
        return True

    def info_events_page_active(self):
        return True

    def normalized_info_events(self):
        return self.events

    def local_box_selection_scope(self):
        return None

    def event_type_map(self):
        return {}


class SelectionRangeCacheTests(unittest.TestCase):
    def test_yellow_coverage_preserves_overlap_counts_and_reuses_cached_result(self):
        ui=self.ui;ui.selected_track_ids={1,2}
        expected=[(1,1,1),(2,3,2),(4,4,1),(8,8,1)]
        self.assertEqual(ui.selected_timeline_coverage(),expected)
        with patch.object(self.session,'track_frames',side_effect=AssertionError('repeat query')):
            for _ in range(5):self.assertEqual(ui.selected_timeline_coverage(),expected)
        ui.selected_track_ids={2};self.assertEqual(ui.selected_timeline_coverage(),[])
        ui.selected_track_ids={1,2};self.assertEqual(ui.selected_timeline_coverage(),expected)
        ui.selected_track_ids=set(range(1,27));self.assertEqual(ui.selected_timeline_coverage(),expected)
        ui.selected_track_ids={1,2};ui.selected_manual_keys={('manual',2,0)}
        ui.manual_rows=pd.DataFrame(dict(manual_track_name=['manual']*3,manual_frame_aligned=[2,3,6]))
        self.assertEqual(ui.selected_timeline_coverage(),[(1,1,1),(2,3,3),(4,4,1),(6,6,1),(8,8,1)])
        rows=self.session.working_df
        scope=dict(uids=set(rows.loc[rows.frame.eq(2)|(rows.frame.eq(3)&rows.track_id.eq(2)),'_review_uid']))
        with patch.object(ui,'local_box_selection_scope',return_value=scope):
            self.assertEqual(ui.selected_timeline_coverage(),[(2,2,2),(3,3,1)])
            with patch('ui.timeline.bool_keep_mask',side_effect=AssertionError('repeat scoped query')):
                self.assertEqual(ui.selected_timeline_coverage(),[(2,2,2),(3,3,1)])
        self.assertEqual(ui.coverage_ranges({1:8,2:7,3:9}),[(1,3,7)])

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name)/'selection.sqlite'
        rows = [dict(frame=frame, track_id=track, **{'class': 'bee'}, detected=1,
                     confidence=95, x=frame, y=10, w=5, h=5, _review_uid=f'{track}:{frame}')
                for track, frames in ((1, (1, 2, 3, 8)), (2, (2, 3, 4))) for frame in frames]
        with ResultStore(self.path) as store:
            store.save(pd.DataFrame(rows))
        self.session = V5AnnotationSession()
        self.session.load_annotation(self.path)
        self.ui = SelectionHarness(self.session)

    def test_unchanged_selection_reuses_queries_and_contiguous_ranges(self):
        self.ui.selected_track_ids = {1, 2}
        with patch.object(self.session, 'track_frames', wraps=self.session.track_frames) as query, \
                patch('ui.timeline.contiguous_ranges', wraps=contiguous_ranges) as ranges:
            self.assertEqual(self.ui.current_selected_ranges(), [(1, 4), (8, 8)])
            self.assertEqual(self.ui.selected_entity_frame_intersection(), {2, 3})
            counts = query.call_count, ranges.call_count
            for _ in range(20):
                self.assertEqual(self.ui.current_selected_ranges(), [(1, 4), (8, 8)])
                self.assertEqual(self.ui.selected_entity_frame_intersection(), {2, 3})
            self.assertEqual((query.call_count, ranges.call_count), counts)

    def test_selection_changes_and_caller_mutation_do_not_reuse_stale_results(self):
        ranges = self.ui.current_selected_ranges()
        ranges.clear()
        intersection = self.ui.selected_entity_frame_intersection()
        intersection.clear()
        self.assertEqual(self.ui.current_selected_ranges(), [(1, 3), (8, 8)])
        self.assertEqual(self.ui.selected_entity_frame_intersection(), {1, 2, 3, 8})
        self.ui.selected_track_ids.clear()
        self.ui.selected_track_ids.add(2)
        self.assertEqual(self.ui.current_selected_ranges(), [(2, 4)])
        self.assertEqual(self.ui.selected_entity_frame_intersection(), {2, 3, 4})

    def test_delete_undo_and_redo_invalidate_all_frame_aggregates(self):
        self.ui.selected_track_ids = {1, 2}
        self.ui.current_selected_ranges()
        self.ui.selected_entity_frame_intersection()
        self.ui.ranges_for_track_id(1)
        self.ui.overlap_ranges_for_ids(1, 2)
        self.ui._merge_slider_ranges(1, [2])
        self.session.add_command(EditCommand('delete', dict(track_id=1, ranges=[(2, 2)])))
        for intersection, ranges, action in (
                ({3}, [(1, 1), (3, 3), (8, 8)], self.session.undo),
                ({2, 3}, [(1, 3), (8, 8)], self.session.redo),
                ({3}, [(1, 1), (3, 3), (8, 8)], lambda: None)):
            self.assertEqual(self.ui.selected_entity_frame_intersection(), intersection)
            self.assertEqual(self.ui.ranges_for_track_id(1), ranges)
            self.assertEqual(self.ui.overlap_ranges_for_ids(1, 2), [(min(intersection), max(intersection))])
            self.assertEqual(self.ui._merge_slider_ranges(1, [2])[0], ranges)
            action()
        self.session.add_command(EditCommand('delete', dict(track_id=1, ranges=[(8, 8)])))
        self.assertEqual(self.ui.current_selected_ranges(), [(1, 4)])
        self.assertEqual(self.ui.selected_selection_frames(), [1, 2, 3, 4])
        self.session.undo()
        self.assertEqual(self.ui.current_selected_ranges(), [(1, 4), (8, 8)])
        self.session.redo()
        self.assertEqual(self.ui.current_selected_ranges(), [(1, 4)])

    def test_index_rebuild_reconciles_frames_without_replacing_dataframe(self):
        self.ui.current_selected_ranges()
        self.ui.ranges_for_track_id(1)
        before = id(self.session.working_df)
        self.session.working_df.loc[self.session.working_df.frame.eq(8), 'frame'] = 12
        self.session.rebuild_indexes()
        self.assertEqual(id(self.session.working_df), before)
        self.assertEqual(self.ui.current_selected_ranges(), [(1, 3), (12, 12)])
        self.assertEqual(self.ui.ranges_for_track_id(1), [(1, 3), (12, 12)])

    def test_kept_selection_and_unfiltered_match_frames_remain_distinct(self):
        self.session.working_df.loc[self.session.working_df.frame.eq(8), 'analysis_keep'] = 0
        self.session.rebuild_indexes()
        self.assertEqual(self.ui.current_selected_ranges(), [(1, 3)])
        self.assertEqual(self.ui.match_comparison_slider_ranges(), ([(1, 3), (8, 8)], [], []))
        self.assertEqual(self.ui.selected_entity_frame_intersection(), {1, 2, 3, 8})

    def test_manual_alignment_and_selection_are_read_again_without_session_revision(self):
        self.ui.selected_manual_keys = {('manual', 2, 0)}
        self.ui.manual_rows = pd.DataFrame(dict(manual_track_name=['manual']*3, manual_frame_aligned=[2, 3, 6]))
        self.assertEqual(self.ui.selected_entity_frame_intersection(), {2, 3})
        self.assertEqual(self.ui.current_selected_ranges(), [(1, 3), (6, 6), (8, 8)])
        revision = self.session.navigation_revision
        self.ui.manual_rows.loc[:, 'manual_frame_aligned'] += 1
        self.assertEqual(self.session.navigation_revision, revision)
        self.assertEqual(self.ui.selected_entity_frame_intersection(), {3})
        self.assertEqual(self.ui.current_selected_ranges(), [(1, 4), (7, 8)])
        self.ui.selected_track_ids.clear()
        self.assertEqual(self.ui.selected_entity_frame_intersection(), {3, 4, 7})

    def test_merge_fields_change_even_with_the_same_number_of_source_ids(self):
        self.assertEqual(self.ui._merge_slider_ranges(1, [2]), ([(1, 3), (8, 8)], [(2, 4)], [(2, 3)]))
        self.assertEqual(self.ui._merge_slider_ranges(1, [1]), ([(1, 3), (8, 8)], [], []))
        self.assertEqual(self.ui._merge_slider_ranges(2, [1]), ([(2, 4)], [(1, 3), (8, 8)], [(2, 3)]))
        self.assertEqual(self.ui._merge_slider_ranges(None, [1]), ([], [(1, 3), (8, 8)], []))

    def test_match_range_text_reuses_frames_but_restores_changed_field_content(self):
        self.ui.selected_track_ids = {1, 2}
        with patch('ui.selection.contiguous_ranges', wraps=contiguous_ranges) as ranges:
            self.ui.update_match_binding_fields_from_selection()
            self.assertEqual(self.ui.match_bind_range_edit.text(), '2-3')
            self.ui.update_match_binding_fields_from_selection()
            self.assertEqual(ranges.call_count, 1)
            self.assertEqual(self.ui.match_bind_range_edit.setText.call_count, 1)
            self.assertEqual(self.ui.update_match_binding_action_state.call_count, 2)
            self.ui.match_bind_range_edit.value = '8'
            self.ui.update_match_binding_fields_from_selection()
            self.assertEqual(self.ui.match_bind_range_edit.text(), '2-3')
            self.assertEqual(ranges.call_count, 1)
            self.assertEqual(self.ui.match_bind_range_edit.setText.call_count, 2)
            self.ui.selected_manual_keys = {('manual', 2, 0)}
            self.ui.manual_rows = pd.DataFrame(dict(manual_track_name=['manual'], manual_frame_aligned=[2]))
            self.ui.update_match_binding_fields_from_selection()
            self.assertEqual(self.ui.match_bind_range_edit.text(), '2')
            self.ui.manual_rows.loc[:, 'manual_frame_aligned'] = 3
            self.ui.update_match_binding_fields_from_selection()
            self.assertEqual(self.ui.match_bind_range_edit.text(), '3')
            self.assertEqual(ranges.call_count, 3)

    def test_binding_context_uses_exact_live_frames_and_keeps_action_updates(self):
        context = dict(auto_ids={2}, manual_names={'manual'}, frames={1, 8})
        self.ui._match_binding_field_context = context
        with patch('ui.selection.contiguous_ranges', wraps=contiguous_ranges) as ranges:
            self.ui.update_match_binding_fields_from_selection()
            self.assertEqual(self.ui.match_bind_ids_edit.text(), '2, manual')
            self.assertEqual(self.ui.match_bind_range_edit.text(), '1, 8')
            self.ui.selected_track_ids = {1, 2}
            self.ui.update_match_binding_fields_from_selection()
            self.assertEqual(self.ui.match_bind_range_edit.text(), '1, 8')
            self.assertEqual(ranges.call_count, 1)
            self.assertEqual(self.ui.match_bind_range_edit.setText.call_count, 1)
            self.assertEqual(self.ui.update_match_binding_action_state.call_count, 2)
            context['frames'] = {2, 3}
            self.ui.update_match_binding_fields_from_selection()
            self.assertEqual(self.ui.match_bind_range_edit.text(), '2-3')
            self.ui.set_match_binding_fields_exact({1}, set(), set())
            self.assertEqual(self.ui.match_bind_ids_edit.text(), '1')
            self.assertEqual(self.ui.match_bind_range_edit.text(), '')
            self.assertEqual(self.ui.update_match_binding_action_state.call_count, 4)

    def test_class_selection_summarizes_ids_without_rescanning_each_frame_or_range(self):
        self.session.working_df.loc[self.session.working_df.frame.eq(8), 'class'] = 'hornet'
        self.session.rebuild_indexes()
        with patch.object(self.session, '_index_for_frames', wraps=self.session._index_for_frames) as index:
            self.assertEqual(self.ui.class_combo_value_for_selection(), 'multiple')
            self.assertEqual(self.ui.class_combo_value_for_selection(), 'multiple')
            self.assertEqual(index.call_count, 0)
            self.ui.current_frame = 8
            self.assertEqual(self.ui.class_combo_value_for_selection(), 'multiple')
            self.assertEqual(index.call_count, 0)
        self.ui.range_edit = object()
        self.ui.current_ranges_quiet = Mock(return_value=[(1, 8)])
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'multiple')
        self.ui.current_ranges_quiet.return_value = [(1, 3)]
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'multiple')
        self.ui.selected_track_ids.clear()
        self.ui.selected_track_ids.add(2)
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'bee')
        self.ui.current_ranges_quiet.return_value = [(8, 8)]
        self.assertEqual(self.ui.class_combo_value_for_selection('hornet'), 'bee')
        self.ui.selected_track_ids = {999}
        self.assertEqual(self.ui.class_combo_value_for_selection('hornet'), 'hornet')
        self.assertEqual(self.ui.class_combo_value_for_selection('bee'), 'bee')

    def test_class_selection_edit_undo_and_manual_class_invalidate(self):
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'bee')
        self.session.add_command(EditCommand('class', dict(track_id=1, ranges=[(1, 8)], **{'class': 'hornet'})))
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'hornet')
        self.session.undo()
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'bee')
        self.session.redo()
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'hornet')
        self.ui.selected_manual_keys = {('manual', 2, 0)}
        self.ui.manual_rows = pd.DataFrame(dict(manual_track_name=['manual'], manual_frame_aligned=[2], **{'class': ['hornet']}))
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'hornet')
        self.ui.manual_rows.loc[:, 'class'] = 'bee'
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'multiple')

    def test_class_selection_does_not_alias_fractional_identity_values(self):
        extra = self.session.working_df.iloc[:2].copy()
        extra.loc[:, 'class'] = 'hornet'
        extra['frame'] = [2.1, 2]
        extra['track_id'] = [2.1, 1.1]
        self.session.working_df = pd.concat([self.session.working_df, extra], ignore_index=True)
        self.session.rebuild_indexes()
        self.assertEqual(self.ui.class_combo_value_for_selection(), 'bee')

    def test_reloading_the_same_session_invalidates_selection_ranges(self):
        self.ui.current_selected_ranges()
        self.ui._merge_slider_ranges(1, [2])
        with ResultStore(self.path) as store:
            rows = self.session.working_df.copy()
            rows.loc[rows.track_id.eq(1), 'frame'] += 20
            store.save(rows)
        self.session.load_annotation(self.path)
        self.assertEqual(self.ui.current_selected_ranges(), [(21, 23), (28, 28)])
        self.assertEqual(self.ui._merge_slider_ranges(1, [2])[2], [])

    def test_event_priority_draws_smaller_numbers_above_larger_numbers(self):
        self.ui.event_type_map=lambda:{
            'high':dict(enabled=True,color='#FF0000',band=1,priority=1),
            'low':dict(enabled=True,color='#00FF00',band=1,priority=9)}
        self.ui.events=[dict(start=2,end=3,type=key) for key in ('high','low')]
        self.ui.update_slider_marks()
        self.assertEqual(list(self.ui.slider.event_styles),['low','high'])

    def test_update_marks_keeps_live_binding_events_camera_and_tracking_updates(self):
        self.ui.update_slider_marks()
        with patch.object(self.session, 'track_frames', wraps=self.session.track_frames) as query:
            self.ui.binding_slider_ranges.return_value = [(2, 3, (1, 2, 3), '1')]
            self.ui.binding_review_slider_ranges.return_value = [(8, 8, (4, 5, 6))]
            self.ui.camera_motion_keyframes[8] = {}
            self.ui.events = [dict(start=4, end=6, type='capture')]
            self.ui.update_slider_marks()
            query.assert_not_called()
        values = self.ui.slider.set_marks.call_args.kwargs
        self.assertEqual(values['binding_ranges'], [(2, 3, (1, 2, 3), '1')])
        self.assertEqual(values['review_ranges'], [(8, 8, (4, 5, 6))])
        self.assertEqual(values['camera_keyframes'], [1, 8])
        self.assertEqual(values['event_ranges'], [(4, 6, 'capture')])
        self.assertEqual(self.ui.update_tracking_timeline.call_count, 2)
        self.ui.id_active = self.ui.match_active = False
        self.ui.update_slider_marks()
        values = self.ui.slider.set_marks.call_args.kwargs
        self.assertEqual(values['target_ranges'], [])
        self.assertEqual(values['source_ranges'], [])
        self.assertEqual(values['match_auto_ranges'], [])


if __name__ == '__main__':
    unittest.main()
