"""Application paths independent of the process working directory.

macOS frozen distributions keep their read-only helpers in the .app bundle
and their writable data in the user's Application Support directory. Other
platforms keep the existing onedir/portable layout.
"""
from __future__ import annotations

from pathlib import Path
import sys


def macos_bundle() -> Path | None:
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    bundles = [
        parent for parent in executable.parents
        if parent.suffix == ".app" and (parent / "Contents" / "Info.plist").is_file()
    ]
    # A compiled DetectionWorker runs inside its OWN nested .app. It must
    # resolve settings, media helpers and user data using the outer GUI app.
    return next((p for p in bundles if p.name == "AnnotationReviewer.app"), bundles[0] if bundles else None)


def bundled_binary_root() -> Path:
    bundle = macos_bundle()
    return bundle / "Contents" / "MacOS" if bundle else Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent


def bundled_resources_root() -> Path:
    bundle = macos_bundle()
    return bundle / "Contents" / "Resources" if bundle else bundled_binary_root()


def application_data_root() -> Path:
    """Resolve the writable root without ever writing inside a signed app.

    Portable macOS releases opt in by keeping settings.ini next to the .app;
    moving the .app alone falls back to the user's Application Support folder.
    A sibling settings.ini always takes priority over an old system config.
    """
    bundle = macos_bundle()
    if bundle is not None:
        sibling = bundle.parent / "settings.ini"
        if sibling.is_file():
            return bundle.parent
        return Path.home() / "Library" / "Application Support" / "AnnotationReviewer"
    return bundled_binary_root()


def cache_data_root() -> Path:
    """A portable cache beside settings.ini, or the platform's user cache."""
    bundle = macos_bundle()
    if bundle is not None:
        if application_data_root() == bundle.parent:
            return bundle.parent / "cache"
        return Path.home() / "Library" / "Caches" / "AnnotationReviewer"
    return application_data_root() / "cache"


def bundled_candidate(value: str | Path) -> Path:
    """Resolve packaged helper paths, retaining relative user paths elsewhere."""
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    bundle = macos_bundle()
    if bundle is not None and path.parts:
        parts = path.parts
        if parts[0] == "runtime" and len(parts) >= 3:
            if parts[1] == "bin":
                return bundle / "Contents" / "Helpers" / "media-runtime" / Path(*parts[1:])
            if parts[1] == "lib":
                return bundle / "Contents" / "Frameworks" / "media-runtime" / Path(*parts[1:])
        if parts[0] == "DetectionWorker":
            return bundle / "Contents" / "Helpers" / "DetectionWorker.app" / "Contents" / "MacOS" / "DetectionWorker"
    if path.parts and path.parts[0] in {"runtime", "DetectionWorker"}:
        return bundled_binary_root() / path
    if path.parts and path.parts[0] == "presets_detection":
        return bundled_resources_root() / path
    return application_data_root() / path


def macos_legacy_suite_root() -> Path | None:
    bundle = macos_bundle()
    return bundle.parent if bundle is not None else None
