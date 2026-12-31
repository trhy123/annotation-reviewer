# 录制 Annotation Reviewer 操作教程

[English](README.md)

跟随视频教程（[中文](https://www.youtube.com/playlist?list=PLF9Sxh-xSPu4) · [English](https://www.youtube.com/playlist?list=PLC6HEy3K8YdA)）第 9 章操作时，请下载 [LightStudy.zip](LightStudy.zip) 或从对应[发行版](https://github.com/trhy123/annotation-reviewer/releases)下载同名附件，解压后阅读 `LightStudy/README_zh.md`。下文的录制工具仅供制作视频使用。

进入仓库根目录，使用能启动 Reviewer 的 Python 环境，并确认命令行能运行 `ffmpeg` 和 `ffprobe`。录制器会启动独立的 Qt 离屏窗口，记录软件画面、对话框和下拉选项，不录制桌面、麦克风或系统音频。

## 选择输入

| 已有素材 | 建议用法 |
| --- | --- |
| 准备演示打开文件、选择模型、检查和修改等操作 | 用 `--steps` 按顺序操作界面。复杂条件可以用 [record.py](record.py) 中的 `Recorder` 配合 Reviewer API |
| 已经导出的操作包 | 用 `--replay` 在只读回放窗口展示标注变化。包中没有原视频、模型或原来鼠标的移动过程 |
| 只想改字幕、章节标题或键鼠提示 | 用 `--compose` 从干净底片重新合成，不需要再次推理 |
| 以前的 230926 熊蜂短片 | `--video` 配 `--model` 或 `--annotation` 调用 [bumblebee.py](bumblebee.py) 的专用演示。帧号、点位、预期类别都与该短片有关，不能直接套到其他数据 |

## 录制亮色英文界面和中文字幕

先把视频副本放到干净的练习目录，例如 `D:/AR_Lesson/Field01.mp4`。将下面的内容以 UTF-8 保存为同目录下的 `lesson.json`。示例只演示打开视频和定位，不会修改标注。

```json
{
  "steps": [
    {"action":"open_video","path":"Field01.mp4","caption":"先打开原视频。","keys":"Click  ·  Select"},
    {"action":"wait","condition":"video_ready"},
    {"action":"wait","seconds":2},
    {"action":"seek","frame":15,"caption":"查看第 15 帧。","pause_before":0.8},
    {"action":"wait","seconds":2}
  ]
}
```

```powershell
python docs/tutorials/record.py --steps D:/AR_Lesson/lesson.json --output D:/AR_Lesson/lesson.mp4 --language en --light --fps 10 --keep --chapter "第一章　打开视频"
```

`--language en` 控制软件界面语言，标题和字幕直接使用提供的文字。开头有两秒纯色标题。鼠标位置由操作步骤生成。每步的 `keys` 是左上角的半透明黑底提示，需要与真实动作一致。程序不会监听系统键盘。省略 `--output` 只执行操作，仍会产生步骤指定的写入。

## 修改成片

保留同一目录中的 `lesson.clean.mp4` 和 `lesson.timeline.json`。前者保留窗口画面，后者的 `chapter` 是标题，`events` 逐项记录字幕、提示、光标坐标和按下状态。事件帧号从底片的第 0 帧开始，不含片头。复制 JSON 修改文字时，保留 `clean` 指向原底片，再选一个新的输出名。

```powershell
python docs/tutorials/record.py --compose D:/AR_Lesson/lesson.timeline.json --output D:/AR_Lesson/revised.mp4
```

改界面语言、控件状态、鼠标悬停效果或实际操作时，需要重录相应片段。录制器用独立的 Qt 选择器展示脚本指定的文件。某些受保护的输入对话框不会出现在视频里。发布前请检查窗口标题、路径、最近使用记录、表格、状态栏和字幕。只分享审核过的成片。

### 为配音调整停顿

保留 `*.clean.mp4` 和同目录下的时间轴副本。可在副本中为静止画面增加 `"holds": [[163, 0.8, 1.8], [331, 0.8, 0.3]]`。每项依次为干净底片中的起始帧（从 0 开始，不含片头）、原停顿秒数、目标秒数。省略第三项时保留原时长。此例在 10 fps 下先延长 1 秒，再缩短 0.5 秒。停顿须按原帧排序、互不重叠，避开点击、弹窗和字幕变化。使用上面的 `--compose` 命令输出新文件。后续操作与画面内字幕、光标一起移动，单独导出的配音和字幕文件需要使用新的时间点。

## 处理长任务与确认框

- 步骤按顺序执行，每步等待新任务结束。单步 `timeout` 默认 120 秒，长时间推理需按设备调整。失败、取消或超时会停止后续步骤，已写出的文件保留。
- 脚本支持 UTF-8 JSON 或 YAML，后者需要 PyYAML。路径相对于脚本目录。通过 Reviewer 的 `controls` 查控件名。下拉框序号从 0 开始，源视频帧号从 1 开始，画面坐标使用原图像素。
- 可用 `select_tab`、`set`、`click`、`canvas`、`call` 和 `wait`。需要保持窗口打开的步骤用 `wait_for: dialog_open`。可处理的确认框应在触发步骤中写明 `confirm` 的准确 `title`、`choice` 和必要的 `contains`。示例见[英文说明](README.md)。
- 回放包可以直接打开，也可以另录为窗口演示。第 0 步是初始状态。

```powershell
python -m app.launch --replay D:/AR_Lesson/edits.zip --replay-step 1 --replay-play
python docs/tutorials/record.py --replay D:/AR_Lesson/edits.zip --output D:/AR_Lesson/replay.mp4
```
