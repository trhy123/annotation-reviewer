# Annotation Reviewer

Cross-platform Qt annotation-review GUI with a separately packaged YOLO detection worker.

## Release layout

```text
AnnotationReviewerSuite-<platform>/
├─ AnnotationReviewer[.exe|.app]   # GUI bundle
├─ _internal/                      # Windows/Linux GUI runtime
├─ DetectionWorker/                # independent compiled inference bundle
├─ settings.ini                    # always beside the GUI/app
├─ models/                         # external .pt model location
├─ detection_results/
└─ runtime/
```

The GUI keeps video playback, OpenGL/Qt annotation display, table interaction,
annotation editing, manual-track alignment, CSV modification and annotated-video
export. PyTorch, Ultralytics, SciPy and scikit-image are confined to
`DetectionWorker`.

## One-click Windows build

Install 64-bit Python 3.12, then double-click `build_release.cmd`. The script
creates two clean virtual environments, installs
the minimum GUI and worker dependency sets, packages both with PyInstaller
`onedir`, validates both executables, and creates a ZIP in `release/`.

The default Windows worker uses the official CUDA PyTorch wheel and also supports
CPU fallback. Run this for a CPU-only worker:

```powershell
.\build_release.ps1 -WorkerFlavor cpu
```

## macOS/Linux build

Run `build_release.command` on macOS or `./build_release.sh` in a terminal. The
same unified source is used; platform-specific defaults are selected at build
time. macOS defaults to `cpu_frames`, Qt raster display and CPU export, while the
worker selects MPS when available and otherwise CPU.

## Settings files

`settings.windows.ini`, `settings.macos.ini`, and `settings.linux.ini` are source
templates. A build copies only the matching template into the release as the
active `settings.ini`. When running the source directly, the application creates
`settings.ini` from the current platform template on first launch. The generated
`settings.ini` stores both paths and user-adjusted interface settings and is not
committed to Git.

## External components

These are deliberately not embedded. Configure them in `settings.ini`:

```ini
[detection]
worker_path=DetectionWorker/DetectionWorker.exe
model_path=models/model.pt

[decoder]
ffmpeg_path=ffmpeg.exe
ffprobe_path=ffprobe.exe

[playback]
mpv_path=mpv.exe
libmpv_path=libmpv-2.dll

[export]
ffmpeg_path=ffmpeg.exe
```

Use the native filename/path on macOS or Linux. Windows binaries cannot run on
those systems.

## GitHub Actions

`.github/workflows/build.yml` builds Windows amd64 and macOS Apple Silicon
artifacts on native GitHub-hosted runners. The macOS artifact is zipped with
`ditto` so executable permissions, framework links and app metadata are kept.
