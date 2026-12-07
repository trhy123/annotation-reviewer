from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QSettings
from PySide6.QtWidgets import QApplication, QTableWidget

from matching.manual_binding_model import BindingAuditIssue
from ui.window import MainWindow


class FinalizeAuditUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'settings.ini'
        settings = QSettings(str(path), QSettings.Format.IniFormat)
        settings.setValue('recovery/enabled', '0')
        settings.sync()
        with patch('ui.window.SETTINGS_INI_PATH', path), patch('app.config.SETTINGS_INI_PATH', path):
            self.window = MainWindow()

    def tearDown(self) -> None:
        dialog = getattr(self.window, "_binding_audit_dialog", None)
        if dialog is not None:
            dialog.close()
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_audit_window_uses_the_precomputed_issue_list(self) -> None:
        issue = BindingAuditIssue(
            code="candidate",
            message="Candidate remains.",
            manual_track_name="hornet",
            frame_ranges=[(10, 12)],
            auto_track_id=7,
        )

        self.window.show_manual_binding_audit_issues([issue])
        self.app.processEvents()

        dialog = self.window._binding_audit_dialog
        self.assertIsNotNone(dialog)
        self.assertTrue(dialog.isVisible())
        table = dialog.findChild(QTableWidget)
        self.assertIsNotNone(table)
        self.assertEqual(table.rowCount(), 1)
        self.assertEqual(table.item(0, 1).text(), "candidate")
        self.assertEqual(table.item(0, 3).text(), "10-12")

    def test_audit_rows_are_sorted_by_first_video_frame(self) -> None:
        later = BindingAuditIssue(
            code="candidate",
            message="Later range.",
            manual_track_name="hornet",
            frame_ranges=[(510, 580)],
            auto_track_id=8,
        )
        single = BindingAuditIssue(
            code="candidate",
            message="Single frame.",
            manual_track_name="hornet",
            frame_ranges=[(509, 509)],
            auto_track_id=7,
        )
        earlier = BindingAuditIssue(
            code="candidate",
            message="Earlier range.",
            manual_track_name="hornet",
            frame_ranges=[(130, 508)],
            auto_track_id=6,
        )

        self.window.show_manual_binding_audit_issues([later, single, earlier])
        self.app.processEvents()

        table = self.window._binding_audit_dialog.findChild(QTableWidget)
        self.assertEqual(
            [table.item(row, 3).text() for row in range(table.rowCount())],
            ["130-508", "509", "510-580"],
        )

    def test_audit_refresh_reads_current_binding_model(self) -> None:
        issue = BindingAuditIssue(
            code="candidate",
            message="Candidate remains.",
            manual_track_name="hornet",
            frame_ranges=[(10, 12)],
            auto_track_id=7,
        )
        self.window.show_manual_binding_audit_issues([issue])
        self.app.processEvents()

        self.window.manual_binding_model.audit = lambda *_args, **_kwargs: []
        self.window._binding_audit_refresh()
        self.app.processEvents()

        table = self.window._binding_audit_dialog.findChild(QTableWidget)
        self.assertEqual(table.rowCount(), 0)


if __name__ == "__main__":
    unittest.main()
