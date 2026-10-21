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
                     patch.dict(os.environ, {"HOME": str(home)}):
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
