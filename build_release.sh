#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
TARGET="linux"
ARCH="amd64"
FLAVOR="cpu"
if [[ "$(uname -s)" == "Darwin" ]]; then TARGET="macos"; FLAVOR="native"; fi
if [[ "$(uname -m)" == "arm64" || "$(uname -m)" == "aarch64" ]]; then ARCH="arm64"; fi
python3.12 build_release.py --target "$TARGET" --arch "$ARCH" --worker-flavor "$FLAVOR" --clean --archive
