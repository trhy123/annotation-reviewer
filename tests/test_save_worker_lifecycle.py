"""A stopped save thread still owns resources until GUI teardown is complete."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd


def stopped_save_host():
    return SimpleNamespace(
        annotation_save_thread=SimpleNamespace(isRunning=lambda: False),
        finish_tracking=lambda: True,
        defer_until_picture_index=lambda action: False,
        session=SimpleNamespace(annotation_path=Path('project.sqlite'), commands=[],
                                working_df=pd.DataFrame({'frame': [1]})),
    )


def test_stopped_but_unreleased_save_cannot_be_replaced_by_new_save():
    from ui.operations.file import OperationsFileMixin
    host = stopped_save_host()
    old_thread = host.annotation_save_thread
    with patch('ui.operations.file.QMessageBox.information') as message:
        OperationsFileMixin._save_annotations(host, save_as=False)
    message.assert_called_once()
    assert host.annotation_save_thread is old_thread


def test_stopped_but_unreleased_save_keeps_parent_window_alive():
    from ui.window import MainWindow
    host = stopped_save_host()
    event = SimpleNamespace(ignore=Mock())
    with patch('ui.window.QMessageBox.information') as message:
        MainWindow.closeEvent(host, event)
    message.assert_called_once()
    event.ignore.assert_called_once()


def test_deferred_save_followup_requires_a_live_open_owner():
    from PySide6.QtCore import QCoreApplication, QEvent, QObject
    from PySide6.QtWidgets import QApplication
    from ui.worker_relays import defer_open_window_callback
    global _app
    _app = QApplication.instance() or QApplication([])
    for state in ('open', 'closing', 'destroyed'):
        owner = QObject()
        callback = Mock()
        defer_open_window_callback(owner, 0, callback)
        if state == 'closing':
            owner._closing = True
        elif state == 'destroyed':
            owner.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        _app.processEvents()
        assert callback.call_count == (1 if state == 'open' else 0), state
