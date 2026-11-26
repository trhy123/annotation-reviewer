#!/bin/bash
# Annotation Reviewer: scoped, preview-first cleanup. No app/model/result deletion.
set -euo pipefail
APPLY=0; PRESETS=0; RESET_PORTABLE=0; APP=""
HERE="$(cd "$(dirname "$0")" && pwd -P)"
while (($#)); do
  case "$1" in
    --app) [[ $# -ge 2 ]] || { echo "Missing --app argument"; exit 2; }; APP="$2"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    --with-presets) PRESETS=1; shift ;;
    --reset-portable) RESET_PORTABLE=1; shift ;;
    -h|--help)
      echo 'Usage: bash cleanup_macos.command [--app "/path/AnnotationReviewer.app"] [--apply] [--with-presets] [--reset-portable]'
      echo 'Default is preview-only; --apply requires typing DELETE. Projects, models, videos and results are preserved.'
      exit 0 ;;
    *) echo "Unknown argument: $1"; exit 2 ;;
  esac
done
if [[ -z "$APP" && -f "$HERE/AnnotationReviewer.app/Contents/Info.plist" ]]; then APP="$HERE/AnnotationReviewer.app"; fi
ROOT=""
if [[ -n "$APP" ]]; then
  [[ -f "$APP/Contents/Info.plist" ]] || { echo "Invalid .app: $APP"; exit 2; }
  bundle_id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist" 2>/dev/null || true)"
  [[ "$bundle_id" == "com.trhy123.AnnotationReviewer" ]] || { echo "Not an Annotation Reviewer bundle: $APP"; exit 2; }
  ROOT="$(cd "$(dirname "$APP")" && pwd -P)"
fi
if [[ "$RESET_PORTABLE" == 1 && -z "$ROOT" ]]; then echo '--reset-portable requires --app'; exit 2; fi
TARGETS=()
add_if_exists() { [[ -e "$1" || -L "$1" ]] && TARGETS+=("$1") || true; }
if [[ -n "$ROOT" ]]; then
  add_if_exists "$ROOT/settings.ini"
  add_if_exists "$ROOT/cache"
  if [[ "$PRESETS" == 1 ]]; then
  add_if_exists "$ROOT/presets_inference"
  add_if_exists "$ROOT/presets_detection"
fi
fi
USER_DATA="$HOME/Library/Application Support/AnnotationReviewer"
add_if_exists "$USER_DATA/settings.ini"
add_if_exists "$USER_DATA/cache"
add_if_exists "$HOME/Library/Caches/AnnotationReviewer"
add_if_exists "$HOME/Library/Logs/AnnotationReviewer/annotation_reviewer_startup_error.log"
if [[ "$PRESETS" == 1 ]]; then
  add_if_exists "$USER_DATA/presets_inference"
  add_if_exists "$USER_DATA/presets_detection"
fi
add_if_exists "${TMPDIR:-/tmp/}AnnotationReviewerGUI/pts"
echo "Annotation Reviewer settings/cache reset"
echo "Bundle: ${APP:-not supplied; cleaning system-generated files only}"
echo 'Never removes the .app, models, projects, videos or inference output directories.'
if [[ "$PRESETS" == 0 ]]; then echo 'Editable presets preserved; add --with-presets to remove.'; fi
if ((${#TARGETS[@]} == 0)); then echo 'No matching files found.'; else
  for target in "${TARGETS[@]}"; do printf '  %s\n' "$target"; done
fi
if [[ "$APPLY" != 1 ]]; then
  echo 'Preview only. Rerun with --apply to delete the listed files.'
  exit 0
fi
printf 'Permanently delete the listed files? Type DELETE: '
read -r confirm
if [[ "$confirm" != DELETE ]]; then echo 'Cancelled.'; exit 1; fi
for target in "${TARGETS[@]}"; do
  rm -rf -- "$target"
  printf 'Removed: %s\n' "$target"
done
if [[ "$RESET_PORTABLE" == 1 ]]; then
  template="$APP/Contents/Resources/settings.macos.ini"
  [[ -f "$template" ]] || { echo "Missing bundled defaults: $template"; exit 3; }
  cp "$template" "$ROOT/settings.ini"
  echo 'Restored fresh portable settings.ini beside .app.'
fi
echo 'Reset complete. Quit the application before running this script.'
