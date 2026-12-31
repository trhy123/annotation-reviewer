from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Iterable
from urllib.parse import quote

APP_NAME = "AnnotationReviewer"
WORKER_NAME = "InferenceWorker"
PYTHON_MINOR = (3, 12)
DEFAULT_TORCH_VERSION = "2.11.0"
DEFAULT_TORCHVISION_VERSION = "0.26.0"
DEFAULT_CUDA_INDEX = "https://download.pytorch.org/whl/cu130"
DEFAULT_CPU_INDEX = "https://download.pytorch.org/whl/cpu"

# A reused build environment may contain TensorRT for local .engine inference.
TENSORRT_EXCLUDES = (
    "--exclude-module", "tensorrt",
    "--exclude-module", "tensorrt_bindings",
    "--exclude-module", "tensorrt_libs",
)

PACKAGING_ROOT = Path(__file__).resolve().parent
ROOT = PACKAGING_ROOT.parent
APP_ICON = PACKAGING_ROOT / "AnnotationReviewerIcon.ico"
GUI_INTERNAL_MODULES = (
    "app.review_launch",
    "app.inference_launch",
	"app.i18n", "ui.class_catalog",
	"ui.localized_views",
    "core.review_queue",
    "ui.review_queue",
    "matching.manual_binding_model",
    "matching.manual_track_matching",
    "rendering.overlay_data_store",
    "rendering.trail_overlay_store",
    "rendering.trail_shader",
    "media.video_frame_reader",
    "media.video_pts_index",
    "ui.timeline_widgets",
    "core.session_recovery",
    "ui.inference_controller",
    "ui.postprocess_lab",
    "inference.inference_config",
    "inference.raw_inference_cache",
    "core.annotation_import",
    "core.annotation_store",
    "workers.annotation_save",
    "inference.inference_artifacts",
)

MEDIA_RUNTIME_REPO = "trhy123/annotation-reviewer-media-runtime"
MEDIA_RUNTIME_ASSETS = {
    ("windows", "amd64"): "windows-amd64.7z",
    ("macos", "arm64"): "macos-arm64.tar.xz",
    ("macos", "amd64"): "macos-amd64.tar.xz",
    ("linux", "amd64"): "linux-amd64.tar.xz",
}
MEDIA_RUNTIME_COMPLETE_SET = frozenset(MEDIA_RUNTIME_ASSETS.values())


def host_os() -> str:
    name = platform.system().lower()
    return {"windows": "windows", "darwin": "macos", "linux": "linux"}.get(name, name)


def host_arch() -> str:
    name = platform.machine().lower()
    return {
        "x86_64": "amd64", "amd64": "amd64", "x64": "amd64",
        "arm64": "arm64", "aarch64": "arm64",
    }.get(name, name)


def run(
    command: Iterable[str | Path],
    *,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
    log: Path | None = None,
    timeout: float | None = None,
) -> None:
    command = [str(x) for x in command]
    print("[RUN]", subprocess.list2cmdline(command) if os.name == "nt" else " ".join(command), flush=True)
    if log is None:
        subprocess.run(command, cwd=cwd, env=env, check=True, timeout=timeout)
        return
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8", errors="replace") as fh:
        fh.write("\n[RUN] " + " ".join(command) + "\n")
        fh.flush()
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="")
            fh.write(line)
        code = process.wait()
        if code:
            raise subprocess.CalledProcessError(code, command)


def python_executable(env_dir: Path) -> Path:
    return env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def recreate_venv(env_dir: Path, bootstrap: str, recreate: bool) -> Path:
    if recreate and env_dir.exists():
        shutil.rmtree(env_dir)
    if not env_dir.exists():
        run([bootstrap, "-m", "venv", env_dir])
    py = python_executable(env_dir)
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir", "--upgrade", "pip", "setuptools", "wheel"])
    return py


def install_requirements(py: Path, requirements: Path) -> None:
    run([py, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir", "-r", requirements])


def keep_only_headless_opencv(py: Path) -> None:
    """Remove Ultralytics' GUI OpenCV wheel and restore one headless cv2 wheel."""
    version = subprocess.check_output(
        [str(py), "-c", "import importlib.metadata as m; print(m.version('opencv-python-headless'))"],
        text=True,
    ).strip()
    run([py, "-m", "pip", "uninstall", "-y", "opencv-python"])
    run([
        py, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
        "--force-reinstall", "--no-deps", f"opencv-python-headless=={version}",
    ])
    run([py, "-c", "import cv2,importlib.metadata as m; assert m.version('opencv-python-headless'); print('worker cv2 headless', cv2.__version__)"])


def install_torch(py: Path, target: str, worker_flavor: str) -> None:
    torch_version = os.environ.get("AR_TORCH_VERSION", DEFAULT_TORCH_VERSION)
    vision_version = os.environ.get("AR_TORCHVISION_VERSION", DEFAULT_TORCHVISION_VERSION)
    command = [
        py, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir",
        f"torch=={torch_version}", f"torchvision=={vision_version}",
    ]
    custom_index = os.environ.get("AR_TORCH_INDEX_URL", "").strip()
    if custom_index:
        command += ["--index-url", custom_index]
    elif target in {"windows", "linux"}:
        command += ["--index-url", DEFAULT_CUDA_INDEX if worker_flavor == "cuda" else DEFAULT_CPU_INDEX]
    run(command)


def pyinstaller_gui(py: Path, build_root: Path) -> Path:
    dist = build_root / "gui-dist"
    work = build_root / "gui-work"
    spec = build_root / "spec"
    for item in (dist, work, spec):
        if item.exists():
            shutil.rmtree(item)
        item.mkdir(parents=True, exist_ok=True)
    if not APP_ICON.is_file():
        raise RuntimeError(f"Application icon is missing: {APP_ICON}")
    args = [
        py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed",
        "--paths", ROOT, "--name", APP_NAME, "--contents-directory", "_internal",
        "--distpath", dist, "--workpath", work, "--specpath", spec,
        "--additional-hooks-dir", PACKAGING_ROOT / "hooks",
        "--runtime-hook", PACKAGING_ROOT / "hooks" / "runtime-gui.py",
        "--add-data", f"{APP_ICON}{os.pathsep}packaging",
        "--add-data", f"{ROOT / ('settings.'+host_os()+'.ini')}{os.pathsep}.",
        "--collect-submodules", "inference",
        "--hidden-import", "PySide6.QtOpenGL", "--hidden-import", "PySide6.QtOpenGLWidgets",
        *TENSORRT_EXCLUDES,
        "--exclude-module", "torch", "--exclude-module", "torchvision",
        "--exclude-module", "ultralytics", "--exclude-module", "skimage",
        "--hidden-import", "scipy.interpolate", "--hidden-import", "scipy.signal", "--hidden-import", "scipy.ndimage", "--exclude-module", "matplotlib",
        "--exclude-module", "IPython", "--exclude-module", "notebook",
        "--exclude-module", "PySide6.QtWebEngineCore", "--exclude-module", "PySide6.QtWebEngineWidgets",
        "--exclude-module", "PySide6.QtQml", "--exclude-module", "PySide6.QtQuick",
        f"--icon={APP_ICON.resolve()}",
    ]
    args.extend(["--add-data", f"{ROOT / 'scripts' / 'reviewer_mcp.py'}{os.pathsep}scripts"])
    example = ROOT / "examples" / "analysis_example"
    backend = json.loads((example / "utils" / "_release.json").read_text(encoding="utf-8"))
    args.extend(["--collect-submodules", "examples.analysis_example.utils"])
    for name in ["reproduce.py", "requirements.txt", "LICENSE", "LICENSES/CC-BY-4.0.txt",
                 "THIRD_PARTY_NOTICES.md", "utils/_release.json", *("utils/" + f for f in backend["files"])]:
        path = example / name
        args.extend(["--add-data", f"{path}{os.pathsep}{path.parent.relative_to(ROOT).as_posix()}"])
    for module_name in GUI_INTERNAL_MODULES:
        args.extend(["--hidden-import", module_name])
    args.append(ROOT / "app" / "launch.py")
    env = None
    if host_os() == "windows":
        # Qt imports the Windows ICU API. A same-named ICU DLL from e.g.
        # Anaconda on the build machine's PATH can export different symbols.
        system32 = Path(os.environ["SystemRoot"]) / "System32"
        env = dict(os.environ, PATH=os.pathsep.join((str(system32), os.environ.get("PATH", ""))))
    run(args, log=build_root / "gui-build.log", env=env)
    if host_os() == "macos":
        candidates = list(dist.glob(f"{APP_NAME}.app")) + list(dist.glob("*.app"))
        if not candidates:
            raise RuntimeError("PyInstaller did not create a macOS .app bundle")
        return candidates[0]
    candidate = dist / APP_NAME
    if not candidate.exists():
        raise RuntimeError(f"GUI bundle missing: {candidate}")
    return candidate


def pyinstaller_worker(py: Path, build_root: Path) -> Path:
    dist = build_root / "worker-dist"
    work = build_root / "worker-work"
    spec = build_root / "spec-worker"
    for item in (dist, work, spec):
        if item.exists():
            shutil.rmtree(item)
        item.mkdir(parents=True, exist_ok=True)
    args = [
        py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir",
        "--windowed" if host_os() == "macos" else "--console",
        "--paths", ROOT, "--name", WORKER_NAME, "--contents-directory", "_internal",
        "--distpath", dist, "--workpath", work, "--specpath", spec,
        "--additional-hooks-dir", PACKAGING_ROOT / "hooks",
        "--runtime-hook", PACKAGING_ROOT / "hooks" / "runtime-worker.py",
        "--collect-data", "ultralytics",
        "--collect-submodules", "inference",
        "--hidden-import", "skimage.metrics", "--hidden-import", "scipy.optimize",
        "--hidden-import", "matplotlib.backends.backend_agg",
        "--hidden-import", "ultralytics.trackers", "--hidden-import", "ultralytics.models.yolo",
        *TENSORRT_EXCLUDES,
        "--exclude-module", "PySide6", "--exclude-module", "tkinter",
        "--exclude-module", "matplotlib.backends.backend_qt",
        "--exclude-module", "matplotlib.backends.backend_qtagg",
        "--exclude-module", "matplotlib.backends.backend_qt5",
        "--exclude-module", "matplotlib.backends.backend_qt5agg",
        "--exclude-module", "matplotlib.backends.backend_tkagg",
        "--exclude-module", "IPython", "--exclude-module", "notebook", "--exclude-module", "jupyter",
        f"--icon={APP_ICON.resolve()}",
    ]
    if not APP_ICON.is_file():
        raise RuntimeError(f"Application icon is missing: {APP_ICON}")
    args.append(ROOT / "inference" / "inference_worker.py")
    run(args, log=build_root / "worker-build.log")
    # macOS must embed a signable bundle: raw PyInstaller onedir trees contain
    # unsigned .py/data files and are invalid inside Contents/Helpers.
    candidate = dist / (f"{WORKER_NAME}.app" if host_os() == "macos" else WORKER_NAME)
    if not candidate.exists():
        raise RuntimeError(f"Worker bundle missing: {candidate}")
    return candidate


def copy_tree_contents(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        target = destination / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def request_headers() -> dict[str, str]:
    headers = {
        "User-Agent": "AnnotationReviewer-build/1.0",
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip() or os.environ.get("GH_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def download_file(url: str, destination: Path) -> str:
    destination.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers=request_headers())
    print(f"[DOWNLOAD] {url}", flush=True)
    with urllib.request.urlopen(request, timeout=180) as response, destination.open("wb") as output:
        shutil.copyfileobj(response, output, length=1024 * 1024)
    digest = hash_file(destination)
    print(f"[OK] Downloaded {destination.name} ({destination.stat().st_size} bytes, sha256={digest})", flush=True)
    return digest


def github_json(url: str) -> object:
    request = urllib.request.Request(url, headers=request_headers())
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def find_7zip() -> str | None:
    for name in ("7z", "7zz", "7za", "7zr"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        for candidate in (
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "7-Zip" / "7z.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "7-Zip" / "7z.exe",
        ):
            if candidate.exists():
                return str(candidate)
    return None


def media_runtime_asset_name(target: str, arch: str) -> str:
    try:
        return MEDIA_RUNTIME_ASSETS[(target, arch)]
    except KeyError as exc:
        raise RuntimeError(f"No shared media runtime is published for {target}-{arch}") from exc


def resolve_media_runtime_asset(target: str, arch: str, requested_tag: str) -> dict[str, str]:
    asset_name = media_runtime_asset_name(target, arch)
    repo_api = f"https://api.github.com/repos/{MEDIA_RUNTIME_REPO}"
    if requested_tag:
        release = github_json(f"{repo_api}/releases/tags/{quote(requested_tag, safe='')}")
        releases = [release]
    else:
        payload = github_json(f"{repo_api}/releases?per_page=30")
        if not isinstance(payload, list):
            raise RuntimeError("GitHub returned an unexpected media-runtime release list")
        releases = [
            release for release in payload
            if isinstance(release, dict)
            and not release.get("draft")
            and MEDIA_RUNTIME_COMPLETE_SET.issubset({asset.get("name") for asset in release.get("assets", [])})
        ]
        if not releases:
            raise RuntimeError(
                "No complete media-runtime release was found. Build all standard targets in "
                f"{MEDIA_RUNTIME_REPO}, or set AR_MEDIA_RUNTIME_TAG/--media-runtime-tag explicitly."
            )

    release = releases[0]
    assets = {asset.get("name"): asset for asset in release.get("assets", [])}
    asset = assets.get(asset_name)
    if not isinstance(asset, dict):
        raise RuntimeError(f"Release {release.get('tag_name')} does not contain {asset_name}")
    url = str(asset.get("browser_download_url") or "")
    if not url:
        raise RuntimeError(f"Release asset {asset_name} has no download URL")
    return {
        "tag": str(release.get("tag_name") or ""),
        "asset": asset_name,
        "url": url,
        "digest": str(asset.get("digest") or ""),
    }


def extract_media_runtime(archive: Path, destination: Path, build_root: Path) -> None:
    extracted = build_root / "media-runtime-extracted"
    if extracted.exists():
        shutil.rmtree(extracted)
    extracted.mkdir(parents=True)

    if archive.name.endswith(".7z"):
        extractor = find_7zip()
        if not extractor:
            raise RuntimeError("7-Zip is required to extract the Windows media runtime")
        run([extractor, "x", "-y", f"-o{extracted}", archive], cwd=build_root)
    elif archive.name.endswith(".tar.xz"):
        with tarfile.open(archive, mode="r:xz") as tf:
            tf.extractall(extracted, filter="data")
    else:
        raise RuntimeError(f"Unsupported media-runtime archive: {archive.name}")

    source = extracted / "runtime"
    if not source.is_dir():
        raise RuntimeError(f"Media-runtime archive must contain exactly one top-level runtime/ directory: {archive}")
    extra = [item.name for item in extracted.iterdir() if item.name != "runtime"]
    if extra:
        raise RuntimeError(f"Unexpected top-level entries in media-runtime archive: {extra}")

    if destination.exists():
        shutil.rmtree(destination)
    shutil.copytree(source, destination, symlinks=True)


def find_runtime_libmpv(runtime: Path, target: str) -> Path:
    if target == "windows":
        candidates = [
            runtime / "bin" / "libmpv-2.dll",
            runtime / "bin" / "mpv-2.dll",
            runtime / "bin" / "libmpv.dll",
            runtime / "bin" / "mpv.dll",
        ]
        candidates += sorted((runtime / "bin").glob("*mpv*.dll"))
    elif target == "macos":
        candidates = [runtime / "lib" / "libmpv.dylib", runtime / "lib" / "libmpv.2.dylib"]
        candidates += sorted((runtime / "lib").glob("libmpv*.dylib"))
    else:
        candidates = [runtime / "lib" / "libmpv.so", runtime / "lib" / "libmpv.so.2"]
        candidates += sorted((runtime / "lib").glob("libmpv.so*"))
    for candidate in candidates:
        if candidate.exists():
            return candidate
    raise RuntimeError(f"Bundled media runtime does not contain libmpv for {target}")


def configure_media_runtime_settings(suite: Path, target: str) -> dict[str, str]:
    runtime = suite / "runtime"
    exe_suffix = ".exe" if target == "windows" else ""
    ffmpeg = runtime / "bin" / f"ffmpeg{exe_suffix}"
    ffprobe = runtime / "bin" / f"ffprobe{exe_suffix}"
    libmpv = find_runtime_libmpv(runtime, target)
    for path in (ffmpeg, ffprobe, libmpv):
        if not path.exists():
            raise RuntimeError(f"Bundled media-runtime file is missing: {path}")

    settings_path = suite / "settings.ini"
    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = str
    with settings_path.open("r", encoding="utf-8-sig") as fh:
        config.read_file(fh)
    for section in ("playback", "decoder", "export"):
        if not config.has_section(section):
            config.add_section(section)
    config.set("playback", "libmpv_path", libmpv.relative_to(suite).as_posix())
    config.set("playback", "mpv_path", "")
    config.set("decoder", "ffmpeg_path", ffmpeg.relative_to(suite).as_posix())
    config.set("decoder", "ffprobe_path", ffprobe.relative_to(suite).as_posix())
    config.set("export", "ffmpeg_path", ffmpeg.relative_to(suite).as_posix())
    with settings_path.open("w", encoding="utf-8", newline="\n") as fh:
        config.write(fh, space_around_delimiters=False)

    return {
        "ffmpeg_path": ffmpeg.relative_to(suite).as_posix(),
        "ffprobe_path": ffprobe.relative_to(suite).as_posix(),
        "libmpv_path": libmpv.relative_to(suite).as_posix(),
    }


def add_media_runtime(
    suite: Path,
    build_root: Path,
    target: str,
    release: dict[str, str],
) -> dict[str, str]:
    archive = build_root / "downloads" / release["asset"]
    digest = download_file(release["url"], archive)
    expected_digest = release["digest"]
    if expected_digest.startswith("sha256:") and digest.lower() != expected_digest.split(":", 1)[1].lower():
        raise RuntimeError(
            f"Media-runtime digest mismatch for {release['asset']}: expected {expected_digest}, got sha256:{digest}"
        )

    extract_media_runtime(archive, suite / "runtime", build_root)
    configured = configure_media_runtime_settings(suite, target)
    return {
        "repository": MEDIA_RUNTIME_REPO,
        "tag": release["tag"],
        "asset": release["asset"],
        "url": release["url"],
        "sha256": digest,
        **configured,
    }


def copy_suite_documents(suite: Path) -> None:
    for name in ("README.md", "README_zh.md"):
        shutil.copy2(ROOT / "packaging" / "portable" / name, suite / name)
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, suite / name)
    shutil.copytree(ROOT / "LICENSES", suite / "LICENSES", dirs_exist_ok=True)


def archive_directory(folder: Path, target_zip: Path) -> None:
    if target_zip.exists():
        target_zip.unlink()
    if host_os() == "macos":
        run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", folder, target_zip], cwd=folder.parent)
        return
    with zipfile.ZipFile(target_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(folder.parent))


def release_suite_name(key: str, tag: str) -> str:
    """Use the release tag verbatim as a portable archive/directory suffix."""
    if tag and (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+-]*', tag) or tag.endswith('.')):
        raise ValueError('Release tag must be a filename-safe version using letters, digits, dot, underscore, plus or hyphen, without a trailing dot.')
    if key == 'macos-amd64-native':
        key = 'macos-Intel-native'
    return f'AnnotationReviewer-{key}' + (f'-{tag}' if tag else '')

def sign(path: Path, identity: str, *, outer: bool = False) -> None:
    cmd = ["codesign", "--force", "--sign", identity]
    if identity != "-":
        cmd.extend(["--options", "runtime", "--timestamp"])
    cmd.append(str(path))
    subprocess.run(cmd, check=True)
    if outer:
        subprocess.run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", str(path)], check=True)


def sign_bundle(bundle: Path, identity: str) -> None:
    if not (bundle / "Contents" / "Info.plist").is_file():
        raise RuntimeError(f"Not a macOS app bundle: {bundle}")
    # Mach-O files can have no extension (main executable / ffmpeg / worker).
    # Never follow symlinks, and sign each distinct real Mach-O file once.
    candidates = []
    for path in bundle.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        # codesign treats Contents/MacOS/CFBundleExecutable as the enclosing
        # .app. Signing it as an individual file before nested code is sealed
        # inadvertently signs the whole bundle prematurely.
        if (
            path.parent.name == "MacOS"
            and path.parent.parent.name == "Contents"
            and path.parent.parent.parent.suffix == ".app"
        ):
            # codesign on an app's CFBundleExecutable may implicitly operate
            # on the whole bundle before its embedded resource seal is ready.
            # Sign the nested and outer .app directories in depth order below.
            continue
        if path.suffix not in {".dylib", ".so", ""} and not (path.stat().st_mode & 0o111):
            continue
        kind = subprocess.run(["file", "-b", str(path)], capture_output=True, text=True, check=True).stdout
        if "Mach-O" in kind:
            candidates.append(path)
    for path in sorted(candidates, key=lambda x: (len(x.parts), str(x)), reverse=True):
        sign(path, identity)
    # Sign nested framework/bundle directories after their embedded binaries.
    nested = [p for p in bundle.rglob("*") if p.is_dir() and not p.is_symlink() and
              p.suffix in {".framework", ".app", ".xpc", ".appex"}]
    for path in sorted(nested, key=lambda x: len(x.parts), reverse=True):
        sign(path, identity)
    sign(bundle, identity, outer=True)


def notarize_bundle(app: Path, archive: Path, profile: str) -> None:
    """Notarize already Developer-ID-signed code using a local keychain profile."""
    app, archive = app.resolve(), archive.resolve()
    if not (app / "Contents/Info.plist").is_file() or not profile:
        raise ValueError("Specify an app bundle and a notarytool keychain profile.")
    run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", app])
    info = subprocess.run(["codesign", "-dv", "--verbose=4", str(app)],
                          capture_output=True, text=True, check=True)
    if "Authority=Developer ID Application:" not in info.stderr + info.stdout:
        raise ValueError("Notarization requires a Developer ID Application signature.")
    with tempfile.TemporaryDirectory(prefix="ar-notarize-") as folder:
        submitted = Path(folder) / "submit.zip"
        run(["ditto", "-c", "-k", "--keepParent", app, submitted])
        run(["xcrun", "notarytool", "submit", submitted, "--keychain-profile", profile, "--wait"])
    run(["xcrun", "stapler", "staple", app])
    run(["xcrun", "stapler", "validate", app])
    run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", app])
    archive.parent.mkdir(parents=True, exist_ok=True)
    run(["ditto", "-c", "-k", "--keepParent", app, archive])


def validate_suite(suite: Path, target: str, *, media_runtime: bool = True) -> None:
    """Check real imports, worker JSON and helper loading from an unrelated CWD.

    This is a dependency/portable-path check, not a desktop playback acceptance.
    """
    suite = suite.resolve()
    if target == "macos":
        app = suite if suite.suffix == ".app" else suite / (APP_NAME + ".app")
        gui = app / "Contents/MacOS" / APP_NAME
        worker = app / "Contents/Helpers" / (WORKER_NAME + ".app") / "Contents/MacOS" / WORKER_NAME
        runtime = app / "Contents/Helpers/media-runtime"
        run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", app])
    else:
        suffix = ".exe" if target == "windows" else ""
        gui = suite / (APP_NAME + suffix)
        worker = suite / WORKER_NAME / (WORKER_NAME + suffix)
        runtime = suite / "runtime"
    env = dict(os.environ)
    if target == "linux":
        env.pop("LD_LIBRARY_PATH", None)
        env.pop("LD_PRELOAD", None)
    with tempfile.TemporaryDirectory(prefix="ar-suite-check-") as folder:
        cwd = Path(folder)
        run([gui, "--verify-gui-imports"], cwd=cwd, env=env, timeout=120)
        result = subprocess.run([str(worker), "--probe-device", "--device", "cpu"],
                                cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
        print(result.stdout, end="", flush=True)
        probe_ok = False
        for line in result.stdout.splitlines():
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if isinstance(payload, dict) and payload.get("event") == "device_probe" and payload.get("ok"):
                probe_ok = True
        if result.returncode or not probe_ok:
            raise RuntimeError(f"InferenceWorker device_probe failed (exit {result.returncode}): {result.stderr[-2000:]}")
        if media_runtime:
            suffix = ".exe" if target == "windows" else ""
            for name in ("ffmpeg", "ffprobe"):
                run([runtime / "bin" / (name + suffix), "-version"], cwd=cwd, env=env, timeout=30)
            run([gui, "--diagnose"], cwd=cwd, env=env, timeout=120)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build separate self-contained GUI and InferenceWorker bundles.")
    parser.add_argument("--target", choices=["current", "windows", "macos", "linux"], default="current")
    parser.add_argument("--arch", choices=["amd64", "arm64"], default=None)
    parser.add_argument("--worker-flavor", choices=["auto", "cuda", "cpu", "native"], default="auto")
    parser.add_argument("--bootstrap-python", default=os.environ.get("PYTHON_FOR_BUILD", sys.executable))
    parser.add_argument("--clean", action="store_true", help="Recreate build virtual environments and outputs.")
    parser.add_argument("--skip-install", action="store_true")
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--release-tag", default=os.environ.get("AR_RELEASE_TAG", ""),
                        help="Version suffix for the suite and archive; defaults to AR_RELEASE_TAG.")
    parser.add_argument(
        "--skip-media-runtime", "--skip-mpv-dev",
        dest="skip_media_runtime",
        action="store_true",
        help="Do not download and bundle the published shared media runtime.",
    )
    parser.add_argument(
        "--media-runtime-tag",
        default=os.environ.get("AR_MEDIA_RUNTIME_TAG", "").strip(),
        help="Optional media-runtime release tag. Blank selects the newest complete runtime release.",
    )
    parser.add_argument("--plan", action="store_true", help="Validate and print the build plan without installing or building.")
    parser.add_argument("--validate-suite", type=Path, help="Check an existing suite or .app without rebuilding.")
    parser.add_argument("--notarize-app", type=Path, help="Notarize an existing Developer-ID-signed .app.")
    parser.add_argument("--notary-profile", default=os.environ.get("AR_NOTARY_PROFILE", ""))
    parser.add_argument("--notarized-archive", type=Path, help="Output ZIP for --notarize-app.")
    args = parser.parse_args()
    if args.validate_suite and args.notarize_app:
        parser.error("Choose either validation or notarization.")
    if args.validate_suite:
        validate_suite(args.validate_suite, host_os(), media_runtime=not args.skip_media_runtime)
        return 0
    if args.notarize_app:
        if host_os() != "macos" or not args.notarized_archive or not args.notary_profile:
            parser.error("Notarization requires macOS, --notary-profile and --notarized-archive.")
        notarize_bundle(args.notarize_app, args.notarized_archive, args.notary_profile)
        return 0

    target = host_os() if args.target == "current" else args.target
    arch = args.arch or host_arch()
    if target != host_os():
        raise SystemExit(
            f"Cross-platform packaging is not supported: host={host_os()}, target={target}. "
            "Run this script on the target OS or use GitHub Actions."
        )
    if arch != host_arch():
        raise SystemExit(f"Build Python architecture mismatch: host={host_arch()}, requested={arch}.")
    flavor = args.worker_flavor
    if flavor == "auto":
        flavor = "cuda" if target == "windows" else ("native" if target == "macos" else "cpu")
    if target == "macos":
        flavor = "native"

    key = f"{target}-{arch}-{flavor}"
    build_root = ROOT / "build-output" / key
    release_root = ROOT / "release"
    suite = release_root / release_suite_name(key, args.release_tag)
    env_root = ROOT / ".build-envs"
    gui_env = env_root / f"gui-{target}-{arch}"
    worker_env = env_root / f"worker-{key}"
    plan = {
        "host": {"os": host_os(), "arch": host_arch(), "python": sys.version.split()[0]},
        "target": {"os": target, "arch": arch, "worker_flavor": flavor},
        "gui_environment": str(gui_env),
        "worker_environment": str(worker_env),
        "suite": str(suite),
        "release_tag": args.release_tag,
        "packager": "PyInstaller onedir",
        "media_runtime_tag": args.media_runtime_tag or "latest-complete",
    }
    print(json.dumps(plan, indent=2, ensure_ascii=False))
    if args.plan:
        return 0
    if sys.version_info[:2] != PYTHON_MINOR:
        raise SystemExit(f"Use Python {PYTHON_MINOR[0]}.{PYTHON_MINOR[1]} to build; current is {sys.version.split()[0]}.")

    # Fail before installing dependencies and pin the exact runtime for this build.
    runtime = None if args.skip_media_runtime else resolve_media_runtime_asset(target, arch, args.media_runtime_tag)
    if args.clean:
        for path in (build_root, suite):
            if path.exists():
                shutil.rmtree(path)
    build_root.mkdir(parents=True, exist_ok=True)
    release_root.mkdir(parents=True, exist_ok=True)

    bootstrap = args.bootstrap_python
    gui_py = recreate_venv(gui_env, bootstrap, args.clean)
    worker_py = recreate_venv(worker_env, bootstrap, args.clean)
    if not args.skip_install:
        install_requirements(gui_py, PACKAGING_ROOT / "requirements-gui.txt")
        install_torch(worker_py, target, flavor)
        install_requirements(worker_py, PACKAGING_ROOT / "requirements-worker.txt")
        keep_only_headless_opencv(worker_py)

    run([gui_py, "-c", "import cv2,numpy,pandas,psutil,shiboken6; from PySide6 import QtCore,QtGui,QtWidgets; print('GUI dependencies OK', QtCore.qVersion())"])
    # Check the selected platform before freezing it; a different platform's
    # optional source-check runner must not block this build.
    run([gui_py, "-m", "unittest", "discover", "-s", "tests", "-p", "test_help_and_resources.py", "-v"])
    run([worker_py, "-c", "import torch,torchvision,ultralytics,cv2,skimage,scipy; print(torch.__version__, torch.version.cuda)"])
    run([worker_py, ROOT / "inference" / "inference_worker.py", "--probe-device", "--device", "cpu"])

    started = time.perf_counter()
    gui_bundle = pyinstaller_gui(gui_py, build_root)
    worker_bundle = pyinstaller_worker(worker_py, build_root)

    if suite.exists():
        shutil.rmtree(suite)
    suite.mkdir(parents=True)
    mac_app = suite / f"{APP_NAME}.app"
    if target == "macos":
        shutil.copytree(gui_bundle, mac_app, symlinks=True)
        contents = mac_app / "Contents"
        mac_bin = contents / "MacOS"
        helpers = contents / "Helpers"
        resources = contents / "Resources"
        resources.mkdir(parents=True, exist_ok=True)
        helpers.mkdir(parents=True, exist_ok=True)
        shutil.copytree(worker_bundle, helpers / f"{WORKER_NAME}.app", symlinks=True)
        shutil.copytree(ROOT / "presets_inference", resources / "presets_inference")
    else:
        copy_tree_contents(gui_bundle, suite)
        shutil.copytree(worker_bundle, suite / WORKER_NAME, symlinks=True)
    shutil.copytree(ROOT / "presets_inference", suite / "presets_inference")
    shutil.copytree(ROOT / "translations", suite / "translations")
    # macOS keeps an immutable template inside Resources and an editable sibling
    # settings.ini for portable use. Windows/Linux retain their onedir layout.
    shutil.copy2(ROOT / f"settings.{target}.ini", suite / "settings.ini")

    third_party: dict[str, object] = {}
    if runtime is not None:
        third_party["media_runtime"] = add_media_runtime(suite, build_root, target, runtime)

    if target == "macos":
        import plistlib
        mac_bin = mac_app / "Contents" / "MacOS"
        resources = mac_app / "Contents" / "Resources"
        if (suite / "runtime").is_dir():
            # Apple's signed Bundle conventions prohibit miscellaneous data
            # beneath Contents/MacOS or embedded code under Resources.
            staged = suite / "runtime"
            helpers = mac_app / "Contents" / "Helpers"
            frameworks = mac_app / "Contents" / "Frameworks"
            lib_dest = frameworks / "media-runtime" / "lib"
            exe_dest = helpers / "media-runtime" / "bin"
            lib_dest.parent.mkdir(parents=True, exist_ok=True)
            exe_dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(staged / "lib"), str(lib_dest))
            shutil.move(str(staged / "bin"), str(exe_dest))
            docs_dest = resources / "media-runtime"
            shutil.move(str(staged), str(docs_dest))
            # Previously binaries used @loader_path/../lib. Preserve that
            # search path and add the relocated Frameworks location; perform
            # all install_name_tool mutations BEFORE signing.
            for name in ("ffmpeg", "ffprobe"):
                executable = exe_dest / name
                if not executable.is_file():
                    raise RuntimeError(f"Missing media executable: {executable}")
                subprocess.run(["install_name_tool", "-add_rpath",
                    "@loader_path/../../../Frameworks/media-runtime/lib",
                    str(executable)], check=True)
        # Keep an editable sibling settings.ini for a true portable build.
        # Also preserve a signed immutable default INSIDE the app; moving just
        # the .app to another location transparently falls back to user config.
        # Neither variant writes user settings into the signed bundle.
        shutil.copy2(suite / "settings.ini", resources / "settings.macos.ini")
        (suite / "models").mkdir(exist_ok=True)
        (suite / "cache").mkdir(exist_ok=True)
        script_dest = suite / "cleanup_macos.command"
        shutil.copy2(ROOT / "packaging" / "cleanup_macos.command", script_dest)
        script_dest.chmod(script_dest.stat().st_mode | 0o111)
        info_path = mac_app / "Contents" / "Info.plist"
        with info_path.open("rb") as stream:
            info = plistlib.load(stream)
        info["CFBundleIdentifier"] = "com.trhy123.AnnotationReviewer"
        # Apple requires numeric CFBundleVersion values. The release filename
        # can still contain arbitrary build labels such as build-123.
        numeric_version = args.release_tag if re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", args.release_tag) else "0.0.0"
        info["CFBundleShortVersionString"] = numeric_version
        info["CFBundleVersion"] = numeric_version
        info["LSMinimumSystemVersion"] = "13.0"
        with info_path.open("wb") as stream:
            plistlib.dump(info, stream)
        worker_exe = mac_app / "Contents" / "Helpers" / f"{WORKER_NAME}.app" / "Contents" / "MacOS" / WORKER_NAME
        gui_exe = mac_bin / APP_NAME
    else:
        (suite / "models").mkdir(exist_ok=True)
        (suite / "inference_results").mkdir(exist_ok=True)
        (suite / "runtime").mkdir(exist_ok=True)
        worker_exe = suite / WORKER_NAME / (f"{WORKER_NAME}.exe" if target == "windows" else WORKER_NAME)
        gui_exe = suite / (f"{APP_NAME}.exe" if target == "windows" else APP_NAME)

    copy_suite_documents(suite)

    metadata = {
        **plan,
        "built_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_seconds": round(time.perf_counter() - started, 1),
        "worker_pre_sign_sha256" if target == "macos" else "worker_sha256": hash_file(worker_exe),
        "third_party": third_party,
    }
    metadata_path = (mac_app / "Contents" / "Resources" / "BUILD_INFO.json") if target == "macos" else (suite / "BUILD_INFO.json")
    metadata_path.write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
    if target == "macos":
        # Complete all bundle mutations before the inside-out code signature.
        sign_bundle(mac_app, os.environ.get("AR_MACOS_SIGN_IDENTITY", "-"))
    validate_suite(suite, target, media_runtime=not args.skip_media_runtime)
    print(f"[OK] Suite: {suite}")
    if args.archive:
        archive = release_root / f"{suite.name}.zip"
        archive_directory(suite, archive)
        print(f"[OK] Archive: {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
