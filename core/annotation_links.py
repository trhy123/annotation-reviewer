"""Container-independent source-video discovery for annotation files."""
import json
import os
from pathlib import Path

from inference.inference_artifacts import clean_video_stem

VIDEO_SUFFIXES = {'.avi', '.mp4', '.mov', '.mkv', '.wmv', '.m4v', '.mts', '.m2ts',
                  '.ts', '.mpg', '.mpeg', '.webm', '.flv', '.asf', '.3gp', '.vob'}


def corresponding_videos(annotation_path, sources=(), search_dirs=()):
    """sources contains (decoded metadata dict, its relative-path base directory).

    A CSV, SQLite or other loader supplies metadata without changing this resolver.
    Explicit existing paths win over bounded, exact-stem filename discovery.
    """
    annotation = Path(annotation_path).resolve()
    sources = list(sources)
    sidecar = annotation.with_suffix('.metadata.json')
    if sidecar.is_file():
        try:
            data = json.loads(sidecar.read_text(encoding='utf-8-sig'))
            if isinstance(data, dict):
                sources.append((data, sidecar.parent))
        except (OSError, ValueError):
            pass
    folders = list(dict.fromkeys(Path(folder).resolve() for folder in
                               (annotation.parent, annotation.parent.parent, *search_dirs)))
    explicit, names = set(), set()
    for metadata, base in sources:
        if not isinstance(metadata, dict):
            continue
        for key in ('origin_video_file', 'video_path', 'video', 'video_name'):
            value = metadata.get(key)
            if not isinstance(value, str) or not value.strip() or value.lower() in ('nan', 'none'):
                continue
            path = Path(os.path.expandvars(value.strip())).expanduser()
            resolved = path if path.is_absolute() else Path(base)/path
            if resolved.is_file() and resolved.suffix.lower() in VIDEO_SUFFIXES:
                explicit.add(resolved.resolve())
            else:
                # A moved dataset may retain an obsolete absolute source path.
                names.add(Path(value.replace('\\', '/')).name.casefold())
    if explicit:
        return sorted(explicit, key=lambda path: str(path).casefold())
    candidates = [path.resolve() for folder in folders if folder.is_dir()
                  for path in folder.iterdir() if path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES]
    recorded = {path for path in candidates if path.name.casefold() in names or path.stem.casefold() in names}
    if recorded:
        return sorted(recorded, key=lambda path: str(path).casefold())
    stem = clean_video_stem(annotation).casefold()
    stems = {stem, stem.removesuffix('_manual_merged')}
    return sorted({path for path in candidates if path.stem.casefold() in stems},
                  key=lambda path: str(path).casefold())
