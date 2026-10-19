# macOS portable build, diagnostics, and notarization

## Distribution layout

The Apple Silicon and Intel ZIPs contain an independent `AnnotationReviewer.app`.
The GUI, compiled `DetectionWorker`, `ffmpeg`, `ffprobe`, libmpv, shared FFmpeg
libraries and editable-preset *defaults* are embedded inside the bundle.
The Worker is a nested, independently signable `Contents/Helpers/DetectionWorker.app` (its executable remains a JSON-speaking child process). FFmpeg executables are under `Contents/Helpers`, shared dynamic
libraries under `Contents/Frameworks`, and license/config data under
`Contents/Resources`. No
Homebrew installation or hard-coded user-specific path is required.

When run, the macOS GUI creates its **writable** state outside the signed app:

- `~/Library/Application Support/AnnotationReviewer/settings.ini`
- `~/Library/Application Support/AnnotationReviewer/presets_detection/`
- `~/Library/Application Support/AnnotationReviewer/models/` (optional user models)
- `~/Library/Application Support/AnnotationReviewer/detection_results/`
- `~/Library/Application Support/AnnotationReviewer/cache/`
- `~/Library/Logs/AnnotationReviewer/annotation_reviewer_startup_error.log`

It can be launched from the Finder, LaunchServices, or any current working
directory. The old macOS onedir `settings.ini` (beside the app) is migrated on
first startup when accessible. Existing user-selected files are not deleted.
Do not modify code or libraries inside a signed app after distribution.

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
