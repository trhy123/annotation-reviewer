"""Native read-only panel and review checks; run under the local Qt environment."""
import unittest
from unittest.mock import patch
import numpy as np
from PySide6.QtWidgets import QMessageBox
import test_geometry_audit as fixtures
from core.annotation_store import ResultStore
from core.scale_calibration import calibration_to_json_value, normalize_calibration, planar_calibration_matrix
from test_annotation_store import rows
from test_scale_output_axes import candidate, scale_inputs

class ScalePanelStateTests(unittest.TestCase):
    setUpClass=fixtures.GeometryGuiTests.__dict__['setUpClass']
    setUp=fixtures.GeometryGuiTests.setUp
    tearDown=fixtures.GeometryGuiTests.tearDown

    def test_saved_model_and_ratio_restore_after_cancel(self):
        w=self.window
        w.session.scale_calibration=23.645
        w.session.scale_px_per_cm=23.645
        w.show_calibration_page(w.scale_tab_widget)
        w.update_scale_status_labels()
        self.assertEqual(w.scale_model_combo.currentData(),'uniform')
        self.assertEqual(w.point_scale_edit.text(),'23.645')
        self.assertIn('2D complete',w.scale_need_label.text())
        self.assertIn('Abs ✓',w.scale_rank_label.text())
        self.assertEqual(w.scale_sigma_edit.text(),'')
        w.begin_scale_edit()
        w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData('homography'))
        w.cancel_scale_edit()
        self.assertEqual(w.scale_model_combo.currentData(),'uniform')
        self.assertFalse(w.scale_model_combo.isEnabled())
        self.assertFalse(hasattr(w,'scale_details_btn'))
        with patch.object(w,'solve_scale_review',side_effect=AssertionError('read-only review must not refit')):
            dialog=w.open_geometry_review()
            self.assertEqual(dialog.model.currentData(),'uniform')
            self.assertEqual(dialog.review_mode(), 'saved')
            dialog.reject()

    def test_legacy_bar_reference_shown_read_only(self):
        w=self.window
        w.session.total_frames=10
        w.session.scale_calibration=normalize_calibration(dict(type='uniform',geometry_engine_version='uniform-v2',
            mean=20.,lines=[dict(id='L1',points=[[10.,20.],[210.,20.]],length_cm=10.,reference_frame=1,placement_frame=3)]))
        w.show_calibration_page(w.scale_tab_widget)
        w.update_scale_status_labels()
        self.assertTrue(w.scale_bar_combo.isEnabled())
        w.scale_bar_combo.setCurrentIndex(w.scale_bar_combo.findData('L1'))
        w.select_scale_bar_from_panel(w.scale_bar_combo.currentIndex())
        w.scale_point_combo.setCurrentIndex(1)
        w.select_scale_point_from_panel(1)
        x,y,frame=w.scale_source_edits
        self.assertEqual(frame.text(),'1')
        self.assertEqual(w.scale_frame_caption.text(),'Ref:')
        self.assertTrue(all(field.isReadOnly() for field in (x,y,frame)))
        self.assertFalse(w.delete_scale_bar_btn.isEnabled())
        self.assertFalse(w.scale_enable_btn.isEnabled())
        self.assertFalse(w.scale_disable_btn.isEnabled())
        self.assertNotIn('raw_observations',w.session.scale_calibration['lines'][0])


    def test_legacy_axes_only_change_with_explicit_confirmation(self):
        w = self.window
        w.session.width = w.session.height = 600
        old = calibration_to_json_value(candidate(scale_inputs(38.)))
        old.pop('scale_editor')
        old['camera_geometry_fingerprint'] = w.scale_camera_fingerprint()
        w.session.scale_calibration = old
        w.show_calibration_page(w.scale_tab_widget)
        dialog = w.open_geometry_review()
        self.assertEqual(dialog.model.currentData(), 'restricted')
        self.assertEqual(dialog.review_mode(), 'saved')
        self.assertIn('Output axes: Along bar', dialog.diagnostics.toPlainText())
        self.assertIsNone(w.scale_area_combo.currentData())
        w.show_scale_details(edit=True)
        self.assertEqual(dialog.model.currentData(), 'restricted')
        self.assertTrue(dialog.advanced.isChecked())
        self.assertEqual(w.scale_draft_options['axes'], 1)
        dialog.reject()
        self.assertTrue(w.apply_scale_edit())
        self.assertEqual(w.session.scale_calibration, old)
        w.begin_scale_edit()
        w.set_scale_option('axes', 0)
        w.scale_draft.request_now()
        fixtures.wait_for_scale_result(w)
        self.assertEqual(w.scale_draft.result.calibration['plane_axes']['reference_frame'], 1)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.No):
            self.assertFalse(w.apply_scale_edit())
        self.assertEqual(w.session.scale_calibration, old)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes) as confirm:
            self.assertTrue(w.apply_scale_edit())
        self.assertTrue(any(args.args[1] == 'Change Scale axes?' for args in confirm.call_args_list))
        changed = w.session.scale_calibration
        self.assertFalse(np.allclose(planar_calibration_matrix(changed), planar_calibration_matrix(old)))
        self.assertTrue(w._undo_once())
        self.assertEqual(w.session.scale_calibration, old)
        self.assertTrue(w._redo_once())
        self.assertEqual(w.session.scale_calibration, changed)
        w.begin_scale_edit()
        self.assertEqual(w.scale_draft_options['axes'], 0)
        w.cancel_scale_edit()

    def test_condition_confirmation_cannot_apply_after_the_draft_changes(self):
        w = self.window
        w.session.width = w.session.height = 600
        w.begin_scale_edit()
        w.scale_pending_bars = list(scale_inputs(30.).lines)
        w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData('local_field'))
        w.scale_evidence_changed()
        w.scale_draft.request_now()
        fixtures.wait_for_scale_result(w)
        self.assertEqual(w.scale_draft.result.state, 'conditional')

        def new_evidence(*_args):
            w.set_scale_option('click_sigma_px', 8.)
            return QMessageBox.StandardButton.Yes

        with patch.object(QMessageBox, 'question', side_effect=new_evidence):
            self.assertFalse(w.apply_scale_edit())
        self.assertIsNone(w.session.scale_calibration)
        self.assertEqual(w.scale_draft_options['click_sigma_px'], 8.)
        w.cancel_scale_edit()


    def test_saved_review_cannot_apply_a_confirmed_candidate_to_a_new_document(self):
        w = self.window
        w.session.width = w.session.height = 600
        old = calibration_to_json_value(candidate(scale_inputs(30.)))
        old['camera_geometry_fingerprint'] = w.scale_camera_fingerprint()
        w.session.scale_calibration = old
        w.show_calibration_page(w.scale_tab_widget)
        dialog = w.open_geometry_review('local_field')
        self.assertFalse(w.scale_edit_active)
        self.assertTrue(dialog.confirm_button.isEnabled(), dialog.diagnostics.toPlainText())

        new_project = self.project_folder / 'other-project.sqlite'
        with ResultStore(new_project) as store:
            store.save(rows(), metadata_values={'info_video': {'size': [600, 600], 'total_frames': 10, 'fps': 25}})

        def switched_project(*_args):
            w.load_annotation(new_project, metadata_override={}, auto_open_video=False)
            return QMessageBox.StandardButton.Yes

        with (patch.object(QMessageBox, 'question', side_effect=switched_project) as confirm,
              patch.object(w, 'commit_geometry_selection') as commit):
            self.assertFalse(dialog.apply_choice())
        confirm.assert_called_once()
        commit.assert_not_called()
        self.assertEqual(w.session.annotation_path, new_project)
        self.assertIsNone(w.session.scale_calibration)
