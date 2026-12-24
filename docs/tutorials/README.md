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
