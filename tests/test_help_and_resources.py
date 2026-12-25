import ast
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from app.paths import (application_data_root, bundled_binary_root, bundled_candidate,
                       bundled_resources_root, cache_data_root, is_packaged, macos_bundle)

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QComboBox, QFileDialog, QMessageBox
from PySide6.QtCore import QSettings, QTimer
from app.constants import application_title
from ui.window import MainWindow


class InferenceUpgradeTests(unittest.TestCase):
    def test_legacy_settings_are_migrated_without_overwriting_new_values(self):
        from app.settings import migrate_inference_settings, read_postprocess_settings
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.ini'
            path.write_text(
                '[detection]\nmodel_path=custom.pt\ndevice=cpu\nworker_path=DetectionWorker/DetectionWorker.exe\n'
                'postprocess\\version=1\n\n[inference]\ndevice=cuda:0\n', encoding='utf-8-sig')
            settings = QSettings(str(path), QSettings.IniFormat)
            migrate_inference_settings(settings)
            settings.sync()
            self.assertEqual(settings.value('inference/model_path'), 'custom.pt')
            self.assertEqual(settings.value('inference/worker_path'), 'InferenceWorker/InferenceWorker.exe')
            self.assertEqual(settings.value('inference/device'), 'cuda:0')
            self.assertEqual(read_postprocess_settings(settings), {'version': 1})
            self.assertNotIn('detection', settings.childGroups())

    def test_old_worker_still_launches_when_new_executable_is_missing(self):
        from app.inference_launch import worker_command
        exe_suffix = '.exe' if sys.platform == 'win32' else ''
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            override = QSettings(str(root/'settings.ini'), QSettings.IniFormat)
            legacy = root/'DetectionWorker'/('DetectionWorker'+exe_suffix)
            current = root/'InferenceWorker'/('InferenceWorker'+exe_suffix)
            for candidate in (legacy,current):
                candidate.parent.mkdir()
            legacy.touch()
            self.assertEqual(worker_command(override, root, packaged=True), (str(legacy), []))
            current.touch()
            self.assertEqual(worker_command(override, root, packaged=True), (str(current), []))


class HelpResourceTests(unittest.TestCase):
    def test_source_pid_and_frozen_title(self):
        self.assertEqual(application_title(), f'Annotation Reviewer GUI [{os.getpid()}]')
        with patch.object(sys, 'frozen', True, create=True):
            self.assertEqual(application_title(), 'Annotation Reviewer GUI')

    def test_help_labels_values_and_title_updates(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            with patch('ui.window.SETTINGS_INI_PATH', Path(folder)/'settings.ini'), patch('ui.window.ensure_settings_ini'):
                window = MainWindow()
            try:
                window.session.video_path = Path('sample.mp4')
                window.update_window_title()
                self.assertIn(f'[{os.getpid()}]', window.windowTitle())
                self.assertIn('sample', window.windowTitle())
                window.inference_main_conf.setValue(.37)
                self.assertEqual(window.inference_main_conf.toolTip(), window.inference_main_conf.text())
                labels = window.findChildren(QLabel)
                self.assertTrue(any(label.text() == 'Conf main:' and 'confidence' in label.toolTip().lower() for label in labels))
                self.assertTrue(any(label.text() == 'Evolution %:' and 'template' in label.toolTip() for label in labels))
                from ui.help_text import INTERPOLATE_HELP
                headers = window.interpolate_header_labels
                self.assertEqual(set(headers), set(INTERPOLATE_HELP))
                for name, title in zip(('frame', 'id', 'x', 'y', 'w', 'h'), ('Frame', 'ID', 'X', 'Y', 'W', 'H')):
                    self.assertEqual(headers[name].text(), title)
                    self.assertEqual(headers[name].toolTip(), INTERPOLATE_HELP[name], name)
                for field in window.findChildren(QLineEdit) + window.findChildren(QComboBox):
                    if not field.property('helpText'):
                        continue
                    expected = field.currentText() if isinstance(field, QComboBox) else field.text()
                    if isinstance(field,QComboBox) and hasattr(field,'displayText'):expected=field.displayText(expected)
                    self.assertEqual(field.toolTip(), expected, field.objectName())
            finally:
                window.session.video_path = None
                window.close()

    def test_no_inline_explanatory_tooltip_literals(self):
        root = Path(__file__).resolve().parents[1]/'ui'
        stray = []
        for path in root.rglob('*.py'):
            if path.name == 'help_text.py':
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'setToolTip':
                    for value in node.args:
                        if isinstance(value, ast.Constant) and isinstance(value.value, str) and len(value.value.split()) > 2:
                            stray.append(f'{path.name}:{node.lineno}')
        self.assertEqual(stray, [])



class ApplicationPathsTest(unittest.TestCase):
    def test_missing_settings_locates_copies_defaults_or_cancels_before_gui_load(self):
        from app import config
        from core.class_catalog import load_class_catalog
        app=QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);template=root/'template.ini';selected=root/'selected.ini'
            template.write_text('[classes]\n0=bee\n1=hornet\n',encoding='utf-8')
            custom='[classes]\n7=ant\n9=wasp\n[id_groups]\n1=ant\n2=wasp\n[decoder]\nthreads=3\n'
            selected.write_text(custom,encoding='utf-8')
            for choice in ('Locate settings.ini…','Use defaults','Cancel'):
                target=root/choice.replace('…','')/'settings.ini';errors=[]
                def click():
                    box=app.activeModalWidget()
                    try:
                        self.assertIn(str(target),box.informativeText())
                        next(button for button in box.buttons() if button.text().replace('&','')==choice).click()
                    except BaseException as exc:errors.append(exc);box.reject()
                QTimer.singleShot(0,click)
                with self.subTest(choice=choice),patch.object(config,'SETTINGS_INI_PATH',target), \
                        patch.object(config,'PROJECT_DIR',root),patch.object(config,'platform_settings_template_path',return_value=template), \
                        patch.object(QFileDialog,'getOpenFileName',return_value=(str(selected),'INI files (*.ini)')):
                    result=config.ensure_startup_settings()
                if errors:raise errors[0]
                self.assertEqual(result,choice!='Cancel')
                self.assertEqual(target.exists(),choice!='Cancel')
                if choice=='Locate settings.ini…':
                    self.assertEqual(target.read_text(encoding='utf-8'),custom)
                    self.assertEqual(load_class_catalog(target)[0],{7:'ant',9:'wasp'})
                elif choice=='Use defaults':self.assertEqual(load_class_catalog(target)[0],{0:'bee',1:'hornet'})
                self.assertEqual(selected.read_text(encoding='utf-8'),custom)

    def test_existing_settings_are_used_without_a_location_prompt(self):
        from app import config
        with tempfile.TemporaryDirectory() as folder:
            ini=Path(folder)/'settings.ini';ini.write_text('[classes]\n3=ant\n',encoding='utf-8')
            with patch.object(config,'SETTINGS_INI_PATH',ini),patch.object(QMessageBox,'exec',side_effect=AssertionError('Unexpected dialog')):
                self.assertTrue(config.ensure_startup_settings())

    def test_cancelled_settings_prompt_prevents_constructing_main_window(self):
        from app import launch
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, QT_QPA_PLATFORM='offscreen'), \
                patch('app.startup_guard.check_opengl', side_effect=AssertionError('Headless launch probed OpenGL')), \
                patch.object(sys,'argv',['Reviewer']),patch('app.config.ensure_startup_settings',return_value=False), \
                patch('PySide6.QtWidgets.QApplication'),patch('ui.window.MainWindow') as window:
            self.assertEqual(launch._run_window(Path(folder), ""),0)
        window.assert_not_called()

    def test_explicit_worker_overrides_the_development_worker(self):
        from PySide6.QtCore import QSettings
        from ui.operations import inference
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            custom = root/'custom worker.exe'
            custom.write_bytes(b'stub')
            source = root/'inference/inference_worker.py'
            source.parent.mkdir()
            source.write_text('# development worker', encoding='utf-8')
            settings = QSettings(str(root/'settings.ini'), QSettings.Format.IniFormat)
            settings.setValue('inference/worker_path', str(custom))
            owner = SimpleNamespace(settings=settings)
            with patch.object(inference, 'PROJECT_DIR', root), patch.object(inference, 'is_packaged', return_value=False):
                self.assertEqual(inference.OperationsInferenceMixin.inference_worker_command(owner), (str(custom), []))
                settings.remove('inference/worker_path')
                self.assertEqual(inference.OperationsInferenceMixin.inference_worker_command(owner), (sys.executable, [str(source)]))

    def test_portable_macos_startup_log_stays_beside_settings(self):
        from app import launch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(launch, 'PROJECT_DIR', root), patch.object(launch, 'macos_bundle', return_value=root/'Reviewer.app'):
                path = launch.write_startup_error_log(RuntimeError('test failure'))
                self.assertEqual(path.parent, root)
                self.assertIn('test failure', path.read_text(encoding='utf-8'))

    def test_windows_linux_gui_and_worker_keep_the_portable_root(self):
        from inference import inference_config
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp).resolve() / 'portable suite'
            (suite / 'presets_inference').mkdir(parents=True)
            custom = suite / 'custom tools/ffmpeg'
            for platform, suffix in (('win32', '.exe'), ('linux', '')):
                for relative in ('Reviewer'+suffix, 'InferenceWorker/InferenceWorker'+suffix):
                    with self.subTest(platform=platform, executable=relative), \
                         patch.object(sys, 'platform', platform), \
                         patch.object(sys, 'frozen', True, create=True), \
                         patch.object(sys, 'executable', str(suite / relative)):
                        self.assertIsNone(macos_bundle())
                        self.assertEqual(application_data_root(), suite)
                        self.assertEqual(bundled_binary_root(), suite)
                        self.assertEqual(bundled_candidate('runtime/bin/ffmpeg'+suffix), suite/'runtime/bin'/('ffmpeg'+suffix))
                        self.assertEqual(bundled_candidate(custom), custom)
                        self.assertEqual(inference_config._schema_path(), suite/'presets_inference/postprocess_schema.json')

    def test_packaged_settings_template_remains_available_without_editable_ini(self):
        from app.paths import settings_template_path
        from core.class_catalog import class_settings_path, load_class_catalog
        with tempfile.TemporaryDirectory() as folder:
            suite=Path(folder).resolve();internal=suite/'_internal';internal.mkdir()
            for platform,name,suffix in (('win32','windows','.exe'),('linux','linux','')):
                template=internal/f'settings.{name}.ini'
                template.write_text('[classes]\n3=ant\n',encoding='utf-8')
                for relative in ('Reviewer'+suffix,'InferenceWorker/InferenceWorker'+suffix):
                    with self.subTest(platform=platform,executable=relative), \
                            patch.object(sys,'platform',platform),patch.object(sys,'frozen',True,create=True), \
                            patch.object(sys,'executable',str(suite/relative)):
                        self.assertEqual(class_settings_path(),suite/'settings.ini')
                        self.assertEqual(settings_template_path(),template)
                        self.assertEqual(load_class_catalog()[0],{3:'ant'})

    def test_relative_recovery_and_explicit_pts_cache_ignore_cwd(self):
        from core import session_recovery
        from media import video_pts_index
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp).resolve()
            (suite/'settings.ini').write_text('[paths]\npts_cache_dir=cache/my_pts\n', encoding='utf-8')
            with patch.object(session_recovery, 'application_data_root', return_value=suite), \
                 patch.object(video_pts_index, 'application_data_root', return_value=suite), \
                 patch.object(video_pts_index, 'macos_bundle', return_value=None):
                self.assertEqual(session_recovery.runtime_path('cache/recovery', suite/'unused'), suite/'cache/recovery')
                self.assertEqual(video_pts_index._cache_root(), suite/'cache/my_pts')

    def test_nuitka_without_sys_frozen_uses_containing_directory(self):
        import app.paths as paths
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp).resolve() / 'Nuitka.dist'
            with patch.object(sys, 'platform', 'linux'), \
                 patch.object(sys, 'frozen', False, create=True), \
                 patch.object(paths, '__compiled__', SimpleNamespace(containing_dir=str(suite)), create=True), \
                 patch.object(sys, 'argv', [str(suite/'Reviewer')]):
                self.assertTrue(is_packaged())
                self.assertEqual(application_data_root(), suite)
                self.assertEqual(bundled_candidate('runtime/bin/ffmpeg'), suite/'runtime/bin/ffmpeg')

    def test_missing_ini_uses_one_shared_default_set(self):
        from app import config
        from app.constants import PERFORMANCE_DEFAULTS
        from PySide6.QtCore import QSettings
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for platform in ('win32', 'darwin', 'linux'):
                ini = folder/(platform+'.ini')
                with self.subTest(platform=platform), patch.object(sys, 'platform', platform), \
                     patch.object(config, 'macos_bundle', return_value=None), \
                     patch.object(config, 'SETTINGS_INI_PATH', ini), \
                     patch.object(config, 'platform_settings_template_path', return_value=folder/'absent.ini'):
                    config.ensure_settings_ini()
                    settings = QSettings(str(ini), QSettings.Format.IniFormat)
                    for key, value in PERFORMANCE_DEFAULTS.items():
                        self.assertEqual(int(settings.value(key)), value, key)
                    for key, value in (('playback/render_mode', 'mpv_gl'), ('decoder/hwaccel', 'none'),
                                       ('inference/half', '0'), ('display/overlay_preview_backend', 'OpenGL'),
                                       ('display/overlay_gpu_text', '1')):
                        self.assertEqual(str(settings.value(key)), value)

    def test_linux_template_model_is_portable_and_limits_match_shared_defaults(self):
        import configparser
        from app.constants import PERFORMANCE_DEFAULTS
        cfg = configparser.ConfigParser()
        cfg.read(Path(__file__).parents[1]/'settings.linux.ini', encoding='utf-8')
        self.assertEqual(cfg['inference']['model_path'], 'models/model.pt')
        for key, value in PERFORMANCE_DEFAULTS.items():
            section, field = key.split('/')
            self.assertEqual(cfg.getint(section, field), value)

    def test_libmpv_custom_and_runtime_paths_do_not_use_cwd(self):
        from media import mpv
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            custom = root/'my tools/custom mpv.so.2.3'
            custom.parent.mkdir()
            custom.write_bytes(b'stub')
            for platform, relative in (('win32', 'runtime/bin/mpv-2.dll'),
                                       ('darwin', 'runtime/lib/libmpv.2.dylib'),
                                       ('linux', 'runtime/lib/libmpv.so.2')):
                tool = root/relative
                tool.parent.mkdir(parents=True, exist_ok=True)
                tool.write_bytes(b'stub')
                with self.subTest(platform=platform), patch.object(sys, 'platform', platform), \
                     patch.object(mpv, 'bundled_candidate', side_effect=lambda p: root/p), \
                     patch.object(mpv.ctypes.util, 'find_library', side_effect=AssertionError('Do not search system before explicit/bundled paths')):
                    self.assertEqual(mpv.resolve_libmpv_library(str(custom)), str(custom))
                    self.assertEqual(mpv.resolve_libmpv_library(), str(tool))
                    self.assertEqual(mpv.resolve_libmpv_library('missing/custom.so'), str(tool))
                    sibling = custom.parent/tool.name
                    sibling.write_bytes(b'custom libmpv')
                    self.assertEqual(mpv.resolve_libmpv_library(str(custom.parent)), str(sibling))

    def test_mpv_only_changes_numeric_locale_and_keeps_it_for_playback(self):
        from media import mpv
        from unittest.mock import MagicMock
        library = MagicMock()
        library.mpv_create.return_value = 1
        library.mpv_initialize.return_value = 0
        for current in ('C', 'de_DE.UTF-8'):
            with self.subTest(current=current), patch.object(mpv.ctypes, 'CDLL', return_value=library), \
                 patch.object(mpv.LibMpvOpenGLRenderer, '_setup_api'), \
                 patch.object(mpv.LibMpvOpenGLRenderer, 'get_string_property', return_value=''), \
                 patch.object(mpv.LibMpvOpenGLRenderer, 'set_option_string'), \
                 patch.object(mpv.locale, 'setlocale', return_value=current) as setlocale:
                renderer = mpv.LibMpvOpenGLRenderer('test')
                self.assertEqual(setlocale.call_args_list[0].args, (mpv.locale.LC_NUMERIC,))
                if current == 'C':
                    self.assertEqual(setlocale.call_count, 1)
                else:
                    self.assertEqual(setlocale.call_args_list[-1].args, (mpv.locale.LC_NUMERIC, 'C'))
                renderer.handle = None
    def test_user_presets_do_not_override_the_bundled_schema(self):
        from inference import inference_config as config
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);resources=root/'resources';user=root/'user'
            (resources/'presets_inference').mkdir(parents=True)
            (user/'presets_inference').mkdir(parents=True)
            (user/'presets_inference/custom.json').write_text('{}')
            (user/'presets_inference/postprocess_schema.json').write_text('invalid user schema')
            with patch.object(config,'macos_bundle',return_value=root/'Reviewer.app'), \
                 patch.object(config,'bundled_resources_root',return_value=resources), \
                 patch.object(config,'application_data_root',return_value=user):
                self.assertEqual(config.presets_directory(),user/'presets_inference')
                self.assertEqual(config._schema_path(),resources/'presets_inference/postprocess_schema.json')

    def test_macos_template_limits_and_local_catalogs_survive_integration(self):
        import configparser
        cfg=configparser.ConfigParser();cfg.read(Path(__file__).parents[1]/'settings.macos.ini',encoding='utf-8')
        for section,key,value in (('decoder','threads',4),('inference','ffmpeg_threads',4),
                ('inference','predict_workers',2),('inference','yolo_batch_size',8),
                ('playback','decode_queue_frames',48),('playback','decode_buffer_frames',64),
                ('display','idle_layer_cache_mb',128),('display','overlay_packet_cache_mib',128)):
            self.assertEqual(cfg.getint(section,key),value)
        self.assertIn('event_types',cfg);self.assertIn('verify_types',cfg);self.assertIn('classes',cfg)
        self.assertFalse(any(key.endswith('\\ask') for key in cfg['verify_types']))

    def test_frozen_app_paths_ignore_working_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app = root / "App Bundle Ü.app"
            bin_dir = app / "Contents" / "MacOS"
            bin_dir.mkdir(parents=True)
            (app / "Contents" / "Info.plist").write_text("test")
            executable = bin_dir / "AnnotationReviewer"
            executable.write_text("stub")
            home = root / "home"
            home.mkdir()
            unrelated = root / "unrelated working directory"
            unrelated.mkdir()
            original_cwd = Path.cwd()
            try:
                with patch.object(sys, "platform", "darwin"), \
                     patch.object(sys, "frozen", True, create=True), \
                     patch.object(sys, "executable", str(executable)), \
                     patch.dict(os.environ, {"HOME": str(home)}), \
                     patch('app.paths.Path.home',return_value=home):
                    os.chdir(unrelated)
                    self.assertEqual(macos_bundle(), app)
                    self.assertEqual(bundled_binary_root(), bin_dir)
                    self.assertEqual(bundled_resources_root(), app / "Contents" / "Resources")
                    self.assertEqual(
                        bundled_candidate("runtime/bin/ffmpeg"),
                        app / "Contents" / "Helpers" / "media-runtime" / "bin" / "ffmpeg",
                    )
                    self.assertEqual(
                        bundled_candidate("InferenceWorker/InferenceWorker"),
                        app / "Contents" / "Helpers" / "InferenceWorker.app" / "Contents" / "MacOS" / "InferenceWorker",
                    )
                    self.assertEqual(
                        bundled_candidate("runtime/lib/libmpv.2.dylib"),
                        app / "Contents" / "Frameworks" / "media-runtime" / "lib" / "libmpv.2.dylib",
                    )
                    self.assertEqual(
                        bundled_candidate("presets_inference/postprocess_schema.json"),
                        app / "Contents" / "Resources" / "presets_inference" / "postprocess_schema.json",
                    )
                    self.assertEqual(
                        bundled_candidate("models/custom.pt"),
                        home / "Library" / "Application Support" / "AnnotationReviewer" / "models" / "custom.pt",
                    )
                    self.assertNotEqual(application_data_root(), app)
                    # The nested PyInstaller Worker must not accidentally use
                    # InferenceWorker.app as its resource/configuration root.
                    nested = app / "Contents" / "Helpers" / "InferenceWorker.app"
                    (nested / "Contents" / "MacOS").mkdir(parents=True)
                    (nested / "Contents" / "Info.plist").write_text("test")
                    nested_exe = nested / "Contents" / "MacOS" / "InferenceWorker"
                    nested_exe.write_text("stub")
                    with patch.object(sys, "executable", str(nested_exe)):
                        self.assertEqual(macos_bundle(), app)
                        self.assertEqual(bundled_binary_root(), bin_dir)
                        self.assertEqual(application_data_root(), home / "Library" / "Application Support" / "AnnotationReviewer")
                        # A portable settings.ini beside the app overrides
                        # old system settings for GUI AND nested Worker.
                        (app.parent / "settings.ini").write_text("[playback]" + chr(10) + "render_mode=mpv_gl" + chr(10))
                        self.assertEqual(application_data_root(), app.parent)
                        self.assertEqual(cache_data_root(), app.parent / 'cache')
                        self.assertEqual(
                            bundled_candidate("models/model.pt"),
                            app.parent / "models" / "model.pt",
                        )
                        (app.parent / "settings.ini").unlink()
                        self.assertEqual(application_data_root(), home / "Library" / "Application Support" / "AnnotationReviewer")
                        self.assertEqual(cache_data_root(), home/'Library/Caches/AnnotationReviewer')
                    # Moving the whole suite retains portable mode; moving just
                    # its app switches to the user directory and ignores CWD.
                    (root/'settings.ini').write_text('[paths]\n', encoding='utf-8')
                    moved = root/'relocated suite'
                    moved.mkdir()
                    moved_app = app.rename(moved/app.name)
                    (root/'settings.ini').rename(moved/'settings.ini')
                    with patch.object(sys, 'executable', str(moved_app/'Contents/MacOS/AnnotationReviewer')):
                        self.assertEqual(application_data_root(), moved)
                    solo = moved_app.rename(root/app.name)
                    with patch.object(sys, 'executable', str(solo/'Contents/MacOS/AnnotationReviewer')):
                        self.assertEqual(application_data_root(), home/'Library/Application Support/AnnotationReviewer')
            finally:
                os.chdir(original_cwd)



if __name__ == '__main__':
    unittest.main()
