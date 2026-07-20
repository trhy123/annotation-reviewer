# Annotation Reviewer architecture

## Process boundary

The release contains two independent PyInstaller `onedir` applications.

```text
AnnotationReviewer GUI
        │ command-line arguments, progress output and result files
        ▼
DetectionWorker
```

The GUI owns video review, annotation display/editing, manual-track matching, CSV operations and export orchestration. `DetectionWorker` owns PyTorch, Ultralytics YOLO, tracking, SciPy/scikit-image processing and device selection. This boundary keeps PyTorch out of the interactive process and isolates inference failures.

## Video backends

### mpv_gl

`libmpv` decodes video and renders into the Qt OpenGL context. The annotation renderer draws retained OpenGL primitives over the video surface. Windows releases bundle a pinned generic x86-64 `mpv-dev` package and set `playback/libmpv_path` automatically.

### cpu_frames

Decoded frames are transferred into application memory. The decoder can be:

- external FFmpeg;
- OpenCV `VideoCapture` as a fallback.

This path feeds Qt/OpenCV raster display and export processing without requiring libmpv.

The former external `mpv.exe`/named-pipe/window-embedding `mpv_native` implementation has been removed, including its UI and runtime paths.

## OpenCV

Both packaging environments install `opencv-python-headless` on Windows, macOS and Linux. The GUI uses it for video-frame fallback, color conversion, geometry transforms and CPU raster work; the worker uses it during decoding and analysis. Qt supplies the application windows, so OpenCV highgui functions are neither required nor packaged.

## Annotation rendering

### OpenGL

The preferred preview path. Boxes, trails, text and other primitives are submitted to the retained OpenGL renderer. It does not require PyTorch.

### Qt/OpenCV CPU

The stable fallback. Overlay pixels and geometry are generated in CPU memory and displayed through Qt raster facilities.

The former GUI PyTorch/OpenCV-CUDA raster compositor has been removed from the source, together with its settings controls and compatibility shim. CUDA in a Windows CUDA release refers only to `DetectionWorker`.

## Detection devices

- Windows CUDA worker: CUDA when available, with CPU fallback supported by the same PyTorch build.
- Windows CPU worker: CPU-only PyTorch package.
- Apple Silicon worker: MPS when available, otherwise CPU.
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

The build copies one template as the active `settings.ini`. Runtime paths are resolved relative to the release root unless an absolute path is supplied. The retired `overlay_render_mode`, `gpu_overlay`, `gpu_allow_tf32`, `gpu_trail_raster`, `gpu_geometry_primitives`, `gpu_canvas_warp`, `gpu_layer_cache_limit`, and `playback/mpv_path` keys may remain in user templates but are ignored. The legacy-named `overlay_gpu_text`, `overlay_gpu_geometry`, and `overlay_gpu_trail` keys are still active; they now control retained OpenGL sublayers and do not imply PyTorch/CUDA.

Active external-path keys include:

```text
detection/worker_path
detection/model_path
decoder/ffmpeg_path
decoder/ffprobe_path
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
