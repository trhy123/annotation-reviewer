# 19 Reproducible analysis and edit replay

[Return to the main contents](00_Annotation_Reviewer_User_Manual.md)

## 19.1 Contents and scope

Finish the current edit and open **File → Script**. Click **Export** to use the displayed ranges, all IDs and classes, the current **Scale**, Camera and timing, and a new ZIP file beside the project by default. Edits already applied in the editor are included even if unsaved. Uncommitted tool previews are excluded. Wait for picture indexing to finish if the editor cannot yet map the edited pictures to source frames. See [Video Ch. 8, Lesson 01 · 00:03](https://www.youtube.com/watch?v=PBQZhfKY66g&t=3s).

- Choose an unused path for **New ZIP or folder**. Export leaves the open project and its save state unchanged.
- **Source frames** are one-based and inclusive. Check the prefilled analysis ranges or enter, for example, `100-180,220-300`. **Use selection** fills in the selected track IDs. A blank ID or class field includes all values. Separate values with commas.
- **Reviewed annotations** runs the analysis from the current snapshot. All three modes use this same snapshot.
- **Replay edit commands** additionally checks the available changes in order. Leave **Interpolation** on **Automatic** unless you know which rule the editor used. Legacy keeps inactive rows. Current can fill an inactive gap when overwriting is off.
- **Replay saved changes** checks changes between SQLite saves. Save first to include recent edits in the journal. Otherwise they appear only in the reviewed snapshot. Both replay modes may include earlier positions. Use a reviewed-only package when these must stay private.
- The default outputs are the trajectory table, individual summary, trajectory plot and event intervals. Pairwise distances can be large. Select the speed plot only when experimental time is verified. Enable extrapolation only if appropriate for the calibration.
- Keep **Generate reference results for verification** selected for a self-checking package. Cancelling a running export discards the temporary files once the worker stops.

## 19.2 Import and step through edits

Use **Import and replay** in the same window, select the ZIP file or the folder containing `manifest.json` and click **Import**. You can leave the current project open or start without a video. Chapter 22 covers starting annotations, browsing changes and interpreting results.

Choose **Replay edit commands** at export to inspect individual edits. Step 0 shows the initial state. Step through the changes or play them. **Export comparison** saves a before-and-after video. The package omits video, weights and pointer movements. Extract the archive before running its analysis scripts.

Step numbers follow edit order. Frame numbers identify video positions. One edit can affect many frames. Choose the edit first, then move through its affected frames and compare the same animal’s ID and position on both sides. See [Video Ch. 8, Lesson 02 · 01:36](https://www.youtube.com/watch?v=PBQZhfKY66g&t=96s).

![Fig 19-1](../figures/Fig_19-1_replay-third-step.png)\
*Fig 19-1 Inspect the before and after views for step 3. Nearby steps share a timeline label.*

## 19.3 Launch options and verification reports

To start playback at step 1 from the source checkout, run the following command. Omit `--replay-play` to start paused. Keep replay separate from project and review queue arguments.

```console
python -m app.launch --replay "D:/practice/edits.zip" --replay-step 1 --replay-play
```

See [Section 22.7](22_Output_Data_Analysis_Guide.md#227-run-and-verify-a-script) for a complete example and the meaning of the replay report.
