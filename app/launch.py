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
from app.paths import macos_bundle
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
    """Persist startup failures outside the signed macOS application bundle."""
    bundle = macos_bundle()
    base = (Path.home() / "Library" / "Logs" / "AnnotationReviewer") if bundle and PROJECT_DIR != bundle.parent else PROJECT_DIR
    path = base / "annotation_reviewer_startup_error.log"
    try:
        base.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "Annotation Reviewer startup failed\n\n"
            + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
            encoding="utf-8",
        )
    except Exception:
        pass
    return path


def main() -> int:
    mp.freeze_support()
    if len(sys.argv) > 1 and sys.argv[1] in {'inference', 'detect'}:
        from app.inference_launch import main as run_inference
        return run_inference(sys.argv[2:])
    # CI's cheap smoke test must not silently count as full GUI validation.
    if "--smoke-test" in sys.argv:
        return 0
    if "--diagnose" in sys.argv:
        from app.diagnostics import diagnose
        return diagnose()
    app = None
    try:
        from ui.window import MainWindow
        if "--verify-gui-imports" in sys.argv:
            # Checks the real startup import chain (including packaged
            # schemas) without constructing a GUI in GitHub's CI runner.
            print("GUI startup imports verified", flush=True)
            return 0
        set_windows_app_user_model_id()
        from media.gpu import prepare_render_environment
        from PySide6.QtCore import QSettings
        from app.config import SETTINGS_INI_PATH
        prepare_render_environment(QSettings(str(SETTINGS_INI_PATH), QSettings.IniFormat))
        app = QApplication(sys.argv)
        from app.i18n import install as install_language
        install_language(app)
        from app.config import ensure_startup_settings
        if not ensure_startup_settings():return 0
        install_language(app)
        app_icon = QIcon()
        icon_path = application_icon_path()
        if icon_path is not None:
            app_icon = QIcon(str(icon_path))
            if not app_icon.isNull():
                app.setWindowIcon(app_icon)
        window = MainWindow()
        if not app_icon.isNull():
            window.setWindowIcon(app_icon)
        window.show()
        from app.review_launch import install
        install(window, app.arguments()[1:])
        if app._reviewer_language_error:
            window.statusBar().showMessage(app._reviewer_language_error, 12000)
        return app.exec()
    except BaseException as exc:
        log_path = write_startup_error_log(exc)
        message = f"Annotation Reviewer could not start.\n\n{type(exc).__name__}: {exc}\n\nDetails: {log_path}"
        if app is not None:
            try:
                QMessageBox.critical(None, "Annotation Reviewer startup failed", message)
            except Exception:
                print(message, file=sys.stderr)
                traceback.print_exc()
        else:
            print(message, file=sys.stderr)
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
