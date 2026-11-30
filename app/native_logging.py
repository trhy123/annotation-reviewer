from __future__ import annotations
from PySide6.QtCore import qInstallMessageHandler
import os
import sys
import threading


os.environ.setdefault("QT_LOGGING_RULES", "qt.gui.imageio.warning=false;*.debug=false")


def is_suppressed_native_warning(text: str) -> bool:
    return (
        "libpng warning:" in text
        or "iCCP: known incorrect sRGB profile" in text
        or "Interlace handling should be turned on" in text
    )


def install_native_stderr_filter() -> None:
    """Filter libpng warnings that bypass Qt logging and write to stderr."""
    if str(os.environ.get("ANNOTATION_REVIEWER_ENABLE_STDERR_FILTER", "")).strip().lower() not in {"1", "true", "yes"}:
        return
    try:
        stderr_fd = sys.stderr.fileno()
        saved_fd = os.dup(stderr_fd)
        read_fd, write_fd = os.pipe()
        os.dup2(write_fd, stderr_fd)
        os.close(write_fd)
    except Exception:
        return

    def pump() -> None:
        try:
            with os.fdopen(read_fd, "rb", closefd=True) as reader:
                while True:
                    chunk = reader.readline()
                    if not chunk:
                        break
                    text = chunk.decode("utf-8", errors="replace")
                    if is_suppressed_native_warning(text):
                        continue
                    os.write(saved_fd, chunk)
        except Exception:
            pass

    threading.Thread(target=pump, name="stderr-libpng-filter", daemon=True).start()


install_native_stderr_filter()


def qt_message_filter(mode, context, message: str) -> None:
    text = str(message)
    if is_suppressed_native_warning(text):
        return
    if sys.stderr is not None:
        sys.stderr.write(text + "\n")


qInstallMessageHandler(qt_message_filter)
