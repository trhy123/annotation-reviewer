from __future__ import annotations
from pathlib import Path
import ctypes
from datetime import datetime
import faulthandler
import multiprocessing as mp
import os
import sys
import tempfile
import traceback
from app.paths import application_data_root, macos_bundle
from app.constants import APP_ICON_FILENAME, APP_USER_MODEL_ID
from app import __version__, startup_guard

PROJECT_DIR = application_data_root()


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


def write_startup_error_log(exc: BaseException) -> Path | str:
    """Persist startup failures outside the signed macOS application bundle."""
    bundle = macos_bundle()
    base = (Path.home() / "Library" / "Logs" / "AnnotationReviewer") if bundle and PROJECT_DIR != bundle.parent else PROJECT_DIR
    record = (f"\n[{datetime.now().astimezone().isoformat(timespec='seconds')}] Annotation Reviewer\n"
              + "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
    for use_temp in (False, True):
        try:
            directory = Path(tempfile.gettempdir()) / "AnnotationReviewer" if use_temp else base
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / "annotation_reviewer_startup_error.log"
            with path.open("a", encoding="utf-8") as output:
                output.write(record)
            return path
        except OSError as error:
            if use_temp:
                return f"Unable to write the startup log. {error}"


def _probe_opengl():
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter
    from PySide6.QtOpenGLWidgets import QOpenGLWidget
    from PySide6.QtWidgets import QApplication
    from media.gpu import render_gpu_name, software_opengl

    class Canvas(QOpenGLWidget):
        def paintGL(self):
            with QPainter(self) as painter:
                painter.fillRect(self.rect(), QColor(0, 255, 0))

    app = QApplication([sys.argv[0]])
    canvas = Canvas()
    canvas.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    canvas.resize(32, 32)
    canvas.show()
    image = canvas.grabFramebuffer()
    if not canvas.isValid() or image.isNull():
        raise RuntimeError("Qt could not create an OpenGL framebuffer.")
    pixel = image.pixelColor(image.rect().center())
    if pixel.green() < 240 or max(pixel.red(), pixel.blue()) > 15:
        raise RuntimeError("Qt could not paint and read back an OpenGL framebuffer.")
    canvas.makeCurrent()
    renderer = render_gpu_name(canvas.context())
    canvas.doneCurrent()
    if os.environ.get("AR_REQUIRE_HARDWARE_GL") and (not renderer or software_opengl(renderer)):
        raise RuntimeError(f"Hardware OpenGL was requested. Qt renderer: {renderer or 'unavailable'}")
    if os.environ.get("AR_REQUIRE_SOFTWARE_GL") and not software_opengl(renderer):
        raise RuntimeError(f"Software OpenGL was requested. Qt renderer: {renderer or 'unavailable'}")
    canvas.close()
    return 0


def _headless_platform():
    """The minimal and offscreen platform plugins cannot host the video QOpenGLWidget."""
    platform = os.environ.get("QT_QPA_PLATFORM", "").split(":", 1)[0].lower()
    return platform in ("offscreen", "minimal")


def _run_window(folder, previous_failure):
    from app import native_logging as _native_logging
    from PySide6.QtCore import QSettings
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox
    from app import config as app_config
    app_config.prepare_session_settings()
    from app.config import SETTINGS_INI_PATH, ensure_startup_settings
    from app.i18n import install as install_language, tr
    from media.gpu import opengl_environment, prepare_render_environment
    from ui.window import MainWindow

    set_windows_app_user_model_id()
    config = QSettings(str(SETTINGS_INI_PATH), QSettings.IniFormat)
    prepare_render_environment(config)
    mode = str(config.value("decoder/opengl_mode", "auto")).lower()
    stage = folder / "stage"
    stage.write_text("Probing OpenGL", encoding="utf-8")
    raster_only = mode == "qt raster" or _headless_platform()
    if not previous_failure and not raster_only:
        options = opengl_environment(mode)
        problem = startup_guard.check_opengl(folder, options=options)
        if problem and mode == "auto":
            software = opengl_environment("software")
            if software and not startup_guard.check_opengl(folder, options=software):
                options = software
                problem = ""
        if problem:
            log = str(write_startup_error_log(RuntimeError(problem)))
            if mode == "auto":
                raster_only = True
            else:
                previous_failure = log
        else:
            os.environ.update(options)
    stage.write_text(startup_guard.QT_STAGE, encoding="utf-8")
    app = QApplication(sys.argv)
    app.setApplicationVersion(__version__)
    stage.write_text("Checking settings", encoding="utf-8")
    install_language(app)
    if not ensure_startup_settings():
        return 0
    install_language(app)
    if previous_failure and mode == "auto":
        raster_only = True
        (folder / "raster").touch()
    elif previous_failure:
        reason = folder / "reason"
        if reason.exists():
            problem = reason.read_text(encoding="utf-8")
        if QMessageBox.warning(None, tr("Graphics startup failed"),
                               tr("{reason}\n\nOpen with the Qt raster canvas and software decoding for this session?\n\nDetails: {path}",
                                  reason=problem.splitlines()[0], path=previous_failure),
                               QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                               QMessageBox.StandardButton.Yes) != QMessageBox.StandardButton.Yes:
            return 0
        (folder / "raster").touch()
        raster_only = True
    icon_path = application_icon_path()
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))
    stage.write_text("Building the main window", encoding="utf-8")
    window = MainWindow(raster_only=raster_only)
    stage.write_text("First raster paint" if raster_only else startup_guard.GRAPHICS_STAGE, encoding="utf-8")
    window.show()
    if not raster_only and not window.canvas.isValid():
        raise RuntimeError("Qt could not create an OpenGL context for the video canvas.")
    stage.write_text(startup_guard.FILES_STAGE, encoding="utf-8")
    from app.review_launch import install
    install(window, app.arguments()[1:])
    if app._reviewer_language_error:
        window.statusBar().showMessage(app._reviewer_language_error, 12000)
    from app.config_issues import problems
    if problems:
        notice = QMessageBox(window)
        notice.setWindowTitle(tr("Configuration warnings"))
        notice.setIcon(QMessageBox.Icon.Warning)
        notice.setText(tr("Some configuration files could not be used. See details for paths and reasons."))
        if app_config._session_settings is not None:
            notice.setInformativeText(tr("Temporary settings are active. Changes will not persist after exit."))
        details = "\n".join(problems)
        notice.setDetailedText(details)
        try:
            with (PROJECT_DIR / "annotation_reviewer_config.log").open("a", encoding="utf-8") as log:
                log.write(f"{datetime.now().isoformat(timespec='seconds')}\n{details}\n")
        except OSError:
            pass  # The dialog remains available on read-only media.
        notice.setModal(False)
        window.configuration_notice = notice
        notice.show()
    stage.write_text(startup_guard.READY, encoding="utf-8")
    return app.exec()


def main() -> int:
    mp.freeze_support()
    # On Windows, handled native exceptions can invoke faulthandler while
    # other Python threads are still running. Avoid walking their live stacks.
    dump_all_threads = os.name != "nt"
    if sys.argv[1:2] == [startup_guard.PROBE_FLAG]:
        with Path(sys.argv[2]).open("a", encoding="utf-8") as trace:
            faulthandler.enable(trace, all_threads=dump_all_threads)
            try:
                return _probe_opengl()
            except Exception:
                traceback.print_exc(file=trace)
                return 1
            finally:
                faulthandler.disable()
    if sys.argv[1:2] == [startup_guard.CHILD_FLAG]:
        folder, previous_failure = Path(sys.argv[2]), sys.argv[3]
        del sys.argv[1:4]
        with (folder / "trace").open("a", encoding="utf-8", buffering=1) as trace:
            faulthandler.enable(trace, all_threads=dump_all_threads)
            try:
                return _run_window(folder, previous_failure)
            except BaseException:
                traceback.print_exc(file=trace)
                return 1
            finally:
                faulthandler.disable()
    try:
        if sys.argv[1:2] in (['inference'], ['detect']):
            from app.inference_launch import main as run_inference
            return run_inference(sys.argv[2:])
        if "--smoke-test" in sys.argv:
            return 0
        if "--diagnose" in sys.argv:
            from app.diagnostics import diagnose
            return diagnose()
        if "--verify-gui-imports" in sys.argv:
            from ui.window import MainWindow
            print("GUI startup imports verified", flush=True)
            return 0
        return startup_guard.supervise(sys.argv[1:], write_startup_error_log)
    except SystemExit:
        raise
    except BaseException as exc:
        log_path = write_startup_error_log(exc)
        startup_guard.show_failure(f"Annotation Reviewer startup failed.\n\n{type(exc).__name__}: {exc}\n\nDetails: {log_path}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
