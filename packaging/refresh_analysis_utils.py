"""Refresh the copyable utils package from the public source allowlist."""
from pathlib import Path
import tomllib

from sync_public_release import (BACKEND_CONFIG, PUBLIC_EXAMPLE_FILES, SHARED_MODULES,
                                 UTILS, standalone_utils)

ROOT = Path(__file__).resolve().parents[1]


def generated_files():
    def content(path):
        return (ROOT / path).read_bytes().replace(b"\r\n", b"\n")

    version = tomllib.loads(content(BACKEND_CONFIG).decode())["project"]["version"]
    sources = {name: content(name) for name in SHARED_MODULES}
    helpers = {name: content(name) for name in PUBLIC_EXAMPLE_FILES
               if name.startswith(UTILS + "/") and name.endswith(".py") and name not in SHARED_MODULES.values()}
    return standalone_utils(sources, helpers, version)


if __name__ == "__main__":
    for name, data in generated_files().items():
        if name in SHARED_MODULES.values() or name.endswith("_release.json"):
            (ROOT / name).write_bytes(data)
