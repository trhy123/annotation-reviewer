# Annotation Reviewer

跨平台 Qt 视频标注审核工具，包含独立打包的 YOLO `DetectionWorker`。程序用于视频播放、标注呈现与编辑、CSV 修改、手工轨迹对齐匹配、检测结果审核及带标注视频导出。

## 主要功能

- 视频播放、暂停、逐帧、跳转和循环播放
- 自动检测框、轨迹、ID、坐标轴及人工轨迹叠加显示
- OpenGL 高性能标注预览，以及 Qt/OpenCV CPU 稳定回退
- 自动标注和手工标注表格浏览、选择、修改和保存
- 手工轨迹与自动轨迹的时空对齐和绑定
- 历史记录、恢复文件和缓存管理
- 调用外部 `DetectionWorker` 加载 Ultralytics YOLO `.pt` 模型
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

GUI 不包含 PyTorch、Ultralytics、SciPy 或 scikit-image；这些依赖只存在于 `DetectionWorker`。因此检测进程的启动、退出或显存错误不会直接破坏 GUI 进程。

架构及后端边界见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

## 视频与标注后端

### 视频播放

- `mpv_gl`：Windows 默认模式，使用 `libmpv-2.dll` 向 OpenGL 输出视频画面。
- `cpu_frames + FFmpeg`：使用外部 `ffmpeg` 解码帧。
- `cpu_frames + OpenCV`：不依赖外部 FFmpeg 的回退解码路径。

旧的 `mpv_native` 窗口嵌入模式不作为正式支持模式。

### 标注呈现

- `OpenGL`：高性能预览路径。
- `Qt/OpenCV CPU`：不依赖 CUDA 的稳定回退路径。

当前发布版 GUI 不打包 PyTorch，因此旧的 GUI CUDA 栅格叠加代码不作为可选发布模式。Windows CUDA 版本中的“CUDA”指 `DetectionWorker` 使用 CUDA 进行 YOLO 推理。

## 外部组件

### Windows libmpv

Windows 构建会在编译时从固定地址下载通用 x86-64 版本：

```text
mpv-dev-x86_64-20260610-git-304426c.7z
```

构建脚本将其解压到发布目录的 `mpv-dev/`，并自动把 `settings.ini` 中的 `playback/libmpv_path` 指向实际的 `libmpv-2.dll`。不附带 `mpv.exe`。

### FFmpeg 和 ffprobe

目前不自动加入发布包，需要用户自行设置：

```ini
[decoder]
ffmpeg_path=ffmpeg.exe
ffprobe_path=ffprobe.exe

[export]
ffmpeg_path=ffmpeg.exe
```

没有 `ffprobe` 时，File 页仍可显示由当前视频后端获得的帧数、时长、FPS 和分辨率。编码格式探测会尝试回退到 OpenCV FourCC；仍无法判断时交给 FFmpeg自动选择，不会因为 File 页信息显示而直接报错。

没有外部 `ffmpeg` 时：

- `mpv_gl` 播放仍可工作；
- `cpu_frames + OpenCV` 可作为播放回退；
- FFmpeg 解码、检测中的 FFmpeg 解码及视频导出不可用。

## 配置文件

源码包含三个平台模板：

```text
settings.windows.ini
settings.macos.ini
settings.linux.ini
```

构建时只复制对应模板，并改名为发布目录中的 `settings.ini`。直接运行源码时，若不存在 `settings.ini`，程序会按当前系统从模板生成。

`settings.ini` 保存外部程序路径、模型路径、解码与渲染模式、窗口布局、表格列宽、标注样式及其他用户设置。删除它相当于重置配置。

## 本地构建

构建工具和依赖清单统一放在 `packaging/`。

### Windows x64

要求：64 位 Python 3.12，以及可用的 7-Zip。

```text
packaging\build_release.cmd
```

默认构建 CUDA/CPU 兼容的 DetectionWorker，并自动下载 `mpv-dev`。CPU-only worker：

```powershell
.\packaging\build_release.ps1 -WorkerFlavor cpu
```

不加入 mpv-dev：

```powershell
.\packaging\build_release.ps1 -SkipMpvDev
```

### macOS / Linux

```bash
./packaging/build_release.sh
```

macOS 也可运行：

```text
packaging/build_release.command
```

构建过程在项目根目录产生：

```text
.build-envs/     # 可删除的构建虚拟环境
build-output/    # 可删除的 PyInstaller 中间文件
release/         # 最终目录及 ZIP
```

## GitHub Actions

工作流位于 `.github/workflows/build.yml`，只通过 **Actions → Build release bundles → Run workflow** 手动触发。可分别选择：

- Windows x64 CUDA/CPU
- Windows x64 CPU-only
- macOS Apple Silicon arm64
- macOS Intel x86-64
- Linux x86-64 CPU

同一分支的新任务会取消仍在运行的旧任务。构建产物作为 Actions Artifacts 保存 60 天；当前工作流不会自动创建 GitHub Release。

## 系统兼容性

### Windows

- 64 位 Windows 10 1809或更新版本
- Windows 11
- 不维护 Windows 7、Windows 8.1或32位版本

GitHub 的 `windows-2025` 只是构建环境标签，不代表程序只能在该系统运行。

### macOS

- Apple Silicon：`macOS-arm64` 包
- Intel：`macOS-amd64-Intel` 包
- 当前依赖目标为 macOS 13 Ventura或更新版本

2020款 MacBook Air 包括 Intel 和 M1 两种型号：Intel款使用 Intel包，M1款使用 arm64包。若系统低于 macOS 13，程序可能被系统直接拒绝启动，或在加载 Qt/Python原生库时提示需要更高版本；不保证仅部分功能失效后仍可运行。

### Linux

- x86-64
- 建议 Ubuntu 22.04或具有相近/更新 glibc 的发行版

## 仓库目录

```text
.github/workflows/   GitHub Actions
packaging/           构建脚本、依赖清单和 PyInstaller hooks
docs/                架构说明
*.py                 应用程序源码
settings.*.ini       平台默认配置模板
README.md             项目说明
```
