from __future__ import annotations
from app.i18n import tr
from PySide6.QtCore import QObject
from PySide6.QtCore import Signal
from PySide6.QtCore import Slot


class CsvSaveGuiRelay(QObject):
    """Forward save notifications through a receiver owned by the GUI thread."""

    snapshotReady = Signal()
    finished = Signal(object)
    failed = Signal(str)

    @Slot()
    def accept_snapshot_ready(self) -> None:
        self.snapshotReady.emit()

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

    @Slot(int, int)
    def accept_progress(self, frame: int, total: int) -> None:
        self.progress.emit(int(frame), int(total))

    @Slot(str)
    def accept_finished(self, path_text: str) -> None:
        self.finished.emit(str(path_text))

    @Slot(str)
    def accept_failed(self, message: str) -> None:
        self.failed.emit(str(message))
