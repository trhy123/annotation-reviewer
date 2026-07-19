from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Iterable

APP_NAME = "AnnotationReviewer"
WORKER_NAME = "DetectionWorker"
PYTHON_MINOR = (3, 12)
DEFAULT_TORCH_VERSION = "2.11.0"
DEFAULT_TORCHVISION_VERSION = "0.26.0"
DEFAULT_CUDA_INDEX = "https://download.pytorch.org/whl/cu130"
DEFAULT_CPU_INDEX = "https://download.pytorch.org/whl/cpu"

ROOT = Path(__file__).resolve().parent


def host_os() -> str:
    name = platform.system().lower()
    return {"windows": "windows", "darwin": "macos", "linux": "linux"}.get(name, name)


def host_arch() -> str:
    name = platform.machine().lower()
    return {
        "x86_64": "amd64", "amd64": "amd64", "x64": "amd64",
        "arm64": "arm64", "aarch64": "arm64",
    }.get(name, name)


def run(command: Iterable[str | Path], *, cwd: Path = ROOT, env: dict[str, str] | None = None, log: Path | None = None) -> None:
    command = [str(x) for x in command]
    print("[RUN]", subprocess.list2cmdline(command) if os.name == "nt" else " ".join(command), flush=True)
    if log is None:
        subprocess.run(command, cwd=cwd, env=env, check=True)
        return
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8", errors="replace") as fh:
        fh.write("\n[RUN] " + " ".join(command) + "\n")
        fh.flush()
        process = subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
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
    command = [py, "-m", "pip", "install", "--disable-pip-version-check", "--no-cache-dir", f"torch=={torch_version}", f"torchvision=={vision_version}"]
    custom_index = os.environ.get("AR_TORCH_INDEX_URL", "").strip()
    if custom_index:
        command += ["--index-url", custom_index]
    elif target in {"windows", "linux"}:
        command += ["--index-url", DEFAULT_CUDA_INDEX if worker_flavor == "cuda" else DEFAULT_CPU_INDEX]
    # macOS wheels from PyPI contain CPU and, on supported Apple hardware, MPS.
    run(command)


def pyinstaller_gui(py: Path, build_root: Path) -> Path:
    dist = build_root / "gui-dist"
    work = build_root / "gui-work"
    spec = build_root / "spec"
    for item in (dist, work, spec):
        if item.exists(): shutil.rmtree(item)
        item.mkdir(parents=True, exist_ok=True)
    args = [
        py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--windowed",
        "--name", APP_NAME, "--contents-directory", "_internal",
        "--distpath", dist, "--workpath", work, "--specpath", spec,
        "--additional-hooks-dir", ROOT / "hooks",
        "--hidden-import", "PySide6.QtOpenGL", "--hidden-import", "PySide6.QtOpenGLWidgets",
        "--exclude-module", "torch", "--exclude-module", "torchvision",
        "--exclude-module", "ultralytics", "--exclude-module", "skimage",
        "--exclude-module", "scipy", "--exclude-module", "matplotlib",
        "--exclude-module", "IPython", "--exclude-module", "notebook",
        "--exclude-module", "PySide6.QtWebEngineCore", "--exclude-module", "PySide6.QtWebEngineWidgets",
        "--exclude-module", "PySide6.QtQml", "--exclude-module", "PySide6.QtQuick",
        ROOT / "visualize_annotation_reviewer.py",
    ]
    run(args, log=build_root / "gui-build.log")
    if host_os() == "macos":
        candidates = list(dist.glob(f"{APP_NAME}.app")) + list(dist.glob("*.app"))
        if not candidates: raise RuntimeError("PyInstaller did not create a macOS .app bundle")
        return candidates[0]
    candidate = dist / APP_NAME
    if not candidate.exists(): raise RuntimeError(f"GUI bundle missing: {candidate}")
    return candidate


def pyinstaller_worker(py: Path, build_root: Path) -> Path:
    dist = build_root / "worker-dist"
    work = build_root / "worker-work"
    spec = build_root / "spec-worker"
    for item in (dist, work, spec):
        if item.exists(): shutil.rmtree(item)
        item.mkdir(parents=True, exist_ok=True)
    args = [
        py, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--console",
        "--name", WORKER_NAME, "--contents-directory", "_internal",
        "--distpath", dist, "--workpath", work, "--specpath", spec,
        "--additional-hooks-dir", ROOT / "hooks",
        "--runtime-hook", ROOT / "hooks" / "runtime-worker.py",
        "--collect-data", "ultralytics",
        "--hidden-import", "skimage.metrics", "--hidden-import", "scipy.optimize",
        "--hidden-import", "matplotlib.backends.backend_agg",
        "--hidden-import", "ultralytics.trackers", "--hidden-import", "ultralytics.models.yolo",
        "--exclude-module", "PySide6", "--exclude-module", "tkinter",
        "--exclude-module", "matplotlib.backends.backend_qt",
        "--exclude-module", "matplotlib.backends.backend_qtagg",
        "--exclude-module", "matplotlib.backends.backend_qt5",
        "--exclude-module", "matplotlib.backends.backend_qt5agg",
        "--exclude-module", "matplotlib.backends.backend_tkagg",
        "--exclude-module", "IPython", "--exclude-module", "notebook", "--exclude-module", "jupyter",
        ROOT / "detection_worker.py",
    ]
    run(args, log=build_root / "worker-build.log")
    candidate = dist / WORKER_NAME
    if not candidate.exists(): raise RuntimeError(f"Worker bundle missing: {candidate}")
    return candidate


def copy_tree_contents(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        target = destination / item.name
        if item.is_dir(): shutil.copytree(item, target, dirs_exist_ok=True)
        else: shutil.copy2(item, target)


def hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""): h.update(chunk)
    return h.hexdigest()


def archive_directory(folder: Path, target_zip: Path) -> None:
    if target_zip.exists():
        target_zip.unlink()
    if host_os() == "macos":
        # ditto preserves executable bits, framework symlinks and app metadata.
        run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", folder, target_zip], cwd=folder.parent)
        return
    with zipfile.ZipFile(target_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(folder.parent))


def main() -> int:
    parser = argparse.ArgumentParser(description="Build separate self-contained GUI and DetectionWorker bundles.")
    parser.add_argument("--target", choices=["current", "windows", "macos", "linux"], default="current")
    parser.add_argument("--arch", choices=["amd64", "arm64"], default=None)
    parser.add_argument("--worker-flavor", choices=["auto", "cuda", "cpu", "native"], default="auto")
    parser.add_argument("--bootstrap-python", default=os.environ.get("PYTHON_FOR_BUILD", sys.executable))
    parser.add_argument("--clean", action="store_true", help="Recreate build virtual environments and outputs.")
    parser.add_argument("--skip-install", action="store_true")
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--plan", action="store_true", help="Validate and print the build plan without installing or building.")
    args = parser.parse_args()

    target = host_os() if args.target == "current" else args.target
    arch = args.arch or host_arch()
    if target != host_os():
        raise SystemExit(f"Cross-platform packaging is not supported: host={host_os()}, target={target}. Run this script on the target OS or use GitHub Actions.")
    if arch != host_arch():
        raise SystemExit(f"Build Python architecture mismatch: host={host_arch()}, requested={arch}.")
    flavor = args.worker_flavor
    if flavor == "auto": flavor = "cuda" if target == "windows" else ("native" if target == "macos" else "cpu")
    if target == "macos": flavor = "native"

    key = f"{target}-{arch}-{flavor}"
    build_root = ROOT / "build-output" / key
    release_root = ROOT / "release"
    suite = release_root / f"AnnotationReviewerSuite-{key}"
    env_root = ROOT / ".build-envs"
    gui_env = env_root / f"gui-{target}-{arch}"
    worker_env = env_root / f"worker-{key}"
    plan = {
        "host": {"os": host_os(), "arch": host_arch(), "python": sys.version.split()[0]},
        "target": {"os": target, "arch": arch, "worker_flavor": flavor},
        "gui_environment": str(gui_env), "worker_environment": str(worker_env),
        "suite": str(suite), "packager": "PyInstaller onedir",
    }
    print(json.dumps(plan, indent=2, ensure_ascii=False))
    if args.plan:
        return 0
    if sys.version_info[:2] != PYTHON_MINOR:
        raise SystemExit(f"Use Python {PYTHON_MINOR[0]}.{PYTHON_MINOR[1]} to build; current is {sys.version.split()[0]}.")

    if args.clean:
        for path in (build_root, suite):
            if path.exists(): shutil.rmtree(path)
    build_root.mkdir(parents=True, exist_ok=True)
    release_root.mkdir(parents=True, exist_ok=True)

    bootstrap = args.bootstrap_python
    gui_py = recreate_venv(gui_env, bootstrap, args.clean)
    worker_py = recreate_venv(worker_env, bootstrap, args.clean)
    if not args.skip_install:
        install_requirements(gui_py, ROOT / "requirements-gui.txt")
        install_torch(worker_py, target, flavor)
        install_requirements(worker_py, ROOT / "requirements-worker.txt")
        keep_only_headless_opencv(worker_py)

    run([gui_py, "-c", "import PySide6,cv2,numpy,pandas,psutil; print('GUI dependencies OK')"])
    run([worker_py, "-c", "import torch,torchvision,ultralytics,cv2,skimage,scipy; print(torch.__version__, torch.version.cuda)"])
    run([worker_py, ROOT / "detection_worker.py", "--probe-device", "--device", "cpu"])

    started = time.perf_counter()
    gui_bundle = pyinstaller_gui(gui_py, build_root)
    worker_bundle = pyinstaller_worker(worker_py, build_root)

    if suite.exists(): shutil.rmtree(suite)
    suite.mkdir(parents=True)
    if target == "macos":
        shutil.copytree(gui_bundle, suite / gui_bundle.name, symlinks=True)
    else:
        copy_tree_contents(gui_bundle, suite)
    shutil.copytree(worker_bundle, suite / WORKER_NAME, symlinks=True)
    shutil.copy2(ROOT / f"settings.{target}.ini", suite / "settings.ini")
    (suite / "models").mkdir(exist_ok=True)
    (suite / "detection_results").mkdir(exist_ok=True)
    (suite / "runtime").mkdir(exist_ok=True)
    shutil.copy2(ROOT / "DEPLOYMENT.md", suite / "README.txt")

    worker_exe = suite / WORKER_NAME / (f"{WORKER_NAME}.exe" if target == "windows" else WORKER_NAME)
    if target == "macos":
        gui_exe = suite / f"{APP_NAME}.app" / "Contents" / "MacOS" / APP_NAME
    else:
        gui_exe = suite / (f"{APP_NAME}.exe" if target == "windows" else APP_NAME)
    run([gui_exe, "--smoke-test"], cwd=suite)
    run([worker_exe, "--probe-device", "--device", "cpu"], cwd=suite)
    metadata = {
        **plan,
        "built_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_seconds": round(time.perf_counter() - started, 1),
        "worker_sha256": hash_file(worker_exe),
    }
    (suite / "BUILD_INFO.json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[OK] Suite: {suite}")
    if args.archive:
        archive = release_root / f"{suite.name}.zip"
        archive_directory(suite, archive)
        print(f"[OK] Archive: {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
