#!/usr/bin/env bash
# One-shot validation on a real Mac. Run from any working directory.
# Usage: bash packaging/macos_quick_test.sh "/path/AnnotationReviewer.app"
set -uo pipefail
APP="${1:-}"
if [[ -z "$APP" || ! -d "$APP/Contents/MacOS" ]]; then
  echo "Usage: bash $0 /path/AnnotationReviewer.app" >&2
  exit 2
fi
APP="$(cd "$APP" && pwd)"
LOG="${HOME}/Desktop/AnnotationReviewer-macos-check.txt"
{
  echo "=== Host ==="
  sw_vers
  uname -m
  echo "=== Code signature ==="
  codesign --verify --deep --strict --verbose=2 "$APP"
  echo "codesign=$?"
  echo "=== Gatekeeper assessment ==="
  spctl --assess --type execute -vv "$APP"
  echo "spctl=$?"
  echo "=== Quarantine ==="
  xattr -p com.apple.quarantine "$APP" || true
  echo "=== Bundled media diagnostic ==="
  cd "$HOME"
  "$APP/Contents/MacOS/AnnotationReviewer" --diagnose
  DIAG_STATUS=$?
  echo "diagnose_exit=$DIAG_STATUS"
  echo "=== Finder-equivalent LaunchServices test ==="
  open -n "$APP"
  echo "open_exit=$?"
  exit "$DIAG_STATUS"
} 2>&1 | tee "$LOG"
STATUS=${PIPESTATUS[0]}
echo "Report: $LOG"
exit "$STATUS"
