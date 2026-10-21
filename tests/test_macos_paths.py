"""Regression tests for CWD-independent macOS frozen-bundle path resolution."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.paths import (
    application_data_root,
    bundled_binary_root,
    bundled_candidate,
    bundled_resources_root,
    macos_bundle,
)


class MacOSPathsTest(unittest.TestCase):
    def test_user_presets_do_not_override_the_bundled_schema(self):
        from detection import detection_config as config
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);resources=root/'resources';user=root/'user'
            (resources/'presets_detection').mkdir(parents=True)
            (user/'presets_detection').mkdir(parents=True)
            (user/'presets_detection/custom.json').write_text('{}')
            (user/'presets_detection/postprocess_schema.json').write_text('invalid user schema')
            with patch.object(config,'macos_bundle',return_value=root/'Reviewer.app'), \
                 patch.object(config,'bundled_resources_root',return_value=resources), \
                 patch.object(config,'application_data_root',return_value=user):
                self.assertEqual(config.presets_directory(),user/'presets_detection')
                self.assertEqual(config._schema_path(),resources/'presets_detection/postprocess_schema.json')

    def test_macos_template_limits_and_local_catalogs_survive_integration(self):
        import configparser
        cfg=configparser.ConfigParser();cfg.read(Path(__file__).parents[1]/'settings.macos.ini',encoding='utf-8')
        for section,key,value in (('decoder','threads',4),('detection','ffmpeg_threads',4),
                ('detection','predict_workers',2),('detection','yolo_batch_size',8),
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
                        bundled_candidate("DetectionWorker/DetectionWorker"),
                        app / "Contents" / "Helpers" / "DetectionWorker.app" / "Contents" / "MacOS" / "DetectionWorker",
                    )
                    self.assertEqual(
                        bundled_candidate("runtime/lib/libmpv.2.dylib"),
                        app / "Contents" / "Frameworks" / "media-runtime" / "lib" / "libmpv.2.dylib",
                    )
                    self.assertEqual(
                        bundled_candidate("presets_detection/postprocess_schema.json"),
                        app / "Contents" / "Resources" / "presets_detection" / "postprocess_schema.json",
                    )
                    self.assertEqual(
                        bundled_candidate("models/custom.pt"),
                        home / "Library" / "Application Support" / "AnnotationReviewer" / "models" / "custom.pt",
                    )
                    self.assertNotEqual(application_data_root(), app)
                    # The nested PyInstaller Worker must not accidentally use
                    # DetectionWorker.app as its resource/configuration root.
                    nested = app / "Contents" / "Helpers" / "DetectionWorker.app"
                    (nested / "Contents" / "MacOS").mkdir(parents=True)
                    (nested / "Contents" / "Info.plist").write_text("test")
                    nested_exe = nested / "Contents" / "MacOS" / "DetectionWorker"
                    nested_exe.write_text("stub")
                    with patch.object(sys, "executable", str(nested_exe)):
                        self.assertEqual(macos_bundle(), app)
                        self.assertEqual(bundled_binary_root(), bin_dir)
                        self.assertEqual(application_data_root(), home / "Library" / "Application Support" / "AnnotationReviewer")
                        # A portable settings.ini beside the app overrides
                        # old system settings for GUI AND nested Worker.
                        (app.parent / "settings.ini").write_text("[playback]" + chr(10) + "render_mode=mpv_gl" + chr(10))
                        self.assertEqual(application_data_root(), app.parent)
                        self.assertEqual(
                            bundled_candidate("models/model.pt"),
                            app.parent / "models" / "model.pt",
                        )
                        (app.parent / "settings.ini").unlink()
                        self.assertEqual(application_data_root(), home / "Library" / "Application Support" / "AnnotationReviewer")
            finally:
                os.chdir(original_cwd)


if __name__ == "__main__":
    unittest.main()
