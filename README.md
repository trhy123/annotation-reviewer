# Annotation Reviewer

跨平台 Qt 视频标注审核工具，包含独立打包的 YOLO `DetectionWorker`。程序用于视频播放、标注呈现与编辑、CSV 修改、手工轨迹对齐匹配、检测结果审核及带标注视频导出。

## 主要功能

- 视频播放、暂停、逐帧、跳转和循环播放
- 自动检测框、轨迹、ID、坐标轴及人工轨迹叠加显示
- OpenGL 高性能标注预览，以及 Qt/OpenCV CPU 稳定回退
- 自动标注和手工标注表格浏览、选择、修改和保存
- 手工轨迹与自动轨迹的时空对齐和绑定
- 历史记录、恢复文件和缓存管理
- 调用独立 `DetectionWorker` 加载 Ultralytics YOLO `.pt` 模型
- CPU、NVIDIA CUDA，以及 Apple Silicon MPS 推理
- 使用外部 FFmpeg 导出带标注视频

## 程序结构

```text
AnnotationReviewerSuite-<platform>/
├─ AnnotationReviewer.exe / AnnotationReviewer.app
├─ _internal/                 # Windows/Linux GUI 运行库
├─ DetectionWorker/           # 独立的 YOLO 推理程序及运行库
├─ mpv-dev/                   # Windows 构建自动加入的 libmpv 开发包
├─ settings.ini               # 实际生效并由程序更新的配置
├─ models/
├─ detection_results/
├─ runtime/
└─ BUILD_INFO.json
```

GUI 不包含 PyTorch、Ultralytics、SciPy 或 scikit-image；这些依赖只存在于 `DetectionWorker`。模型加载、显存错误或推理进程退出不会直接破坏 GUI 进程。

架构及后端边界见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

## 视频、OpenCV与标注后端

### 视频播放

- `mpv_gl`：Windows 默认模式，使用 `libmpv-2.dll` 将视频画面输出到 Qt OpenGL 上下文。
- `cpu_frames + FFmpeg`：使用外部 `ffmpeg` 解码帧。
- `cpu_frames + OpenCV`：不依赖外部 FFmpeg 的回退解码路径。

旧的 `mpv_native`（外部 `mpv.exe` 窗口嵌入）实现及其设置入口已从源码删除；发布包不需要 `mpv.exe`。

### OpenCV

Windows、macOS和Linux的GUI与DetectionWorker均安装 `opencv-python-headless`。它可用于 `VideoCapture`、颜色转换、缩放、透视/仿射变换、轨迹栅格化等；“headless”仅表示不提供 `cv2.imshow`、`cv2.namedWindow` 等独立窗口功能，界面由 Qt 提供。

### 标注呈现

- `OpenGL`：高性能预览路径。
- `Qt/OpenCV CPU`：不依赖 CUDA 的稳定回退路径。

旧的 GUI PyTorch/OpenCV-CUDA 栅格叠加实现、设置控件和 `gpu_overlay_engine.py` 已删除。Windows CUDA版本中的“CUDA”只指独立 `DetectionWorker` 使用 CUDA进行YOLO推理。三个平台INI中若仍保留旧的 `overlay_render_mode`、`gpu_overlay`、`gpu_allow_tf32`、`gpu_trail_raster`、`gpu_geometry_primitives`、`gpu_canvas_warp`、`gpu_layer_cache_limit` 或 `playback/mpv_path`，程序会忽略它们，不会覆盖用户现有模板。`overlay_gpu_text`、`overlay_gpu_geometry`、`overlay_gpu_trail` 这三个历史键名仍被沿用，但它们现在只控制 OpenGL 标注子图层，不表示 PyTorch/CUDA。

## 外部组件

### Windows libmpv

Windows构建会从固定地址下载通用x86-64版本：

```text
mpv-dev-x86_64-20260610-git-304426c.7z
```

构建脚本将其解压到发布目录的 `mpv-dev/`，并自动把成品 `settings.ini` 中的 `playback/libmpv_path` 指向实际的 `libmpv-2.dll`。不附带 `mpv.exe`。

### FFmpeg和ffprobe

目前不自动加入发布包，需要用户自行设置：

```ini
[decoder]
ffmpeg_path=ffmpeg.exe
ffprobe_path=ffprobe.exe

[export]
ffmpeg_path=ffmpeg.exe
```

没有 `ffprobe` 时，File页仍可显示由当前视频后端取得的帧数、时长、FPS和分辨率。编码格式探测会尝试回退到OpenCV FourCC；仍无法判断时留空或交给FFmpeg自动选择，不会仅因File页信息读取而中止程序。

没有外部 `ffmpeg` 时：

- `mpv_gl`播放仍可工作；
- `cpu_frames + OpenCV`可作为播放回退；
- FFmpeg解码、DetectionWorker中的FFmpeg解码及视频导出不可用。

## 配置文件

源码包含三个平台模板：

```text
settings.windows.ini
settings.macos.ini
settings.linux.ini
```

构建时只复制对应模板，并改名为发布目录中的 `settings.ini`。直接运行源码时，若不存在 `settings.ini`，程序会按当前系统从模板生成。

`settings.ini`保存外部程序路径、模型路径、解码与渲染模式、窗口布局、表格列宽、标注样式及其他用户设置。删除它相当于重置配置。

## 本地构建

构建工具和依赖清单统一放在 `packaging/`。

### Windows x64

要求：64位Python 3.12，以及可用的7-Zip。

```text
packaging\build_release.cmd
```

默认构建CUDA/CPU兼容的DetectionWorker，并自动下载 `mpv-dev`。CPU-only worker：

```powershell
.\packaging\build_release.ps1 -WorkerFlavor cpu
```

不加入mpv-dev：

```powershell
.\packaging\build_release.ps1 -SkipMpvDev
```

### macOS / Linux

```bash
./packaging/build_release.sh
```

macOS也可运行：

```text
packaging/build_release.command
```

构建过程在项目根目录产生：

```text
.build-envs/     # 可删除的构建虚拟环境
build-output/    # 可删除的PyInstaller中间文件
release/         # 最终目录及ZIP
```

## 自动构建

仓库包含用于维护发布包的GitHub Actions工作流；普通用户无需配置或运行这些工作流。

## 系统兼容性

### Windows

- 64位Windows 10 1809或更新版本
- Windows 11
- 不维护Windows 7、Windows 8.1或32位版本

### macOS

- Apple Silicon：使用 `macOS-arm64` 包
- Intel：使用 `macOS-amd64-Intel` 包
- macOS 13 Ventura或更新版本

### Linux

- x86-64
- 建议Ubuntu 22.04或具有相近/更新glibc的发行版

## 仓库目录

```text
.github/workflows/   GitHub Actions
packaging/           构建脚本、依赖清单和PyInstaller hooks
docs/                架构说明
*.py                 应用程序源码
settings.*.ini       平台默认配置模板
README.md             项目说明
```
