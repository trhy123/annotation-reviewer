"""Native review workflow regression; run with Qt and the normal Reviewer environment."""
import unittest
from unittest.mock import patch

import test_scale_source_binding_and_review_gui as fixtures


class UnifiedScaleReviewTests(unittest.TestCase):
    setUpClass = fixtures.ReviewGuiTests.__dict__['setUpClass']
    setUp = fixtures.ReviewGuiTests.setUp
    tearDown = fixtures.ReviewGuiTests.tearDown

    def make_draft(self):
        w = self.window
        w.session.width, w.session.height = 600, 500
        w.command_mode_tabs.setCurrentWidget(w.edit_tab_widget)
        w.edit_tabs.setCurrentWidget(w.scale_tab_widget)
        w.begin_scale_edit()
        w.scale_pending_bars = [dict(id='L1', role='metric_ruler', reference_frame=1,
            points=[[50.,50.],[250.,50.]], lengths_cm=[dict(segment=0,cm=10.)]),
            dict(id='L2', role='direction_only', reference_frame=1, points=[[50.,50.],[50.,250.]])]
        w.scale_pending_constraints = [dict(type='angle',line_a='L1',line_b='L2',dir_a=1,dir_b=1,deg=90.)]
        return w

    def test_model_selection_survives_review_reopen_and_edit(self):
        from PySide6.QtTest import QTest
        w = self.make_draft()
        w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData('uniform'))
        dialog = w.open_geometry_review()
        self.assertEqual(dialog.model.currentData(),'uniform')
        dialog.select_model('homography')
        self.assertEqual(w.scale_model_combo.currentData(),'homography')
        self.assertIs(w.open_geometry_review(),dialog)
        self.assertEqual(dialog.model.currentData(),'homography')
        w.scale_model_combo.setCurrentIndex(w.scale_model_combo.findData('uniform'))
        self.assertEqual(dialog.model.currentData(),'uniform')
        # A changed length triggers a fresh candidate while the SAME dialog stays open.
        w.scale_pending_bars[0]['lengths_cm'][0]['cm']=12.
        w.refresh_scale_bar_overlay()
        self.assertFalse(dialog.confirm_button.isEnabled())
        # Refreshes from playing/painting must not postpone the debounce forever.
        for _ in range(12):
            QTest.qWait(50)
            w.refresh_scale_bar_overlay()
        self.assertIs(w._geometry_review_dialog,dialog)
        self.assertEqual(dialog.model.currentData(),'uniform')
        self.assertEqual(dialog.signature,dialog.evidence_key())
        self.assertTrue(dialog.confirm_button.isEnabled(),dialog.diagnostics.toPlainText())
        dialog.reject()

    def test_delete_whole_bar_removes_dependent_angles_and_keeps_ids(self):
        w = self.make_draft()
        original = w.session.scale_calibration
        w.scale_pending_bars.append(dict(id='L3',role='direction_only',reference_frame=1,
                                          points=[[100.,100.],[100.,300.]]))
        w._excluded_scale_ids.add('L2')
        w.scale_selected_lines=[1]
        w.refresh_scale_bar_overlay()
        self.assertTrue(w.delete_scale_bar_btn.isEnabled())
        w.delete_scale_bar_btn.click()
        self.assertEqual([line['id'] for line in w.scale_pending_bars],['L1','L3'])
        self.assertEqual(w.scale_pending_constraints,[])
        self.assertNotIn('L2',w._excluded_scale_ids)
        self.assertEqual(w.next_scale_line_id(),'L4')
        self.assertEqual(w.session.scale_calibration,original)
        self.assertEqual({b['review_label'] for b in w.canvas.scale_bar_overlay},{'L1','L3'})
        w.cancel_scale_edit()

    def test_saved_model_preselected_when_editing(self):
        w=self.window
        w.session.scale_calibration=20.
        w.session.scale_px_per_cm=20.
        w.begin_scale_edit()
        self.assertEqual(w.scale_model_combo.currentData(),'uniform')
        w.cancel_scale_edit()

    def test_delete_last_requires_explicit_removal(self):
        from PySide6.QtWidgets import QMessageBox
        from core.scale_calibration import derive_calibration
        w=self.window
        w.session.width,w.session.height=600,500
        w.session.scale_calibration=derive_calibration([dict(id='L1',points=[[10.,10.],[210.,10.]],length_cm=10.)])
        w.begin_scale_edit()
        w.scale_selected_lines=[0]
        self.assertTrue(w.scale_delete_selected_lines())
        self.assertIsNone(w.scale_pending_calibration())
        with patch('ui.operations.scale.QMessageBox.question',return_value=QMessageBox.StandardButton.No):
            self.assertFalse(w.apply_scale_edit())
        self.assertIsNotNone(w.session.scale_calibration)
        w.cancel_scale_edit()
