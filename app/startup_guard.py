"""Monitor the GUI from outside Qt so a native process failure is reportable."""
from __future__ import annotations

import os
from collections import deque
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from xml.etree import ElementTree

from app.paths import is_packaged, packaged_executable


QT_STAGE = "Initializing Qt"
GRAPHICS_STAGE = "First OpenGL paint"
FILES_STAGE = "Opening startup files"
READY = "Running"
CHILD_FLAG = "--reviewer-gui-child"
PROBE_FLAG = "--reviewer-probe-opengl"


def _gui_command():
    if is_packaged():
        return [str(packaged_executable())]
    flags = ["-X", f"pycache_prefix={sys.pycache_prefix}"] if sys.pycache_prefix else []
    return [sys.executable, *flags, "-m", "app.launch"]


def windows_fault_module(pid):
    if sys.platform != "win32":
        return ""
    query = (f"*[System[EventID=1000 and TimeCreated[timediff(@SystemTime)<=120000]] "
             f"and EventData[Data[@Name='ProcessId']='{pid:#x}']]")
    try:
        result = subprocess.run(["wevtutil", "qe", "Application", "/q:"+query, "/rd:true", "/c:1", "/f:xml", "/uni:true"],
                                capture_output=True, timeout=2, creationflags=subprocess.CREATE_NO_WINDOW)
        event = ElementTree.fromstring(result.stdout.decode("utf-16").strip())
        fields = {item.get("Name"): item.text for item in event.findall(".//{*}EventData/{*}Data")}
        return fields.get("ModuleName") or ""
    except (OSError, subprocess.SubprocessError, ValueError, ElementTree.ParseError):
        return ""


def check_opengl(folder, platform=None, options=None):
    """Use the same executable, Qt platform and adapter as the real canvas."""
    trace = folder / "gl-probe"
    with trace.open("ab") as errors:
        try:
            environment = dict(os.environ, **(options or {}))
            if platform:
                environment["QT_QPA_PLATFORM"] = platform
            process = subprocess.Popen([*_gui_command(), PROBE_FLAG, str(trace)], stderr=errors, env=environment)
        except OSError as exc:
            return f"OpenGL drawing probe could not start. {exc}"
        try:
            code = process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            return "OpenGL drawing probe timed out after 20 s."
    if code == 0:
        return ""
    module = windows_fault_module(process.pid)
    details = trace.read_bytes()[-16384:].decode("utf-8", errors="replace").strip()
    return f"OpenGL drawing probe failed (PID {process.pid}, 0x{code & 0xffffffff:08X}). {module}\n{details}"


def show_failure(message):
    """Report even when Qt's libraries or platform plugin cannot load."""
    if sys.stderr is not None:
        print(message, file=sys.stderr, flush=True)
    title = "Annotation Reviewer"
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, title, 0x10010)
    elif sys.platform == "darwin":
        script = 'on run argv\ndisplay alert "Annotation Reviewer" message (item 1 of argv) as critical\nend run'
        subprocess.run(["osascript", "-e", script, message], check=False)
    elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        import shutil
        if shutil.which("zenity"):
            subprocess.run(["zenity", "--error", "--title", title, "--no-markup", "--text", message], check=False)
        elif shutil.which("kdialog"):
            subprocess.run(["kdialog", "--title", title, "--error", message], check=False)


def _run_gui(folder, args, previous_failure):
    stage_path = folder / "stage"
    stage_path.write_text("Loading the application", encoding="utf-8")
    trace = folder / "trace"
    command = [*_gui_command(), CHILD_FLAG, str(folder), previous_failure, *args]
    trace.write_bytes(b"")
    process = subprocess.Popen(command, stderr=subprocess.PIPE)
    tail = deque(maxlen=16)

    def collect_errors():
        with process.stderr as stream:
            while data := stream.read1(2048):
                tail.append(data)
                if sys.stderr is not None:
                    try:
                        if hasattr(sys.stderr, "buffer"):
                            sys.stderr.buffer.write(data)
                        else:
                            sys.stderr.write(data.decode("utf-8", errors="replace"))
                        sys.stderr.flush()
                    except OSError:
                        pass

    reader = threading.Thread(target=collect_errors, daemon=True)
    reader.start()
    last_stage = None
    deadline = None
    timed_out = False
    while process.poll() is None:
        stage = stage_path.read_text(encoding="utf-8")
        if stage == READY:
            process.wait()
            break
        if stage != last_stage:
            last_stage = stage
            # Settings, recovery and file dialogs may wait indefinitely.
            deadline = time.monotonic() + 30 if stage in (QT_STAGE, GRAPHICS_STAGE) else None
        if deadline is not None and time.monotonic() >= deadline:
            process.kill()
            process.wait()
            timed_out = True
            break
        try:
            process.wait(timeout=.2)
        except subprocess.TimeoutExpired:
            pass
    if not process.returncode:
        return None
    reader.join(timeout=1)
    with trace.open("rb") as errors:
        errors.seek(max(0, trace.stat().st_size - 32768))
        detail = (b"".join(tail) + b"\n" + errors.read()).decode("utf-8", errors="replace").strip()
    stage = stage_path.read_text(encoding="utf-8")
    reason = "Startup timed out (30 s)." if timed_out else "GUI process exited."
    code = process.returncode
    native = code < 0 or code >= 0x80000000 or "Fatal Python error:" in detail or "Windows fatal exception:" in detail
    module = windows_fault_module(process.pid) if native else ""
    message = f"{reason} Stage: {stage}. PID: {process.pid}. Exit: {code} (0x{code & 0xffffffff:08X}). {module}\n{detail}"
    gpu_crash = native and (module.lower().startswith(("nvoglv", "nvwgf", "atio6", "ig9icd", "igxelpicd"))
                            or any(s in detail for s in ("in paintGL", "in paint_canvas", "in ensure_render_context")))
    retry = timed_out or stage == GRAPHICS_STAGE or gpu_crash or (native and stage in (QT_STAGE, FILES_STAGE))
    return message, retry, stage


def supervise(args, write_error):
    with tempfile.TemporaryDirectory(prefix="annotation-reviewer-launch-", ignore_cleanup_errors=True) as temp:
        folder = Path(temp)
        previous_failure = ""
        while True:
            failure = _run_gui(folder, args, previous_failure)
            if failure is None:
                return 0
            detail, can_retry, stage = failure
            log_path = write_error(RuntimeError(detail))
            if can_retry and not previous_failure and not (folder / "raster").exists():
                previous_failure = str(log_path)
                (folder / "reason").write_text(detail.splitlines()[0], encoding="utf-8")
                if stage == READY:
                    args = []  # Start a fresh window. The usual session recovery remains available.
                continue
            lines = detail.strip().splitlines()
            summary = lines[0] if len(lines) == 1 else lines[0] + "\n" + lines[-1][:500]
            show_failure(f"Annotation Reviewer could not continue.\n\n{summary}\n\nDetails: {log_path}")
            return 1
