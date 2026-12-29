from __future__ import annotations
from app.i18n import tr

import time
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import QHBoxLayout, QProgressBar, QVBoxLayout, QWidget
from ui.path_links import FileReceipt, reveal
from ui.widgets import QDialog, QLabel, QPushButton


def format_elapsed(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    if h:
        return f"{h:d}:{m:02d}:{s:04.1f}"
    return f"{m:d}:{s:04.1f}"


class ExportProgressWindow(QDialog):
    cancelRequested = Signal()

    def __init__(self, output_path: Path, parent: QWidget | None = None):
        super().__init__(None)
        self.output_path = Path(output_path)
        self.started_at = time.perf_counter()
        self.finished_path: Path | None = None
        self.setWindowTitle(tr("Export annotated video"))
        self.setWindowFlag(Qt.WindowType.Window, True)
        self.setWindowFlag(Qt.WindowType.WindowMinimizeButtonHint, True)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, False)
        self.resize(560, 170)

        layout = QVBoxLayout(self)
        self.title_label = QLabel(tr("Exporting annotated video..."))
        self.file_label = FileReceipt(str(self.output_path))
        self.file_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.elapsed_label = QLabel(tr("Elapsed: 0:00.0"))
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)

        row = QHBoxLayout()
        self.open_btn = QPushButton(tr("Show in Explorer"))
        self.open_btn.setEnabled(False)
        self.cancel_btn = QPushButton(tr("Cancel"))
        self.close_btn = QPushButton(tr("Close"))
        self.close_btn.setEnabled(False)
        row.addStretch(1)
        row.addWidget(self.open_btn)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.close_btn)

        layout.addWidget(self.title_label)
        layout.addWidget(self.file_label)
        layout.addWidget(self.elapsed_label)
        layout.addWidget(self.progress)
        layout.addLayout(row)

        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.update_elapsed)
        self.timer.start()
        self.cancel_btn.clicked.connect(self.cancelRequested.emit)
        self.close_btn.clicked.connect(self.close)
        self.open_btn.clicked.connect(self.open_in_explorer)

    def update_elapsed(self) -> None:
        self.elapsed_label.setText(tr('Elapsed: {v0}', v0=(format_elapsed(time.perf_counter() - self.started_at))))

    def set_progress(self, frame: int, total: int) -> None:
        total = max(1, int(total))
        frame = max(0, min(int(frame), total))
        self.progress.setRange(0, total)
        self.progress.setValue(frame)
        self.update_elapsed()

    def mark_finished(self, path: str | Path) -> None:
        self.finished_path = Path(path)
        self.timer.stop()
        self.update_elapsed()
        self.title_label.setText(tr('Export complete: {v0}', v0=(self.finished_path.name)))
        self.file_label.show_paths(str(self.finished_path),self.finished_path)
        self.progress.setValue(self.progress.maximum())
        self.cancel_btn.setEnabled(False)
        self.close_btn.setEnabled(True)
        self.open_btn.setEnabled(True)
        self.raise_()
        self.activateWindow()

    def mark_failed(self, message: str) -> None:
        self.timer.stop()
        self.update_elapsed()
        self.title_label.setText(tr("Export failed"))
        self.file_label.setText(tr(str(message)))
        self.cancel_btn.setEnabled(False)
        self.close_btn.setEnabled(True)
        self.open_btn.setEnabled(False)
        self.raise_()
        self.activateWindow()

    def mark_canceled(self) -> None:
        self.timer.stop()
        self.update_elapsed()
        self.title_label.setText(tr("Export canceled"))
        self.cancel_btn.setEnabled(False)
        self.close_btn.setEnabled(True)

    def keyPressEvent(self, event):
        if event.key()==Qt.Key_Escape and self.cancel_btn.isEnabled():
            self.cancelRequested.emit()
            return
        super().keyPressEvent(event)

    def open_in_explorer(self) -> None:
        reveal(self.finished_path or self.output_path)
