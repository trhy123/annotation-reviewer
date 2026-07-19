# Packaging architecture

The package uses **PyInstaller onedir**, not Nuitka onefile. PyInstaller avoids
Nuitka's very large statically linked GUI executable, while onedir avoids a
self-extraction step. The GUI and detection worker are built in separate fresh
Python 3.12 virtual environments and are placed in sibling directories.

Run `build_release.py --plan` to inspect the target. The script refuses actual
cross-compilation; `.github/workflows/build.yml` runs it on native Windows and
macOS hosts.

Windows defaults to PyTorch 2.11.0 / torchvision 0.26.0 from the CUDA 13.0 wheel
index. Override `AR_TORCH_VERSION`, `AR_TORCHVISION_VERSION`, or
`AR_TORCH_INDEX_URL` when a different official wheel is required.

Ultralytics declares the GUI-enabled `opencv-python` wheel. The build script
removes that wheel after dependency resolution and force-restores the same
version of `opencv-python-headless`, preventing two overlapping cv2 packages in
the final worker environment.

On macOS the release ZIP is created with `ditto`, not Python's generic ZIP
writer, to preserve `.app` executable bits, framework symlinks and metadata.

The build creates `.build-envs/` and `build-output/` in the source directory.
Both are disposable after a successful build; `release/` contains the deliverable
suite and ZIP. Keeping `.build-envs/` only saves dependency installation time for
subsequent `-NoClean` builds.
