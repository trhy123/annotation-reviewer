from __future__ import annotations
from app.i18n import tr
from ui.help_text import help_message, set_help
from PySide6.QtCore import Slot
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QCheckBox
from PySide6.QtWidgets import QGridLayout
from PySide6.QtWidgets import QLabel
from PySide6.QtWidgets import QPushButton
from PySide6.QtWidgets import QTextEdit
from PySide6.QtWidgets import QWidget
from collections import deque


class OperationsProfilerMixin:
    def _build_profiler_panel(self) -> QWidget:
        panel = QWidget()
        layout = QGridLayout(panel)
        layout.setContentsMargins(4, 1, 2, 0)
        layout.setHorizontalSpacing(5)
        layout.setVerticalSpacing(3)
        self.profiler_enable_check = QCheckBox(tr("Enable frame profiler"))
        set_help(self.profiler_enable_check, help_message('operations.profiler.profiler_enable_check'))
        self.profiler_enable_check.toggled.connect(self.set_profiler_enabled)
        self.profiler_clear_btn = QPushButton(tr("Clear"))
        self.profiler_copy_btn = QPushButton(tr("Copy"))
        self.profiler_clear_btn.clicked.connect(self.clear_profiler_records)
        self.profiler_copy_btn.clicked.connect(self.copy_profiler_records)
        self.profiler_output = QTextEdit()
        self.profiler_output.setReadOnly(True)
        self.profiler_output.setPlaceholderText(tr("Profiler is off. Enable it, then play/seek to collect frame timing samples."))
        self.profiler_output.setMaximumHeight(190)
        self.profiler_records: deque[str] = deque(maxlen=240)
        layout.addWidget(self.profiler_enable_check, 0, 0)
        layout.addWidget(self.profiler_clear_btn, 0, 1)
        layout.addWidget(self.profiler_copy_btn, 0, 2)
        layout.addWidget(QLabel(tr("Offline batch parameter tests.")), 0, 3, 1, 3)
        layout.addWidget(self.profiler_output, 1, 0, 1, 6)
        layout.setColumnStretch(5, 1)
        return panel

    def profiler_enabled(self) -> bool:
        return bool(hasattr(self, "profiler_enable_check") and self.profiler_enable_check.isChecked())

    @Slot(bool)
    def set_profiler_enabled(self, enabled: bool) -> None:
        active = bool(enabled)
        self._profiler_last_jit_packet_signature = None
        if hasattr(self, "canvas"):
            self.canvas.profile_metrics_enabled = active
        if hasattr(self, 'overlay_scheduler'):
            self.overlay_scheduler.set_metrics_enabled(active, reset=True)
        if active:
            self.clear_profiler_records()

    def add_profiler_record(self, frame_id: int, phases: list[tuple[str, float]], total_ms: float) -> None:
        if not self.profiler_enabled():
            return
        detail = " | ".join(f"{name}={ms:.1f}" for name, ms in phases)
        line = f"frame {int(frame_id)} total={float(total_ms):.1f} ms"
        if detail:
            line += " | " + detail
        packet_stats = self.overlay_data_store.packet_cache.stats()
        trail_stats = self.trail_overlay_store.geometry_cache.stats()
        packet_total = int(packet_stats["hits"]) + int(packet_stats["misses"])
        auto_base_total = int(packet_stats["auto_base_hits"]) + int(packet_stats["auto_base_misses"])
        trail_total = int(trail_stats["hits"]) + int(trail_stats["misses"])
        line += (
            f" | packet_cache={100.0 * int(packet_stats['hits']) / max(1, packet_total):.0f}%"
            f"/{int(packet_stats['bytes']) // (1024 * 1024)}MiB"
            f" auto_base={100.0 * int(packet_stats['auto_base_hits']) / max(1, auto_base_total):.0f}%"
            f" trail_cache={100.0 * int(trail_stats['hits']) / max(1, trail_total):.0f}%"
            f"/{int(trail_stats['bytes']) // (1024 * 1024)}MiB"
        )
        self.profiler_records.append(line)
        if hasattr(self, "profiler_output"):
            self.profiler_output.setPlainText("\n".join(self.profiler_records))
            self.profiler_output.verticalScrollBar().setValue(self.profiler_output.verticalScrollBar().maximum())

    def clear_profiler_records(self) -> None:
        if hasattr(self, "profiler_records"):
            self.profiler_records.clear()
        if hasattr(self, "profiler_output"):
            self.profiler_output.clear()
        if hasattr(self, 'overlay_scheduler'):
            self.overlay_scheduler.metrics(reset=True)
        if hasattr(self, 'overlay_data_store'):
            self.overlay_data_store.packet_cache.stats(reset=True)
        if hasattr(self, 'trail_overlay_store'):
            self.trail_overlay_store.geometry_cache.stats(reset=True)

    def copy_profiler_records(self) -> None:
        text = "\n".join(getattr(self, "profiler_records", []))
        QApplication.clipboard().setText(text)
        self.statusBar().showMessage(tr("Profiler records copied."), 3000)
