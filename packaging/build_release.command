#!/bin/zsh
set -e
cd "$(dirname "$0")"
exec /bin/bash ./build_release.sh "$@"
