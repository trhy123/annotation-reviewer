Annotation Reviewer deployment
==============================

The release is deliberately split into two fully self-contained onedir bundles:

1. AnnotationReviewer: Qt GUI, OpenGL/Qt overlay rendering, video playback,
   annotation editing, manual-track matching, CSV editing and video export.
   It does not contain PyTorch, Ultralytics, SciPy or scikit-image.
2. DetectionWorker: YOLO inference and tracking. It contains PyTorch and the
   scientific dependencies and is launched as a separate process.

The three `settings.<platform>.ini` files are build-time templates. The build
copies the matching template into the release under the active name
`settings.ini`. That active file stays beside AnnotationReviewer.exe on
Windows/Linux, or beside AnnotationReviewer.app on macOS. It stores external
tool paths as well as user-adjusted application settings. Models, FFmpeg,
ffprobe, mpv and libmpv remain external. The default worker path points to the
DetectionWorker subfolder.

Windows local build
-------------------
Install 64-bit Python 3.12, then run build_release.ps1. The default CUDA worker
also supports CPU fallback. Use `-WorkerFlavor cpu` for a smaller CPU-only worker.

macOS/Linux local build
-----------------------
Install Python 3.12 and run ./build_release.sh on that native platform. macOS
uses cpu_frames and Qt raster defaults; the worker auto-selects MPS when the
installed PyTorch wheel and hardware support it, otherwise CPU.

External tools
--------------
Put the tools wherever desired and edit settings.ini. Windows examples are
ffmpeg.exe, ffprobe.exe, mpv.exe and libmpv-2.dll. macOS/Linux require their own
native executables/libraries; Windows binaries cannot be reused.

Removed legacy modes
--------------------
The GUI no longer ships the slower PyTorch/OpenCV-CUDA raster overlay path.
Retained OpenGL remains the accelerated preview/export path and Qt/OpenCV CPU is
the stable fallback. The defective legacy mpv_native mode is no longer exposed;
supported playback modes are cpu_frames and mpv_gl.

Configured external-path keys
-----------------------------
Use detection/model_path, detection/worker_path, decoder/ffmpeg_path,
decoder/ffprobe_path, playback/mpv_path, playback/libmpv_path and
export/ffmpeg_path. Relative values are resolved from the release root.
