# Recording a Reviewer tutorial

[中文说明](README_zh.md)

To follow Chapter 9 of the [English video tutorial](https://www.youtube.com/playlist?list=PLC6HEy3K8YdA), download [LightStudy.zip](LightStudy.zip) here or from the matching [Release](https://github.com/trhy123/annotation-reviewer/releases). Extract it and open `LightStudy/README.md`. The recorder below is only for making videos.

Run these examples from the repository root with the Reviewer Python environment and FFmpeg on PATH. Choose new output names. The recorder opens a Qt window on the offscreen platform and captures its contents and dialogs. It can add a cursor, input badges and captions in the language of the supplied text. It records no desktop or audio.

Recorded dialogs have a rounded border and shadow. The recorder uses an isolated Qt picker for `open_video`, `open_annotation`, the inference model and output directory, and the script ZIP destination. Only the scripted item and its parent path are shown. A new ZIP name is typed in its destination folder. The usual Reviewer API applies the result. Native dialogs and private windows remain unavailable to remote control.

## Record the 230926 practice clip

Use the 300-frame practice video and the matching three-point model. The example edits two points on frame 15 for demonstration. Keep the resulting SQLite copy separate from research data.

```powershell
python docs/tutorials/record.py --video "D:\practice\230926.avi" --model "D:\practice\best_front.pt" --output "D:\practice\demo.mp4"
```

Use `--annotation "D:\practice\inference.sqlite"` in place of `--model` to start with a completed inference. The script writes a working SQLite copy, an edit ZIP, and a separate annotated video next to the window recording. For a different clip, adjust the frame numbers, coordinates and expected points in [bumblebee.py](bumblebee.py).

## Review an existing package

```powershell
python -m app.launch --replay "D:\practice\demo.zip" --replay-step 1 --replay-play
python docs/tutorials/record.py --replay "D:\practice\demo.zip" --output "D:\practice\comparison_window.mp4"
```

The launcher also accepts an unpacked package directory. Step 0 is the initial state. Omit `--replay-play` to open paused. The package records annotation changes, settings and verification data. It has no cursor movements, original video or model weights. In **File → Script → Import and replay**, **Export comparison** saves the side-by-side changes without the rest of the window.

## Run a sequence of interface actions

Use a trusted UTF-8 JSON or YAML file (YAML requires PyYAML). Supply a new MP4 name to record the window, simulated title bars, combo lists and captions at 20 fps. Omit `--output` to execute once without encoding or cursor animation.

```powershell
python docs/tutorials/record.py --steps D:/practice/points.yaml --output D:/practice/points.mp4
python docs/tutorials/record.py --steps D:/practice/points.yaml
```

Example for the first frame of the 230926 practice clip. Put the YAML next to the video. Choose a different save name before repeating this example.

```yaml
steps:
  - {action: open_video, path: 230926.avi}
  - {action: wait, condition: video_ready}
  - {action: select_tab, name: Tracking}
  - {action: set, control: tracking.track_id, value: '22'}
  - {action: set, control: tracking.box_mode, value: 4, caption: Points with automatic box}
  - {action: click, control: tracking.point_set}
  - {action: set, control: tracking.point_names, value: 'head, thorax, abdomen'}
  - {action: click, control: tracking.set_names}
  - {action: click, control: tracking.point_set}
  - {action: set, control: tracking.auto_next, value: false}
  - {action: canvas, points: [[356,575]], modifiers: [alt]}
  - {action: canvas, points: [[415,547]], modifiers: [alt]}
  - {action: canvas, points: [[477,468]], modifiers: [alt]}
  - {action: click, control: tracking.finish}
  - {action: call, operation: save_as, params: {path: QuickTrack.sqlite}}
```

Paths are relative to the steps file. Use the shared Reviewer `controls` discovery names and zero-based combo indices. Video frames start at 1. Canvas coordinates use source pixels. Other actions include `open_annotation`, `seek` with `frame`, `control` with `verb` and `value`, and `wait` with `seconds`. The `call` action uses an existing Reviewer operation and its parameters.

Steps run in order. Each waits for new Reviewer jobs and busy operations to finish. Set `timeout` in seconds per step (default 120). A failed job, exception or timeout stops the sequence at that step. Earlier successful writes remain on disk. An action that opens a dialog needs `wait_for: dialog_open`, including subsequent actions that keep it open. For a supported confirmation prompt use `confirm` on the triggering step with the exact localized `title`, `choice` and an optional `contains` message fragment. Other wait conditions include `video_ready`, `frame_rendered`, `inference_completed`, `tracking_stopped` and `idle`. A sequence controls the application. A replay ZIP describes completed annotation edits and uses the separate `--replay` option.


## Record a light English lesson and keep the source footage

Run from the repository root with FFmpeg and FFprobe on PATH. Use a neutral practice directory and an isolated copy of each project. Start with a short trusted steps file.

```powershell
python docs/tutorials/record.py --steps D:/AR_Lesson/lesson.json --output D:/AR_Lesson/lesson.mp4 --language en --light --fps 10 --keep --chapter "01    Open a field video"
python docs/tutorials/record.py --compose D:/AR_Lesson/lesson.timeline.json --output D:/AR_Lesson/revised.mp4
```

With `--keep` the first pass writes `lesson.clean.mp4` and `lesson.timeline.json`. The second pass draws the pointer, captions and optional input badge. A nonempty `chapter` adds a two-second title card. The event frame numbers are zero-based in the clean recording. Copy the JSON to translate captions and keep the `clean` filename unchanged. Use a new output name for every render. The recording retains the actual interface language, pointer hover effects and window contents, so a change there requires another capture. Use `--bumblebee` for a steps-based exercise with that model class.

Each step accepts `caption`, `keys` (a short author-supplied badge such as `Ctrl + Wheel`) and `pause_before` in seconds. Show only gestures the action actually performs. The recorder does not log system keystrokes. Review the clean master for names, embedded paths, file dialogs and project text before sharing. Failed captures may leave partial masters for diagnosis.

### Adjusting pauses for narration

Keep the clean MP4 and a copy of its timeline in the same folder. Add `"holds": [[163, 0.8, 1.8], [331, 0.8, 0.3]]` to the copy for static intervals. Each entry specifies the zero-based start frame in the clean recording before titles, the original duration in seconds and the optional desired duration. At 10 fps this example adds one second and then removes half a second. Use ordered, non-overlapping intervals without clicks, dialogs or caption changes. Compose to a new file with `--compose`. The recorded actions, pointer and embedded captions shift together. Update external narration and subtitle timings separately.
