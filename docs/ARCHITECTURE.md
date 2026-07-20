# Annotation Reviewer architecture

## Process boundary

The release contains two independent PyInstaller `onedir` applications.

```text
AnnotationReviewer GUI
        │ command-line arguments, progress output and result files
        ▼
DetectionWorker
```

The GUI owns video review, annotation display/editing, manual-track matching, CSV operations and export orchestration. `DetectionWorker` owns PyTorch, Ultralytics YOLO, tracking, SciPy/scikit-image processing and accelerator selection.

This boundary keeps the GUI package smaller and isolates model-loading or accelerator failures from the interactive process.

## Video backends

### mpv_gl

`libmpv` decodes video and renders into the Qt OpenGL context. The annotation renderer draws OpenGL primitives over the retained video surface. Windows releases bundle a pinned generic x86-64 `mpv-dev` package and set `playback/libmpv_path` automatically.

### cpu_frames

Decoded frames are transferred into application memory. The decoder can be:

- external FFmpeg;
- OpenCV `VideoCapture` as a fallback.

This path can feed Qt/OpenCV raster display and export processing without requiring libmpv.

### mpv_native

The historical external `mpv.exe` window-embedding implementation remains legacy code only and is not exposed as a supported release mode.

## Annotation rendering

### OpenGL

The preferred preview path. Boxes, trails, text and other primitives are submitted to the OpenGL renderer. It does not require PyTorch CUDA.

### Qt/OpenCV CPU

The stable fallback. Overlay pixels and geometry are generated in CPU memory and displayed through Qt raster facilities.

### Legacy CUDA raster routines

Some source-level routines remain for historical compatibility, but the packaged GUI deliberately excludes PyTorch. They are not exposed as a supported mode. CUDA in the Windows CUDA release refers to the external DetectionWorker.

## Detection devices

- Windows CUDA worker: CUDA when available, CPU fallback supported by the same PyTorch build.
- Windows CPU worker: CPU-only PyTorch package.
- Apple Silicon worker: MPS when supported, otherwise CPU.
- Intel macOS worker: legacy PyTorch 2.2.2 CPU stack.
- Linux worker: CPU in the current workflow.

Device probing is performed by `DetectionWorker --probe-device`; the GUI does not import PyTorch.

## Configuration

Platform templates live in the repository root:

```text
settings.windows.ini
settings.macos.ini
settings.linux.ini
```

The build copies one template as the active `settings.ini`. Runtime paths are resolved relative to the release root unless an absolute path is supplied.

Important external-path keys:

```text
detection/worker_path
detection/model_path
decoder/ffmpeg_path
decoder/ffprobe_path
playback/mpv_path
playback/libmpv_path
export/ffmpeg_path
```

## Packaging

The build implementation is in `packaging/build_release.py`. It:

1. creates separate clean Python 3.12 virtual environments for GUI and worker;
2. installs only the dependency set required by each process;
3. builds two PyInstaller `onedir` bundles;
4. combines them into one release suite;
5. downloads and extracts the pinned Windows mpv-dev package;
6. updates the active Windows `settings.ini` with the discovered libmpv path;
7. runs GUI and worker smoke tests with a 60-second timeout;
8. writes `BUILD_INFO.json` and optionally creates a ZIP.

The temporary `.build-envs/` and `build-output/` directories are disposable. GitHub Actions invokes the same build script used for local builds.
