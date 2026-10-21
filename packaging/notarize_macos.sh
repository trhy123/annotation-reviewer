#!/usr/bin/env bash
# Submit an already Developer-ID-signed .app for notarization and produce a
# distributable ZIP. Requires local notarytool keychain profile (not committed).
set -euo pipefail

if [[ $# -lt 2 || $# -gt 3 ]]; then
  echo "Usage: $0 /path/AnnotationReviewer.app /path/output.zip [notary-profile]" >&2
  exit 2
fi
APP="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
OUT="$2"
PROFILE="${3:-${AR_NOTARY_PROFILE:-}}"
[[ -d "$APP" ]] || { echo "App not found: $APP" >&2; exit 2; }
[[ -n "$PROFILE" ]] || { echo "Missing notarytool keychain profile" >&2; exit 2; }
command -v xcrun >/dev/null || { echo "xcrun/Xcode tools required" >&2; exit 2; }
codesign --verify --deep --strict --verbose=2 "$APP"
SIGN_INFO="$(codesign -dv --verbose=4 "$APP" 2>&1)"
if ! grep -q 'Authority=Developer ID Application:' <<< "$SIGN_INFO"; then
  echo "Refusing notarization: the bundle is not signed with Developer ID Application." >&2
  exit 1
fi

TEMP="$(mktemp -d)"
trap 'rm -rf "$TEMP"' EXIT
ditto -c -k --keepParent "$APP" "$TEMP/notary-submit.zip"
xcrun notarytool submit "$TEMP/notary-submit.zip" --keychain-profile "$PROFILE" --wait
xcrun stapler staple "$APP"
xcrun stapler validate "$APP"
codesign --verify --deep --strict --verbose=2 "$APP"
mkdir -p "$(dirname "$OUT")"
ditto -c -k --keepParent "$APP" "$OUT"
echo "Notarized and stapled distribution: $OUT"
