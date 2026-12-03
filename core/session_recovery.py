from __future__ import annotations

import hashlib
import json
import os
import pickle
import re
import shutil
import tempfile
import sys
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
from app.paths import application_data_root


# System default for installed macOS apps; the portable settings.ini overrides
# this with "cache/recovery" and "cache/overlay_layers" relative to its folder.
RUNTIME_ROOT = (Path.home() / "Library" / "Caches" / "AnnotationReviewer") if sys.platform == "darwin" else (Path(tempfile.gettempdir()) / "AnnotationReviewerGUI")
DEFAULT_RECOVERY_DIR = RUNTIME_ROOT / "recovery"
DEFAULT_LAYER_CACHE_DIR = RUNTIME_ROOT / "overlay_layers"
RECOVERY_FORMAT = 2
RECOVERY_MANIFEST_FORMAT = 2

_RECOVERY_META_KEYS = {
    "format",
    "bout_id",
    "created_at",
    "reason",
}
_RECOVERY_HISTORY_KEYS = {
    "manual_undo_stack",
    "manual_redo_stack",
    "manual_history_entries",
    "history_sequence",
}
_RECOVERY_MANUAL_KEYS = {
    "manual_track_path",
    "manual_metadata",
    "manual_bundle",
    "manual_points_by_frame",
}
_RECOVERY_MATCH_KEYS = {
    "manual_match_df",
    "manual_summary_df",
    "manual_match_preview_uids",
    "manual_match_preview_active",
    "manual_match_source_revision",
    "manual_match_overrides",
    "consumed_source_preview_rows_by_frame",
}
_RECOVERY_CAMERA_KEYS = {
    "camera_motion_keyframes",
    "camera_motion_by_frame",
    "camera_undo_stack",
    "camera_redo_stack",
    "camera_anchor_count",
    "camera_anchor_names",
    "camera_motion_model",
    "active_camera_anchor_index",
    "selected_camera_anchor_index",
}


def runtime_path(value: Any, default: Path) -> Path:
    text = str(value or "").strip()
    text = re.sub(
        r"%([^%]+)%",
        lambda match: os.environ.get(match.group(1), match.group(0)),
        text,
    )
    text = os.path.expandvars(text)
    path = Path(text).expanduser() if text else Path(default)
    if not path.is_absolute():
        return (application_data_root() / path).resolve()
    return path


def snapshot_bout_component(value: Any) -> str:
    """Return a short Windows-safe bout identifier for snapshot filenames."""
    text = str(value or "").strip()
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", text)
    text = re.sub(r"\s+", "_", text).strip(" ._")
    return text[:120] or "untitled"


class SessionRecoveryStore:
    """Atomic snapshots isolated by process session.

    Each running instance owns a unique subdirectory.  Stale subdirectories
    whose PID is no longer alive are recovery candidates; live instances are
    never mistaken for crashed sessions and never share a lock or snapshot.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.sessions_directory = self.directory / "sessions"
        self.manual_directory = self.directory / "manual"
        self.session_id = f"{int(time.time() * 1000)}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.session_directory = self.sessions_directory / self.session_id
        self.lock_path = self.session_directory / "running.lock"
        self.snapshot_path = self.session_directory / "annotation_reviewer_untitled_autosave.manifest.json"
        self.restore_snapshot_path: Path | None = None
        self._started = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reviewer-recovery")
        self._lock = threading.Lock()
        self._writing = False
        self._pending: dict[str, Any] | None = None
        self.last_error = ""
        self.last_saved_at = 0.0
        self.last_write_stats: dict[str, Any] = {}

    def begin_session(self) -> bool:
        if self._started:
            return self.restore_snapshot_path is not None and self.restore_snapshot_path.exists()
        self.sessions_directory.mkdir(parents=True, exist_ok=True)
        # Publish this process' lock before scanning other sessions.  This
        # prevents two instances started together from deleting one another's
        # not-yet-initialized session directory.
        self.session_directory.mkdir(parents=True, exist_ok=True)
        self.lock_path.write_text(f"pid={os.getpid()}\nstarted={time.time():.6f}\n", encoding="utf-8")
        self._started = True
        self.restore_snapshot_path = self._newest_stale_snapshot()
        return self.restore_snapshot_path is not None

    def has_snapshot(self) -> bool:
        path = self.restore_snapshot_path or self.snapshot_path
        return path.exists()

    def list_restore_snapshots(self) -> list[Path]:
        """Return recoverable snapshots from stale application sessions.

        Both the current and previous incremental manifests are exposed so the
        startup recovery dialog can let the user choose between them.  Manual
        snapshots are opened separately from the application's settings page.
        """
        return self._stale_snapshot_candidates()

    @staticmethod
    def _manifest_candidates(session_directory: Path) -> list[Path]:
        return sorted(
            session_directory.glob("annotation_reviewer_*_autosave*.manifest.json"),
            key=lambda path: path.stat().st_mtime if path.exists() else 0.0,
            reverse=True,
        )

    def _resolve_load_target(self, path: Path) -> Path:
        """Resolve a selected recovery file to a complete snapshot.

        Incremental autosaves consist of a manifest plus content-addressed
        component pickle files.  A component is not independently loadable;
        when one is selected in a file dialog, use the newest manifest in that
        session directory instead of reporting the component as an unsupported
        legacy snapshot.
        """
        target = Path(path)
        if target.parent.name.lower() == "components" and target.suffix.lower() in {".pkl", ".pickle"}:
            manifests = self._manifest_candidates(target.parent.parent)
            if manifests:
                return manifests[0]
            raise RuntimeError(
                "The selected file is one component of an incremental recovery snapshot, "
                "but its manifest JSON file could not be found."
            )
        return target

    def load(self, path: Path | None = None) -> dict[str, Any] | None:
        target = Path(path) if path is not None else (self.restore_snapshot_path or self.snapshot_path)
        target = self._resolve_load_target(target)
        if not target.exists():
            return None
        if target.name.endswith(".manifest.json"):
            return self._load_manifest(target)
        if target.suffix.lower() == ".json":
            raise RuntimeError("Select an autosave manifest ending in .manifest.json.")
        with target.open("rb") as handle:
            payload = pickle.load(handle)
        if not isinstance(payload, dict) or int(payload.get("format", -1)) != RECOVERY_FORMAT:
            raise RuntimeError("The recovery snapshot has an unsupported format.")
        return payload

    def schedule_save(self, payload: dict[str, Any]) -> None:
        with self._lock:
            self._pending = payload
            if self._writing:
                return
            self._writing = True
        self._executor.submit(self._write_loop)

    def _write_loop(self) -> None:
        while True:
            with self._lock:
                payload = self._pending
                self._pending = None
            if payload is None:
                with self._lock:
                    self._writing = False
                return
            try:
                self._write_incremental_snapshot(payload)
                self.last_error = ""
                self.last_saved_at = time.time()
            except Exception as exc:  # keep the app usable if a temp volume fails
                self.last_error = str(exc)

    def _write_incremental_snapshot(self, payload: dict[str, Any]) -> None:
        self.session_directory.mkdir(parents=True, exist_ok=True)
        components_directory = self.session_directory / "components"
        components_directory.mkdir(parents=True, exist_ok=True)
        self._nested_written_bytes = 0
        self._nested_reused_bytes = 0
        components = self._split_payload(payload)
        component_refs: dict[str, dict[str, Any]] = {}
        written_bytes = int(self._nested_written_bytes)
        reused_bytes = int(self._nested_reused_bytes)
        for name, value in components.items():
            ref, wrote = self._write_component_blob(components_directory, name, value)
            component_refs[name] = ref
            if wrote:
                written_bytes += int(ref["bytes"])
            else:
                reused_bytes += int(ref["bytes"])

        bout_id = snapshot_bout_component(payload.get("bout_id", ""))
        target = self.session_directory / f"annotation_reviewer_{bout_id}_autosave.manifest.json"
        previous = self.session_directory / f"annotation_reviewer_{bout_id}_autosave.previous.manifest.json"
        manifest = {
            "manifest_format": RECOVERY_MANIFEST_FORMAT,
            "payload_format": RECOVERY_FORMAT,
            "bout_id": str(payload.get("bout_id", "")),
            "created_at": float(payload.get("created_at", time.time())),
            "reason": str(payload.get("reason", "")),
            "components": component_refs,
        }
        temporary = target.with_suffix(target.suffix + ".tmp")
        previous_temporary = previous.with_suffix(previous.suffix + ".tmp")
        if target.exists():
            shutil.copy2(target, previous_temporary)
            os.replace(previous_temporary, previous)
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        self.snapshot_path = target
        self._remove_obsolete_manifests(target, previous)
        self._cleanup_unreferenced_components(components_directory, [target, previous])
        self.last_write_stats = {
            "written_bytes": int(written_bytes),
            "reused_bytes": int(reused_bytes),
            "component_count": len(component_refs),
            "target": str(target),
        }

    def _split_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        from tracking.tracking_models import DeferredTrackingRecovery
        if isinstance(payload.get('session'), DeferredTrackingRecovery):
            payload = dict(payload, session=payload['session'].materialize())
        meta = {key: payload.get(key) for key in _RECOVERY_META_KEYS if key in payload}
        history = {
            key: payload.get(key)
            for key in _RECOVERY_HISTORY_KEYS
            if key not in {"manual_undo_stack", "manual_redo_stack"} and key in payload
        }
        history["manual_undo_stack"] = self._snapshot_refs(payload.get("manual_undo_stack", []), "undo")
        history["manual_redo_stack"] = self._snapshot_refs(payload.get("manual_redo_stack", []), "redo")
        manual = {key: payload.get(key) for key in _RECOVERY_MANUAL_KEYS if key in payload}
        match = {key: payload.get(key) for key in _RECOVERY_MATCH_KEYS if key in payload}
        camera = {key: payload.get(key) for key in _RECOVERY_CAMERA_KEYS if key in payload}
        used = (
            _RECOVERY_META_KEYS
            | _RECOVERY_HISTORY_KEYS
            | _RECOVERY_MANUAL_KEYS
            | _RECOVERY_MATCH_KEYS
            | _RECOVERY_CAMERA_KEYS
            | {"session"}
        )
        ui = {key: value for key, value in payload.items() if key not in used}
        return {
            "meta": meta,
            "session": payload.get("session"),
            "manual": manual,
            "match": match,
            "history": history,
            "camera": camera,
            "ui": ui,
        }

    def _snapshot_refs(self, snapshots: Any, prefix: str) -> list[dict[str, Any]]:
        if not isinstance(snapshots, (list, tuple)):
            return []
        return [self._snapshot_ref(snapshot, prefix) for snapshot in snapshots]

    def _snapshot_ref(self, snapshot: Any, prefix: str) -> dict[str, Any]:
        components_directory = self.session_directory / "components"
        ref, wrote = self._write_component_blob(components_directory, prefix, snapshot)
        if wrote:
            self._nested_written_bytes = int(getattr(self, "_nested_written_bytes", 0)) + int(ref["bytes"])
        else:
            self._nested_reused_bytes = int(getattr(self, "_nested_reused_bytes", 0)) + int(ref["bytes"])
        return ref

    @staticmethod
    def _write_component_blob(directory: Path, name: str, value: Any) -> tuple[dict[str, Any], bool]:
        data = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
        digest = hashlib.sha256(data).hexdigest()
        safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(name)).strip("-") or "component"
        target = directory / f"{safe_name}-{digest}.pkl"
        wrote = False
        if not target.exists():
            temporary = target.with_suffix(".tmp")
            with temporary.open("wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.replace(temporary, target)
                wrote = True
            finally:
                if temporary.exists():
                    temporary.unlink(missing_ok=True)
        return {
            "file": str(target.relative_to(directory.parent)),
            "sha256": digest,
            "bytes": len(data),
        }, wrote

    def _load_manifest(self, target: Path) -> dict[str, Any]:
        manifest = json.loads(target.read_text(encoding="utf-8"))
        if int(manifest.get("manifest_format", -1)) != RECOVERY_MANIFEST_FORMAT:
            raise RuntimeError("The recovery manifest has an unsupported format.")
        components = manifest.get("components")
        if not isinstance(components, dict):
            raise RuntimeError("The recovery manifest does not contain components.")
        loaded = {
            name: self._load_component_ref(target.parent, ref)
            for name, ref in components.items()
        }
        payload: dict[str, Any] = {}
        for name in ("meta", "manual", "match", "camera", "ui"):
            value = loaded.get(name)
            if isinstance(value, dict):
                payload.update(value)
        payload["session"] = loaded.get("session")
        history = loaded.get("history")
        if isinstance(history, dict):
            for key, value in history.items():
                if key == "manual_undo_stack":
                    payload[key] = [self._load_component_ref(target.parent, ref) for ref in value or []]
                elif key == "manual_redo_stack":
                    payload[key] = [self._load_component_ref(target.parent, ref) for ref in value or []]
                else:
                    payload[key] = value
        if int(payload.get("format", -1)) != RECOVERY_FORMAT:
            raise RuntimeError("The recovery snapshot has an unsupported payload format.")
        return payload

    @staticmethod
    def _load_component_ref(root: Path, ref: Any) -> Any:
        if not isinstance(ref, dict) or not ref.get("file"):
            raise RuntimeError("A recovery component reference is invalid.")
        target = root / str(ref["file"])
        data = target.read_bytes()
        expected = str(ref.get("sha256", ""))
        if expected and hashlib.sha256(data).hexdigest() != expected:
            raise RuntimeError(f"Recovery component checksum mismatch: {target.name}")
        return pickle.loads(data)

    def _remove_obsolete_manifests(self, current: Path, previous: Path) -> None:
        for path in self.session_directory.glob("annotation_reviewer_*_autosave*.manifest.json"):
            if path not in {current, previous}:
                path.unlink(missing_ok=True)

    def _cleanup_unreferenced_components(self, directory: Path, manifests: list[Path]) -> None:
        referenced: set[Path] = set()
        nested_refs: list[dict[str, Any]] = []
        for manifest_path in manifests:
            if not manifest_path.exists():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                refs = manifest.get("components", {})
                for ref in refs.values():
                    if isinstance(ref, dict) and ref.get("file"):
                        referenced.add((self.session_directory / str(ref["file"])).resolve())
                history_ref = refs.get("history") if isinstance(refs, dict) else None
                if history_ref:
                    history = self._load_component_ref(self.session_directory, history_ref)
                    for key in ("manual_undo_stack", "manual_redo_stack"):
                        nested_refs.extend(history.get(key, []) or [])
            except Exception:
                continue
        for ref in nested_refs:
            if isinstance(ref, dict) and ref.get("file"):
                referenced.add((self.session_directory / str(ref["file"])).resolve())
        for path in directory.glob("*.pkl"):
            if path.resolve() not in referenced:
                path.unlink(missing_ok=True)

    def delete_snapshot(self, path: Path) -> None:
        """Delete one selected recovery snapshot without closing a dialog."""
        target = self._resolve_load_target(Path(path))
        if not self._is_snapshot_file(target):
            raise ValueError("Only recovery snapshot files can be deleted here.")
        if not target.exists():
            self.restore_snapshot_path = self._newest_stale_snapshot()
            return
        parent = target.parent
        target.unlink(missing_ok=True)

        remaining = list(parent.glob("annotation_reviewer_*_autosave*.manifest.json"))
        remaining.extend(parent.glob("annotation_reviewer_*_autosave.pkl"))
        legacy_snapshot = parent / "last_session.pkl"
        if legacy_snapshot.exists():
            remaining.append(legacy_snapshot)
        if not remaining:
            self._remove_session_directory(parent)
        self.restore_snapshot_path = self._newest_stale_snapshot()

    @staticmethod
    def _is_snapshot_file(path: Path) -> bool:
        return path.suffix.lower() in {".pkl", ".pickle"} or path.name.lower().endswith(".manifest.json")

    def _remove_session_directory(self, directory: Path) -> None:
        # Manual snapshots may be beside videos/results. Never remove their
        # parent, or unexpected files placed inside a managed session.
        if directory.resolve().parent != self.sessions_directory.resolve():
            return
        for item in directory.rglob("*"):
            if item.is_symlink() or (item.is_file() and not (
                self._is_snapshot_file(item) or item.name == "running.lock" or item.suffix == ".tmp"
            )):
                return
        shutil.rmtree(directory, ignore_errors=True)

    def discard_selected_session(self, path: Path | None = None) -> None:
        """Discard only the recovered session that owns ``path``.

        A successful recovery may clean up the selected crashed session, but
        every other stale session remains an independent recovery candidate.
        The parent guard also prevents an unexpected path from deleting the
        shared ``sessions`` directory or recovery root.
        """
        target = self._resolve_load_target(
            Path(path) if path is not None else self.restore_snapshot_path
        ) if (path is not None or self.restore_snapshot_path is not None) else None
        if target is None or not self._is_snapshot_file(target):
            return
        try:
            session_dir = target.parent.resolve()
            sessions_root = self.sessions_directory.resolve()
            if session_dir.parent == sessions_root and session_dir != self.session_directory.resolve():
                self._remove_session_directory(session_dir)
            else:
                # A manual/legacy path outside ``sessions/<session-id>`` must
                # never cause broad directory removal. Delete only that file.
                target.unlink(missing_ok=True)
        except Exception:
            pass
        self.restore_snapshot_path = self._newest_stale_snapshot()

    def discard(self, path: Path | None = None) -> None:
        """Backward-compatible alias for discarding one selected session."""
        self.discard_selected_session(path)

    def save_manual(self, path: Path, payload: dict[str, Any]) -> Path:
        from tracking.tracking_models import DeferredTrackingRecovery
        if isinstance(payload.get('session'), DeferredTrackingRecovery):
            payload = dict(payload, session=payload['session'].materialize())
        target = Path(path)
        if target.suffix.lower() not in {".pkl", ".pickle"}:
            target = target.with_suffix(".pkl")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        with temporary.open("wb") as handle:
            pickle.dump(payload, handle, protocol=pickle.HIGHEST_PROTOCOL)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        return target

    def save_manual_async(self, path: Path, payload: dict[str, Any]) -> Future[Path]:
        return self._executor.submit(self.save_manual, Path(path), payload)

    def release_session(self) -> None:
        # A settings change can release a session while its background writer
        # is finishing. Queue a barrier first so that writer cannot recreate
        # the directory after it has been removed.
        try:
            self._executor.submit(lambda: None).result()
        except RuntimeError:
            # The executor is already shut down during normal application exit.
            pass
        if self._started:
            self._remove_session_directory(self.session_directory)
        self._started = False

    def complete_clean_shutdown(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=False)
        self.release_session()

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=False)

    def _stale_snapshot_candidates(self) -> list[Path]:
        candidates: list[Path] = []
        if not self.sessions_directory.exists():
            return candidates
        for session_dir in self.sessions_directory.iterdir():
            if not session_dir.is_dir() or session_dir == self.session_directory:
                continue
            lock_path = session_dir / "running.lock"
            pid = self._lock_pid(lock_path)
            if pid is not None and self._pid_alive(pid):
                continue
            snapshots = list(session_dir.glob("annotation_reviewer_*_autosave*.manifest.json"))
            snapshots.extend(session_dir.glob("annotation_reviewer_*_autosave.pkl"))
            legacy_snapshot = session_dir / "last_session.pkl"
            if legacy_snapshot.exists():
                snapshots.append(legacy_snapshot)
            if snapshots:
                candidates.extend(snapshots)
            else:
                self._remove_session_directory(session_dir)
        return sorted(
            set(candidates),
            key=lambda path: path.stat().st_mtime if path.exists() else 0.0,
            reverse=True,
        )

    def _newest_stale_snapshot(self) -> Path | None:
        candidates = self._stale_snapshot_candidates()
        return candidates[0] if candidates else None

    @staticmethod
    def _lock_pid(lock_path: Path) -> int | None:
        try:
            for line in lock_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("pid="):
                    return int(line.partition("=")[2].strip())
        except Exception:
            pass
        return None

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if int(pid) <= 0:
            return False
        if os.name == "nt":
            try:
                import ctypes
                from ctypes import wintypes

                process_query_limited_information = 0x1000
                still_active = 259
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                kernel32.OpenProcess.restype = wintypes.HANDLE
                kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
                kernel32.GetExitCodeProcess.restype = wintypes.BOOL
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                handle = kernel32.OpenProcess(process_query_limited_information, False, int(pid))
                if not handle:
                    return False
                try:
                    exit_code = wintypes.DWORD()
                    return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))) and exit_code.value == still_active
                finally:
                    kernel32.CloseHandle(handle)
            except Exception:
                return False
        try:
            os.kill(int(pid), 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False


def _cache_digest(key: Any) -> str:
    return hashlib.sha256(repr(key).encode("utf-8", errors="replace")).hexdigest()


class LayerDiskCache:
    """Bounded RAM LRU with optional asynchronous disk spill for trail layers."""

    def __init__(self, directory: Path, *, max_entries: int = 8, max_mb: int = 512) -> None:
        self.directory = Path(directory)
        self.max_entries = max(0, int(max_entries))
        self.max_bytes = max(0, int(max_mb)) * 1024 * 1024
        self._memory: OrderedDict[str, list[tuple[np.ndarray, np.ndarray, float]]] = OrderedDict()
        self._keys: dict[str, Any] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reviewer-layer-cache")
        self._write_future = None
        self._lock = threading.Lock()

    def configure(self, directory: Path, *, max_entries: int, max_mb: int) -> None:
        directory = Path(directory)
        changed = directory != self.directory
        self.directory = directory
        self.max_entries = max(0, int(max_entries))
        self.max_bytes = max(0, int(max_mb)) * 1024 * 1024
        if changed:
            self.clear_memory()
        self._trim_memory()

    def clear_memory(self) -> None:
        with self._lock:
            self._memory.clear()
            self._keys.clear()

    def clear_disk(self) -> None:
        try:
            for path in self.directory.glob("*.npz"):
                path.unlink(missing_ok=True)
        except Exception:
            pass

    def get(self, key: Any, *, allow_disk: bool = False) -> list[tuple[np.ndarray, np.ndarray, float]] | None:
        digest = _cache_digest(key)
        with self._lock:
            layers = self._memory.pop(digest, None)
            if layers is not None:
                self._memory[digest] = layers
                return layers
        if not allow_disk or self.max_entries <= 0:
            return None
        path = self.directory / f"{digest}.npz"
        if not path.exists():
            return None
        try:
            with np.load(path, allow_pickle=False) as data:
                count = int(data["count"][0])
                layers = [
                    (np.ascontiguousarray(data[f"overlay_{idx}"]), np.ascontiguousarray(data[f"mask_{idx}"]), float(data[f"alpha_{idx}"][0]))
                    for idx in range(count)
                ]
            self.put(key, layers, persist=False)
            return layers
        except Exception:
            return None

    def put(self, key: Any, layers: list[tuple[np.ndarray, np.ndarray, float]], *, persist: bool = True) -> None:
        if self.max_entries <= 0 or not layers:
            return
        digest = _cache_digest(key)
        frozen = [(np.ascontiguousarray(overlay), np.ascontiguousarray(mask), float(alpha)) for overlay, mask, alpha in layers]
        with self._lock:
            self._memory.pop(digest, None)
            self._memory[digest] = frozen
            self._keys[digest] = key
        self._trim_memory()
        if persist:
            with self._lock:
                if self._write_future is None or self._write_future.done():
                    self._write_future = self._executor.submit(self._write_disk, digest, frozen)

    def _trim_memory(self) -> None:
        with self._lock:
            total = sum(
                int(overlay.nbytes) + int(mask.nbytes)
                for layers in self._memory.values()
                for overlay, mask, _alpha in layers
            )
            while self._memory and (
                len(self._memory) > self.max_entries
                or (self.max_bytes > 0 and total > self.max_bytes)
            ):
                digest, _layers = self._memory.popitem(last=False)
                self._keys.pop(digest, None)
                total -= sum(
                    int(overlay.nbytes) + int(mask.nbytes)
                    for overlay, mask, _alpha in _layers
                )

    def _write_disk(self, digest: str, layers: list[tuple[np.ndarray, np.ndarray, float]]) -> None:
        if self.max_entries <= 0:
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = self.directory / f"{digest}.npz"
            temporary = self.directory / f"{digest}.tmp"
            arrays: dict[str, Any] = {"count": np.asarray([len(layers)], dtype=np.int16)}
            for index, (overlay, mask, alpha) in enumerate(layers):
                arrays[f"overlay_{index}"] = overlay
                arrays[f"mask_{index}"] = mask
                arrays[f"alpha_{index}"] = np.asarray([float(alpha)], dtype=np.float32)
            with temporary.open("wb") as handle:
                np.savez(handle, **arrays)
            os.replace(temporary, target)
            self._trim_disk()
        except Exception:
            pass

    def _trim_disk(self) -> None:
        try:
            files = sorted(self.directory.glob("*.npz"), key=lambda path: path.stat().st_mtime)
            total = sum(path.stat().st_size for path in files)
            while files and (len(files) > self.max_entries or (self.max_bytes > 0 and total > self.max_bytes)):
                victim = files.pop(0)
                total -= victim.stat().st_size
                victim.unlink(missing_ok=True)
        except Exception:
            pass

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=False)
