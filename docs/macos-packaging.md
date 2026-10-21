# macOS portable build, diagnostics, and notarization

## Distribution layout and writable state

The standalone ZIP contains a signed `AnnotationReviewer.app` with GUI,
nested `DetectionWorker.app`, FFmpeg, FFprobe and libmpv; no Homebrew, absolute
paths, or writes into the signed app are required. The **portable distribution
folder** also contains the directly editable `settings.ini`, `README.md`,
`models/`, `cache/`, and `cleanup_macos.command`.

When a `settings.ini` exists **beside** the `.app`, it wins over any
previous `~/Library/Application Support/AnnotationReviewer/settings.ini`.
This makes the ZIP moveable between computers and folders; helper binaries are
still located relative to the `.app`, not by storing absolute paths. Paths
such as `models/model.pt`, `cache/recovery`, `cache/overlay_layers`,
`cache/pts` and `detection_results/` resolve relative to the writable
portable folder. Model weights and results are **not** shipped by default.
`presets_detection/` is provisioned beside `settings.ini` from immutable
defaults inside `Contents/Resources`; users may edit their copies.

If the user moves **only** the `.app` without a sibling `settings.ini`,
the app remains launchable but falls back to:
`~/Library/Application Support/AnnotationReviewer/settings.ini`.
The default system cache root is `~/Library/Caches/AnnotationReviewer/`;
the explicit relative paths in an actual `settings.ini` take precedence.
The legacy video PTS index cache was previously stored under
`$TMPDIR/AnnotationReviewerGUI/pts`. The new cache root is portable when
using sibling settings. `~/Library/Logs/AnnotationReviewer/` stores any
startup error report.

An installer must retain the same application identifier and configure
appropriate user-data migrations separately; simply copying the `.app` is a
portable installation, not a package-managed installer.

### Cleaning test data

From the portable folder, first preview which files would be cleared:

```bash
bash cleanup_macos.command --app "./AnnotationReviewer.app"
```

To delete the listed generated configuration/cache files **and then recreate
a clean editable portable settings.ini**:

```bash
bash cleanup_macos.command --app "./AnnotationReviewer.app" --apply --reset-portable
```

The script requires typing `DELETE`. It never removes the `.app`, videos,
model weights or `detection_results`. User-edited presets are preserved by
default and can be explicitly included via `--with-presets`.

## Testing an archive on a real Mac

From the source repository:

```bash
bash packaging/macos_quick_test.sh "/full/path/AnnotationReviewer.app"
```

Or, from any directory:

```bash
"/full/path/AnnotationReviewer.app/Contents/MacOS/AnnotationReviewer" --diagnose
open -n "/full/path/AnnotationReviewer.app"
```

The diagnostic checks FFmpeg, FFprobe and libmpv without relying on the
system `PATH`, `DYLD_LIBRARY_PATH` or the shell's current directory.

## Signing and notarization

A GitHub Actions build without certificate credentials uses an **ad-hoc test
signature**. This verifies local Bundle integrity but **does not make the app
trusted by Gatekeeper** when downloaded. macOS may quarantine bundled tools;
it can remove `ffprobe` and reject execution of `ffmpeg` independently of the
GUI. Do not disable SIP/Gatekeeper or remove quarantine attributes as a
distribution workaround.

For public redistribution, join the Apple Developer Program and install a
valid *Developer ID Application* certificate and private key on the signing
Mac or CI signing keychain. Configure the optional build identity:

```bash
export AR_MACOS_SIGN_IDENTITY="Developer ID Application: YOUR ORGANIZATION (TEAMID)"
python packaging/build_release.py --target macos --arch arm64 --worker-flavor native --clean --archive
```

The build signs all nested Mach-O files and bundles from the inside outward,
then signs/verifies the outer app. For manual notarization, create a
`notarytool` keychain profile **locally** (never commit credentials):

```bash
xcrun notarytool store-credentials "AR-NOTARY" \
    --apple-id "YOUR_APPLE_ID" --team-id "YOUR_TEAM_ID" --password "APP_SPECIFIC_PASSWORD"
bash packaging/notarize_macos.sh \
    "/path/to/AnnotationReviewer.app" \
    "/path/to/AnnotationReviewer-macos-arm64.zip" "AR-NOTARY"
```

The script submits a ZIP, requires successful notarization, staples/validates
the ticket on the app, and recreates the final distributable ZIP. Store CI
certificates and notary credentials in encrypted secrets/keychains; never put
a `.p12` file, passwords or Apple tokens in the repository.

**Important**: macOS 13 is the declared deployment target; build runners
cannot guarantee correctness for every newer OS. Real-machine testing should
include launch after download/quarantine, video playback via `mpv_gl`,
FFmpeg decode/export, CPU and MPS Worker probe, and migration of a copied
legacy `settings.ini`.

## Performance

The CPU-frame renderer is a fallback and may be significantly slower than
`mpv_gl`. A missing/blocked bundled FFmpeg binary must be fixed first, before
interpreting CPU stutter as evidence of a hardware limitation. Do not confuse
PyTorch MPS inference with VideoToolbox video decode.
