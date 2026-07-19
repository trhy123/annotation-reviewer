#!/bin/zsh
set -e
cd "$(dirname "$0")"
exec ./build_release.sh "$@"
