# Packaging refactor

- Split the program into independent GUI and `DetectionWorker` processes; the GUI
  no longer imports or embeds the detection engine, Ultralytics or PyTorch.
- Moved CUDA/MPS/CPU device probing into the worker and added `--probe-device`.
- A CUDA worker supports both CUDA and CPU at runtime; macOS supports MPS/CPU.
- Removed the legacy PyTorch/OpenCV-CUDA GUI raster path from the supported UI.
  Retained OpenGL is the accelerated path; Qt/OpenCV CPU is the stable fallback.
- Removed `mpv_native` from selectable modes. Supported playback modes are
  `mpv_gl` and `cpu_frames`; macOS defaults to `cpu_frames`.
- Added native DLL/dylib/so discovery for libmpv and platform-specific FFmpeg
  hardware acceleration choices.
- Added explicit external `ffprobe_path` configuration and passed it through the
  GUI, decoder and detection worker.
- Made settings, models, output and runtime directories suite-root-relative.
- Replaced Nuitka onefile/full builds with two PyInstaller onedir bundles to
  avoid self-extraction and the very large linked GUI executable.
- Added separate clean build environments and a post-install cleanup that keeps
  only `opencv-python-headless` in the worker environment.
- Added Windows one-click scripts, native macOS/Linux scripts, platform settings,
  smoke tests, build metadata, and GitHub Actions workflows.
