from __future__ import annotations

import hashlib
import os
import pickle
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np


RUNTIME_ROOT = Path(tempfile.gettempdir()) / "AnnotationReviewerGUI"
DEFAULT_RECOVERY_DIR = RUNTIME_ROOT / "recovery"
DEFAULT_LAYER_CACHE_DIR = RUNTIME_ROOT / "overlay_layers"
RECOVERY_FORMAT = 1


def runtime_path(value: Any, default: Path) -> Path:
    text = os.path.expandvars(str(value or "").strip())
    return Path(text).expanduser() if text else Path(default)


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
        self.snapshot_path = self.session_directory / "annotation_reviewer_untitled_autosave.pkl"
        self.restore_snapshot_path: Path | None = None
        self._started = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="reviewer-recovery")
        self._lock = threading.Lock()
        self._writing = False
        self._pending: dict[str, Any] | None = None
        self.last_error = ""
        self.last_saved_at = 0.0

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

    def load(self, path: Path | None = None) -> dict[str, Any] | None:
        target = Path(path) if path is not None else (self.restore_snapshot_path or self.snapshot_path)
        if not target.exists():
            return None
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
                self.directory.mkdir(parents=True, exist_ok=True)
                bout_id = snapshot_bout_component(payload.get("bout_id", ""))
                target = self.session_directory / f"annotation_reviewer_{bout_id}_autosave.pkl"
                self.snapshot_path = target
                temporary = target.with_suffix(".tmp")
                with temporary.open("wb") as handle:
                    pickle.dump(payload, handle, protocol=pickle.HIGHEST_PROTOCOL)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, target)
                self.last_error = ""
                self.last_saved_at = time.time()
            except Exception as exc:  # keep the app usable if a temp volume fails
                self.last_error = str(exc)

    def discard(self) -> None:
        target = self.restore_snapshot_path
        if target is None:
            return
        try:
            shutil.rmtree(target.parent, ignore_errors=True)
        except Exception:
            pass
        self.restore_snapshot_path = None

    def save_manual(self, path: Path, payload: dict[str, Any]) -> Path:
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
            shutil.rmtree(self.session_directory, ignore_errors=True)
        self._started = False

    def complete_clean_shutdown(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=False)
        self.release_session()

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=False)

    def _newest_stale_snapshot(self) -> Path | None:
        candidates: list[Path] = []
        for session_dir in self.sessions_directory.iterdir():
            if not session_dir.is_dir() or session_dir == self.session_directory:
                continue
            lock_path = session_dir / "running.lock"
            pid = self._lock_pid(lock_path)
            if pid is not None and self._pid_alive(pid):
                continue
            snapshots = list(session_dir.glob("annotation_reviewer_*_autosave.pkl"))
            legacy_snapshot = session_dir / "last_session.pkl"
            if legacy_snapshot.exists():
                snapshots.append(legacy_snapshot)
            if snapshots:
                candidates.extend(snapshots)
            else:
                shutil.rmtree(session_dir, ignore_errors=True)
        return max(candidates, key=lambda path: path.stat().st_mtime, default=None)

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
            self._executor.submit(self._write_disk, digest, frozen)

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
