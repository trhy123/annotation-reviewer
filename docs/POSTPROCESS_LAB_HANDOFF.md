# Postprocess lab implementation handoff — 2026-09-28

## Repository safety

Authoritative source: E:/实验课题-王天一/胡蜂的诱捕行为/胡蜂蜜蜂实时距离/模型与检测程序/annotation_reviewer_gui/annotation-reviewer-main

Development checkout: postprocess-lab-work. Original was rechecked clean at
559dc2b1c9e0dd2771039a5afd42c998cf904565 before integration. Ignored settings.ini
must not be overwritten. The historical detection-work checkout is unrelated,
dirty work and must not be reset. Before syncing, recheck original HEAD/status.

Integration completed through 4c9b0916ea20f6fffd11e1ee87d23c895b658bd8: GitHub
push succeeded and original E checkout fast-forwarded cleanly. settings.ini SHA256
remained 8A52CA2341943E8D6ECCED38E9187E4AE25A9741FCD0592F861E2BD1C820556E.

## Implemented

- deca48f: incremental missing cleanup, removal of repeated flat-history scans,
  replay-input hooks and immutable finalized raw-cache reads.
- 7225108: opt-in precision_first; observed geometry preservation, gap recovery
  master, independent position hold/interpolation, conservative assignment,
  stale-alias release, shared occupancy and diagnostic observation ordinals.
- 37a36f8: persistent lab/UI implementation; pushed with preceding two commits
  to origin/main without force. Original E checkout sync is a separate step.
- 6115f20: audit, performance, sheet and identity-pair tools.
- d81bd89: suppression diagnostics visible from Raw clicks; playback tests now
  explicitly select non-loop EOF and MPV prerequisites instead of saved settings.
- 4c9b091: precision-only missing cross-class hosts cannot suppress a new raw
  observation; active host class protection unchanged. Added failing-then-passing
  regression test. Legacy remains unchanged.
- Persistent cancellable lab worker, exact-key blur/motion/lossless ROI caching,
  bounded frames/features, local context replay, full final-pass CSV parity.
- Non-modal main-GUI lab controls: Raw/A/B, pin, five-history recall, debounce,
  stale-result protection, read-only click provenance, interval/loop/preferences.
- Windows worker stdin inheritance deadlock fixed for Git/ffprobe subprocesses.
- Cache mount restores saved interval before storing defaults. Existing manual
  edits are protected; preview is not formal annotation import.
- Audit, EOF, four-mechanism comparison, contact-sheet and reviewed-pair tools.
  UI subagent completed; no agent remains editing these files.

## Verified evidence

All data artifacts below are relative to Experiment5/postprocess_lab. Original
videos, raw caches, reviewed CSVs and boutlist have not been edited.

- audit-20260928-111755: 51 unique videos; 39 caches marked complete, 12 marked
  incomplete; continuous cached frames and byte-identical E/G source copies.
  At that audit boutlist had 104 rows, 85 video-bearing rows.
  Three reviewed CSV relative paths were subsequently resolved in audit code;
  audit-20260928-212909 reran latest code: 104 rows, now 96 video-bearing rows,
  all reviewed paths exist, no audit errors; boutlist changed externally between
  audits but not during either run. All 51 video/raw/baseline CSV hashes unchanged.
- eof-20260928-160434/eof.json: all 12 nominally incomplete caches reach actual
  decoded EOF, decoder exit 0. Nominal frame counts were too large. Original
  cache state was NOT rewritten.
- ablation-20260928-tune-v1: 12 tune clips x four variants completed. This is a
  pilot run, not a frozen recommendation or holdout validation.
- review-tune-v2/pair-comparison.json: assistant inspected 36 endpoint pairs in
  six-frame contact sheets; 23 same, 12 uncertain, 1 different. Baseline falsely
  links the different pair (clip-17 ID76); all three precision candidates miss
  one endpoint, which is NOT a successful correction. Controls are biased toward
  stable baseline tracks. No population accuracy or continuous ground truth.
- benchmark-20260928-211958: dense first 500 frames (10 s), plus post-context;
  cold feature run 26.777 s, warm five runs 7.486–7.736 s, P95 7.736 s. All repeats
  equal. Exact canonical output rows match pre-lab 559dc2b. Cold timing excludes
  Python/native import and uses existing video timestamp index. No 5 s claim.
- benchmark-20260928-212413: dense middle 500-frame interval plus 15-second
  preroll and 2-second postroll; cold 65.719 s, five warm runs 14.262–14.475 s,
  P95 14.463 s. Identical repeat results, zero warm feature misses. Remaining
  bottleneck is processing, not repeated decoding; no skipped-frame shortcut.
- Latest focused tests: 52 lab tests pass (includes imported lifecycle tests),
  plus 2 new clip-selection tests; detection 101 total, 4 skipped (97 executed);
  video/PTS/reader 29 pass; raw cache 7 pass. Offscreen Qt warnings expected.
- Full suite at d81bd89: 649 tests, OK, 4 skipped (645 executed). After the small
  4c9b091 algorithm fix, lab suite 57 passes and detection 101 / 4 skipped passes.
- clip-17 recheck after 4c9b091: runs/run-20260928-214018-d9cad5b4ee under the
  tune-v1 directory. f1389 raw539 remains suppressed by active cross-class
  conflict, not a missing host; this real case is NOT fixed. Do not weaken class
  protection globally without further inspection. The earlier four-way pilot
  was before 4c9b091; rerun selected cases before freezing a recommendation.

## Remaining acceptance work — do not claim complete

1. Native OpenGL/MPV window smoke test: playback/loop/zoom/pan, click provenance,
   rapid changes and manual-edit protection. Offscreen tests are insufficient.
2. Check real missing-observation tradeoff (clip-17) and representative falling,
   fast-moving and camera-motion sequences continuously, not only sparse sheets.
3. Dense hot-preview target fails, especially with full preroll. Profile the
   remaining association/ROI work. Do not skip frames to meet the target.
4. Freeze a justified candidate, then inspect the 12 held-out clips without
   tuning on them. Full 51-cache final candidate replay is NOT yet performed.
5. Implementation commits are pushed and integrated; further changes must repeat
   the clean-state check/checkpoint discipline. Do not overwrite settings.ini.

## Runtime and continuation

Use D:/env/python/python.exe -B -m unittest discover -s tests -p 'test_postprocess_lab*.py' -q.
Also run test_detection*.py, test_video*.py, test_raw_detection_cache.py. No pytest.
Native ffmpeg: D:/env/ffmpeg-gpl-shared/bin; raw metadata may contain invalid
relative executable paths, so ReplayInputs resolves and records actual paths.
Research outputs remain outside Git. User prefers low usage; do not spawn more
agents. See POSTPROCESS_LAB.md for user workflow and diagnostic CLI commands.
