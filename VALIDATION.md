# Validation performed in the preparation environment

Completed:

- AST parsing and `compileall` for every Python module.
- INI parsing and required-key checks for Windows, macOS, Linux and source
  settings profiles.
- GitHub Actions YAML parse check.
- Linux/offscreen PySide6 import and `MainWindow` construction.
- Confirmed supported render-mode list and disabled GUI CUDA-overlay flags.
- Imported `detection_engine` with Ultralytics available.
- Ran `DetectionWorker --probe-device --device cpu` successfully.
- Ran `build_release.py --plan` successfully.

Not completed in this Linux container:

- Native Windows amd64 package build and interactive GUI/video test.
- Native macOS package build and interactive GUI/video test.
- Real YOLO inference, because no model/video sample was included.

The build script itself performs packaged GUI and worker smoke tests after every
native build. Functional validation with representative video, CSV, manual-track
and model files remains necessary before treating a release as final.
