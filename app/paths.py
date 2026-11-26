"""Application paths independent of the process working directory.

macOS frozen distributions keep their read-only helpers in the .app bundle
and their writable data in the user's Application Support directory. Other
platforms keep the existing onedir/portable layout.
"""
from __future__ import annotations

from pathlib import Path
import sys


INFERENCE_WORKER_NAME = "InferenceWorker"
LEGACY_WORKER_NAME = "DetectionWorker"
WORKER_NAMES = (INFERENCE_WORKER_NAME, LEGACY_WORKER_NAME)


def is_packaged() -> bool:
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


def packaged_executable() -> Path:
    # Nuitka does not set sys.frozen; argv[0] identifies its original executable.
    value = sys.argv[0] if "__compiled__" in globals() and not getattr(sys, "frozen", False) else sys.executable
    return Path(value).resolve()


def macos_bundle() -> Path | None:
    if sys.platform != "darwin" or not is_packaged():
        return None
    executable = packaged_executable()
    bundles = [
        parent for parent in executable.parents
        if parent.suffix.casefold() == ".app" and (parent / "Contents" / "Info.plist").is_file()
    ]
    # The nested Worker has its own .app but must always resolve the outer
    # GUI bundle, even when the user has renamed the outer application.
    return bundles[-1] if bundles else None


def bundled_binary_root() -> Path:
    bundle = macos_bundle()
    if bundle is not None:
        return bundle / "Contents" / "MacOS"
    if not is_packaged():
        return Path(__file__).resolve().parent.parent
    compiled = globals().get("__compiled__")
    root = Path(compiled.containing_dir).resolve() if compiled is not None else packaged_executable().parent
    # Windows/Linux Workers share the GUI's portable runtime and settings.
    return root.parent if any(root.name.casefold() == name.casefold() for name in WORKER_NAMES) else root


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


def settings_template_path() -> Path:
    platform = 'windows' if sys.platform == 'win32' else 'macos' if sys.platform == 'darwin' else 'linux'
    name = f'settings.{platform}.ini'
    resources = bundled_resources_root()
    for candidate in (resources/name, resources/'_internal'/name):
        if candidate.is_file():return candidate
    return application_data_root() / name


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
        if parts[0] in WORKER_NAMES:
            name = parts[0]
            return bundle / "Contents" / "Helpers" / f"{name}.app" / "Contents" / "MacOS" / name
    if bundle is None and path.parts and path.parts[0] in ("runtime", *WORKER_NAMES):
        return bundled_binary_root() / path
    if path.parts and path.parts[0] == "presets_inference":
        return bundled_resources_root() / path
    return application_data_root() / path


def macos_legacy_suite_root() -> Path | None:
    bundle = macos_bundle()
    return bundle.parent if bundle is not None else None
