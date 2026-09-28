# Interactive postprocessing lab (experimental)

The lab shows final postprocessed boxes on the existing video canvas. It never
edits the open reviewed annotations. No YOLO inference runs in the lab.

## Workflow

1. Open the video, then Detection → Choose raw. A relocated copy can be used
   only after byte-content verification against the recorded source.
2. Open Settings, enable **Lab (read-only)**. The initial window is ten seconds
   around the current frame, clipped to committed cache frames.
3. Choose a preset or edit the exposed parameters. Valid changes trigger a
   fresh local replay after 500 ms. **Manual Update** performs the same request.
   New edits cancel older requests. A stale result remains visible with a warning
   until the newest request succeeds.
4. Use **Raw / A / B** at the same player frame. B is the newest result; **Pin B
   to A** fixes a comparison baseline. The last five successful results can be
   recalled with their configurations during the current session. Zoom and pan
   use the existing player. Click a box for source detection ordinal, matching
   path and rejected candidates. Review operations are disabled in this layer.
   Clicking a Raw box also shows B's rejection/suppression diagnostics, marked
   with its config hash and stale state; missing output is not counted as a fix.
5. **Full Verify** runs the entire committed cache and the normal final cleanup
   path. It immediately displays the final preview and creates a separate CSV.
6. **Load result** is optional for viewing; use it only to import the result into
   the normal annotation editor. Save existing unsaved edits first. Disable Lab
   to return to the currently loaded reviewed annotations without importing.

All new widgets reject mouse-wheel value changes and have tooltips. Preferences
are stored in settings.ini. The selected raw cache is video-scoped, not a global
default. Enabling the lab does not silently change the saved preset.

## Local versus full scope

Local replay starts at least 15 seconds before the selected window, enlarged
for configured identity-memory duration, and ends two seconds after it. Only
the selected window is shown. This is **approximate**: identities and final
cleanup can differ from full-video processing. Each request resets all tracking
state. Only raw input and image-derived features are reused.

Full Verify is exact over the committed cache range. It does not infer missing
upstream frames. The CSV and preview share final postpasses and canonical CSV
rounding/order. Original floating-point detection geometry remains in the raw
cache; diagnostic coordinate adjustments are recorded before CSV rounding.

## Precision first preset

This is an opt-in experiment, not an established accuracy improvement. It:

- preserves observed box coordinates instead of smoothing them or resizing
  drop-relinked observations;
- rejects ambiguous identity continuations, including raw-ID continuation;
- disables gap recovery, missing-position hold, interpolation and overlap-ID
  reuse by default;
- retains normal adjacent-frame matching, class protections, confirmation and
  duplicate/ghost postpasses.

The **gap_recovery** master switch controls all cross-missing-frame identity
continuations. General relink alone is not the master switch. When the master is
enabled, ordinary short-gap/raw-ID continuation still operates; drop, static,
hornet and general/global recovery retain their own subordinate switches.
Position hold and interpolation can be disabled independently from association.

Rejecting uncertain identity links increases fragmentation. Raw detector
duplicate boxes are not proof of duplicate identity consumption. The diagnostic
checks distinguish `(frame, det_index)` reuse from merely overlapping boxes.

## Performance and output

The persistent worker owns one raw input snapshot. It caches image-derived blur,
phase-motion and lossless ROI pixels, with exact geometry/expansion keys and
decoder/video/version identity. It never reuses prior tracking state. Full-frame
decode caching is bounded to 512 MiB; feature SQLite is capped at 2 GiB and falls
back to exact uncached computation if full. New previews never write per-frame
temporary CSVs. The feature cache is rebuildable; original raw caches are not.

Output directory: selecting `实验5/csv` as detection output makes the lab use
the sibling `实验5/postprocess_lab`. Every run gets its own directory. It includes
`preview.sqlite`, `result.json`, and for Full Verify a compatible CSV plus JSON
sidecar with effective config and provenance. Existing reviewed files are never
overwritten by replay. CLI and GUI use the same ReplayService and engine.

## Validation commands

Use the project's Python environment with OpenCV, PySide6 and existing inference
dependencies. No model weights are loaded for these replay tests.

```powershell
python -B -m unittest discover -s tests -p 'test_postprocess_lab*.py' -q
python -B -m unittest discover -s tests -p 'test_detection*.py' -q
python -B -m unittest discover -s tests -p 'test_raw_detection_cache.py' -q
python -B postprocess_lab_audit.py --boutlist <boutlist.csv> --output <实验5/postprocess_lab>
python -B postprocess_lab_validate.py --audit <audit.json> --output <postprocess_lab> --action eof
python -B postprocess_lab_validate.py --audit <audit.json> --output <postprocess_lab/ablation> --action ablation --split tune
python -B postprocess_lab_cli.py --audit <audit.json> --video-index 0 --start 1 --end 500 --compare --output <postprocess_lab>
```

The audit resolves original generated CSV+sidecar independently of later
reviewed CSVs. Its anomaly flags are candidates for inspection, not truth labels.
Do not run holdout tuning or claim an overall identity accuracy from these
counts. The independent holdout is reserved until a configuration is frozen.

## Known validation limits

Native OpenGL/MPV playback, interval looping, pan/zoom preservation and all
manual-track UI interactions still require a real-window smoke test. Offscreen
Qt tests alone do not establish these behaviors. The five-second P95 hot-preview
target is not yet met on dense cases. Parameter/identity quality must be judged
on actual representative trajectories, not smooth appearance or ID counts.

Measured dense-video hot P95 (five repeats): 7.74 s for the first ten seconds;
14.46 s for a middle ten-second interval including 15-second preroll. Cold
feature runs were 26.78 s and 65.72 s respectively, excluding Python import and
using an existing timestamp index. Canonical prefix output matched pre-lab
559dc2b exactly. Full 51-video candidate validation and held-out identity review
remain pending; precision_first is experimental, not a recommended default.
