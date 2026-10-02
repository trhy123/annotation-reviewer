from __future__ import annotations
from app import native_logging as _native_logging
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QMessageBox
from pathlib import Path
import ctypes
import ctypes.util
import multiprocessing as mp
import os
import sys
import traceback
from app.config import PROJECT_DIR
from app.constants import APP_ICON_FILENAME, APP_USER_MODEL_ID


def application_icon_path() -> Path | None:
    """Locate the application icon in source and PyInstaller onedir builds."""
    candidates: list[Path] = []
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        candidates.append(Path(bundle_root) / "packaging" / APP_ICON_FILENAME)
    candidates.extend(
        [
            Path(__file__).resolve().parent.parent / "packaging" / APP_ICON_FILENAME,
            Path(sys.executable).resolve().parent / "packaging" / APP_ICON_FILENAME,
            Path(sys.executable).resolve().parent / "_internal" / "packaging" / APP_ICON_FILENAME,
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def set_windows_app_user_model_id() -> None:
    """Give source and packaged runs a stable Windows taskbar identity."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def write_startup_error_log(exc: BaseException) -> Path:
    """Persist startup exceptions so packaged GUI failures are never silent."""
    try:
        base = PROJECT_DIR if PROJECT_DIR.exists() else Path.cwd()
    except Exception:
        base = Path.cwd()
    path = base / "annotation_reviewer_startup_error.log"
    try:
        path.write_text(
            "Annotation Reviewer startup failed\n\n"
            + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
            encoding="utf-8",
        )
    except Exception:
        pass
    return path


def main() -> int:
    from ui.window import MainWindow
    try:
        mp.freeze_support()
    except Exception:
        pass
    if "--smoke-test" in sys.argv:
        return 0
    set_windows_app_user_model_id()
    app = QApplication(sys.argv)
    app_icon = QIcon()
    icon_path = application_icon_path()
    if icon_path is not None:
        app_icon = QIcon(str(icon_path))
        if not app_icon.isNull():
            app.setWindowIcon(app_icon)
    try:
        window = MainWindow()
        if not app_icon.isNull():
            window.setWindowIcon(app_icon)
        window.show()
    except BaseException as exc:
        log_path = write_startup_error_log(exc)
        message = f"Annotation Reviewer could not start.\n\n{type(exc).__name__}: {exc}\n\nDetails: {log_path}"
        try:
            QMessageBox.critical(None, "Annotation Reviewer startup failed", message)
        except Exception:
            print(message, file=sys.stderr)
            traceback.print_exc()
        return 1
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
