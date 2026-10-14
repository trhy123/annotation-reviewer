import unittest
from unittest.mock import patch

import pandas as pd

import test_edit_interaction_followup as fixtures


class EndpointControlsTests(unittest.TestCase):
    setUpClass = fixtures.EditInteractionFollowupTests.__dict__['setUpClass']
    setUp = fixtures.EditInteractionFollowupTests.setUp

    def endpoint(self, page, which, **values):
        w = self.w
        fields = w.anchor_field_edits if page == 'interpolate' else w.swap_field_edits
        for key, value in values.items():
            fields[which][key].setText(str(value))
        buttons = w.anchor_jump_buttons if page == 'interpolate' else w.swap_jump_buttons
        buttons[which].click()

    def test_interpolation_clear_preserves_other_page_scope_and_annotations(self):
        w = self.w
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.interpolate_tab_widget)
        for which in ('a', 'b'):
            w.write_interpolation_anchor_fields(which, dict(frame=3, track_id=1, x=30, y=20, w=5, h=5))
        w.anchor_a = w.anchor_b = dict(frame=3, track_id=1)
        w.swap_field_edits['begin']['frame'].setText('9')
        w.id_edit.setText('2')
        w.range_edit.setText('7-12')
        scope = (w.id_edit.text(), w.range_edit.text(), w.all_frames_check.isChecked())
        before = w.session.working_df.copy(deep=True)
        self.assertTrue(w.slider.interpolation_anchors)
        grid = w.interpolate_tab_widget.layout()
        self.assertEqual(grid.getItemPosition(grid.indexOf(w.clear_interpolate_btn)), (2, 0, 1, 1))
        with patch.object(w, 'update_slider_marks', wraps=w.update_slider_marks) as redraw:
            w.clear_interpolate_btn.click()
        redraw.assert_called_once()
        self.assertIsNone(w.anchor_a)
        self.assertIsNone(w.anchor_b)
        for fields in w.anchor_field_edits.values():
            for edit in fields.values():
                self.assertEqual((edit.text(), edit.toolTip()), ('', ''))
        self.assertEqual(w.slider.interpolation_anchors, [])
        self.assertEqual(w.swap_field_edits['begin']['frame'].text(), '9')
        self.assertEqual(scope, (w.id_edit.text(), w.range_edit.text(), w.all_frames_check.isChecked()))
        pd.testing.assert_frame_equal(before, w.session.working_df)
        self.assertEqual(w.session.commands, [])

    def test_swap_clear_preserves_interpolation_and_removes_timeline_endpoints(self):
        w = self.w
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.swap_tab_widget)
        w.anchor_field_edits['a']['frame'].setText('4')
        for fields in w.swap_field_edits.values():
            for key, value in dict(frame='3', a='1', b='2').items():
                fields[key].setText(value)
        w.swap_a = w.swap_b = dict(frame=3, id_a=1, id_b=2)
        self.assertTrue(w.slider.swap_anchors)
        grid = w.swap_tab_widget.layout()
        self.assertEqual(grid.getItemPosition(grid.indexOf(w.clear_swap_btn)), (0, 0, 1, 1))
        w.clear_swap_btn.click()
        self.assertIsNone(w.swap_a)
        self.assertIsNone(w.swap_b)
        self.assertTrue(all(edit.text() == edit.toolTip() == '' for fields in w.swap_field_edits.values() for edit in fields.values()))
        self.assertEqual(w.slider.swap_anchors, [])
        self.assertEqual(w.anchor_field_edits['a']['frame'].text(), '4')
        self.assertEqual(w.session.commands, [])

    def test_endpoint_labels_retain_flat_appearance_and_explain_navigation(self):
        for button in (*self.w.anchor_jump_buttons.values(), *self.w.swap_jump_buttons.values()):
            self.assertTrue(button.isFlat())
            self.assertIn('border: none', button.styleSheet())
            self.assertIn('Seek', button.toolTip())

    def test_endpoint_selects_existing_id_and_seeks_exact_frame_in_gap(self):
        w = self.w
        # ID 2 exists only in frames 1-10. Frame 40 must remain the seek target.
        self.endpoint('interpolate', 'b', frame=40, id='002')
        self.assertEqual(w.current_frame, 40)
        self.assertEqual(w.selected_track_ids, {2})
        self.assertEqual(w.active_track_id, 2)
        self.assertIsNone(w.active_uid)
        self.assertEqual(w.selected_uids, set())
        self.assertEqual([entry.frame for entry in w.browse_history.positions.entries], [5, 40])
        self.assertEqual(len(w.browse_history.selections.entries), 2)
        self.assertEqual(w.session.commands, [])

    def test_frame_only_seeks_without_changing_selection(self):
        self.endpoint('interpolate', 'a', frame=8)
        self.assertEqual(self.w.current_frame, 8)
        self.assertEqual(self.w.selected_track_ids, {1})

    def test_existing_id_only_selects_without_seeking(self):
        with patch.object(self.w, 'seek_frame') as seek:
            self.endpoint('interpolate', 'a', id=2)
        seek.assert_not_called()
        self.assertEqual(self.w.current_frame, 5)
        self.assertEqual(self.w.selected_track_ids, {2})
        self.assertEqual(self.w.selected_uids, {str(row._review_uid) for _, row in self.w.session.frame_rows(5).iterrows() if row.track_id == 2})

    def test_invalid_fields_are_skipped_independently_without_warning(self):
        w = self.w
        with patch('ui.operations.interpolate.QMessageBox.warning') as warning, patch.object(w, 'seek_frame') as seek:
            for frame in ('', 'invalid', '4.5', '0', '-1', '101'):
                self.endpoint('interpolate', 'a', frame=frame, id=2)
                self.assertEqual(w.selected_track_ids, {2})
            seek.assert_not_called()
            for identity in ('', 'no such track', '999', '2.5'):
                self.endpoint('interpolate', 'a', frame=8, id=identity)
                self.assertEqual(w.selected_track_ids, {2})
            self.assertEqual(seek.call_count, 4)
            warning.assert_not_called()

    def test_swap_selects_available_ids_and_active_id_from_the_requested_row(self):
        w = self.w
        self.endpoint('swap', 'begin', frame=8, a=2, b=1)
        self.assertEqual((w.current_frame, w.selected_track_ids, w.active_track_id), (8, {1, 2}, 2))
        self.assertEqual(len(w.selected_uids), 2)
        self.endpoint('swap', 'end', frame=3, a=999, b=1)
        self.assertEqual((w.current_frame, w.selected_track_ids, w.active_track_id), (3, {1}, 1))
        self.assertEqual(w.session.commands, [])

    def test_manual_trajectory_identity_is_selected_without_copying_annotations(self):
        w = self.w
        manual = pd.DataFrame([dict(manual_track_name='manual-bee', manual_frame_aligned=frame,
                                   point_order=frame, x=20., y=20., **{'class': 'bee'}) for frame in (2, 8)])
        with patch.object(w, 'manual_track_rows', return_value=manual):
            self.endpoint('interpolate', 'a', frame=8, id='manual-bee')
        self.assertEqual(w.current_frame, 8)
        self.assertEqual(w.selected_track_ids, set())
        self.assertEqual(w.selected_manual_keys, {('manual-bee', 2, 2), ('manual-bee', 8, 8)})
        self.assertEqual(w.active_manual_track_name, 'manual-bee')
        self.assertEqual(w.active_manual_frame, 8)
        self.assertEqual(w.session.commands, [])


if __name__ == '__main__':
    unittest.main()
