# Recording a Reviewer tutorial

Run these examples from the repository root with the Reviewer Python environment and FFmpeg on PATH. Choose new output names. The recorder opens a Qt window on the offscreen platform and captures its contents and dialogs. It adds a cursor and Chinese captions and records no desktop or audio.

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
