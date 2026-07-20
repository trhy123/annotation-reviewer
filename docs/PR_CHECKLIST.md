# Pull request checklist

Use small, reviewable changes and keep unrelated cleanup out of functional patches.

Before merging a PR that changes runtime code:

- [ ] Base the branch on the current `main` head.
- [ ] Limit the PR to one functional objective.
- [ ] Review the complete per-file diff, especially deletions.
- [ ] Confirm platform configuration templates are unchanged unless intentionally edited.
- [ ] Run syntax/import checks.
- [ ] Run a startup smoke test.
- [ ] Run a functional smoke test that opens a generated video and exercises the affected playback path.
- [ ] Run the relevant packaged application, not only the source tree.
- [ ] Keep temporary workflows, patch payloads, trigger files and diagnostic markers out of the final tree.
- [ ] Merge only after the branch is current, checks pass, and the changed behavior has been tested.

For backend removal, first disable and test the old path, then remove it in a separate PR. Do not delete shared helpers merely because their names contain a retired backend term; verify every caller and fallback path first.
