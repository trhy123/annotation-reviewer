#!/usr/bin/env python3
"""Sign nested macOS bundle code from the inside out, then the outer .app.

Test builds use ad-hoc (-) signatures. Official distribution requires an Apple
Developer ID Application identity and separate notarization; ad-hoc signing
alone does NOT satisfy Gatekeeper for downloaded apps.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys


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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("app", type=Path)
    parser.add_argument("--identity", default=os.environ.get("AR_MACOS_SIGN_IDENTITY", "-"))
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("macOS signing requires macOS")
    sign_bundle(args.app.resolve(), args.identity)
    print(f"macOS bundle signed and verified ({'ad-hoc / testing only' if args.identity == '-' else 'Developer ID'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
