from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QObject
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot
from PySide6.QtCore import QTimer
from shiboken6 import isValid


def defer_open_window_callback(window, delay_ms, callback):
    """Deliver an optional follow-up only while its owning window remains open."""
    def deliver():
        if isValid(window) and not getattr(window, '_closing', False):
            callback()
    QTimer.singleShot(delay_ms, window, deliver)


class AnnotationSaveGuiRelay(QObject):
    """Forward save notifications through a receiver owned by the GUI thread."""

    snapshotReady = Signal()
    stageChanged = Signal(str)
    cancelled = Signal()
    finished = Signal(object)
    failed = Signal(str)
    threadFinished = Signal()

    @Slot()
    def accept_thread_finished(self) -> None:
        self.threadFinished.emit()

    @Slot()
    def accept_snapshot_ready(self) -> None:
        self.snapshotReady.emit()

    @Slot(str)
    def accept_stage(self, stage: str) -> None:
        self.stageChanged.emit(stage)

    @Slot()
    def accept_cancelled(self) -> None:
        self.cancelled.emit()

    @Slot(object)
    def accept_finished(self, result: object) -> None:
        self.finished.emit(result)

    @Slot(str)
    def accept_failed(self, message: str) -> None:
        self.failed.emit(str(message))


class VideoExportGuiRelay(QObject):
    """Forward export notifications through the GUI thread."""

    progress = Signal(int, int)
    finished = Signal(str)
    failed = Signal(str)
    threadFinished = Signal()

    @Slot(int, int)
    def accept_progress(self, frame: int, total: int) -> None:
        self.progress.emit(int(frame), int(total))

    @Slot(str)
    def accept_finished(self, path_text: str) -> None:
        self.finished.emit(str(path_text))

    @Slot(str)
    def accept_failed(self, message: str) -> None:
        self.failed.emit(str(message))

    @Slot()
    def accept_thread_finished(self) -> None:
        self.threadFinished.emit()
