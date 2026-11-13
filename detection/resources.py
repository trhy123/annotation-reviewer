"""Measured admission budgets and bounded CUDA OOM batch retries."""
from __future__ import annotations
import gc
import subprocess
import threading
import time


def gpu_uuid(value):
    return str(value or "").casefold().removeprefix("gpu-")


def is_oom(error):
    text = str(error).lower()
    return "out of memory" in text and any(word in text for word in ("cuda", "mps", "gpu"))


def predict_batches(model, method, frames, kwargs, *, limit=None, resized=None):
    """Retry only OOMs, preserving all frames and their order."""
    size = min(len(frames), limit or len(frames))
    result = []
    offset = 0
    while offset < len(frames):
        chunk = frames[offset:offset+size]
        try:
            source = chunk[0] if len(chunk) == 1 else chunk
            values = list(getattr(model, method)(source, batch=len(chunk), **kwargs))
        except Exception as exc:
            if not is_oom(exc) or size == 1:
                raise
            # Free the exception's traceback and its failed GPU intermediates.
            exc.__traceback__ = None
            predictor = getattr(model, 'predictor', None)
            if predictor is not None:
                predictor.batch = None
                predictor.results = None
            size = max(1, size//2)
            gc.collect()
            try:
                import torch
                if 'mps' in str(exc).lower():
                    torch.mps.empty_cache()
                else:
                    torch.cuda.empty_cache()
            except (ImportError, RuntimeError):
                pass
            if resized is not None:
                resized(size)
            continue
        if len(values) != len(chunk):
            raise RuntimeError("YOLO returned a different number of frames")
        result.extend(values)
        offset += len(chunk)
    return result


class SystemResources:
    """Probe off the GUI thread. Snapshots are cheap; never block admission UI."""
    def __init__(self):
        self.data = {}
        self.stop = threading.Event()
        self.thread = None

    def start(self):
        if self.thread is None or not self.thread.is_alive():
            self.stop.clear()
            self.thread = threading.Thread(target=self.run, daemon=True, name="detection-resources")
            self.thread.start()

    def run(self):
        from media.resources import memory_status
        from media.decoding import hidden_subprocess_kwargs
        while not self.stop.is_set():
            total, available = memory_status()
            data = dict(ram_total=total, ram_free=available, gpus={}, sampled=time.monotonic())
            try:
                run = subprocess.run(["nvidia-smi", "--query-gpu=index,uuid,memory.total,memory.free",
                    "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=2, **hidden_subprocess_kwargs())
                for line in run.stdout.splitlines():
                    index, uuid, total_mb, free_mb = [x.strip() for x in line.split(",")]
                    data["gpus"][gpu_uuid(uuid)] = dict(index=index, total=int(total_mb)<<20, free=int(free_mb)<<20)
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            self.data = data
            self.stop.wait(1.)

    def close(self):
        self.stop.set()


def worker_resources(device, torch_module, *, peak_ram=0):
    """The selected CUDA device reports its own free/peak, not another GPU's."""
    data = dict(device=device, gpu_peak=0, gpu_free=None, gpu_total=None, gpu_uuid=None, sampled=time.monotonic())
    resident = 0
    try:
        import psutil
        process = psutil.Process()
        resident = process.memory_info().rss
        children = process.children(recursive=True)
        for child in children:
            try:
                resident += child.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        data["ram_peak"] = max(peak_ram, resident)
    except (ImportError, OSError):
        data["ram_peak"] = peak_ram
    if str(device) == 'mps' and torch_module is not None:
        try:
            data['ram_peak'] = max(peak_ram, resident+int(torch_module.mps.driver_allocated_memory()))
        except (RuntimeError, AttributeError):
            pass
    if str(device).startswith("cuda") and torch_module is not None:
        try:
            index = int(str(device).split(":")[1]) if ":" in str(device) else 0
            free, total = torch_module.cuda.mem_get_info(index)
            properties = torch_module.cuda.get_device_properties(index)
            data.update(gpu_free=int(free), gpu_total=int(total),
                        gpu_peak=int(torch_module.cuda.max_memory_reserved(index))+(384<<20),
                        gpu_uuid=gpu_uuid(getattr(properties, "uuid", "")) or f"cuda:{index}")
            data["gpu_index"] = str(index)
        except (RuntimeError, AttributeError, ValueError, OSError, subprocess.SubprocessError):
            pass
    return data


def admission_limit(configured, active, profile, measured, resources):
    """One unmeasured/warming job at a time; reserve a complete next peak."""
    if not resources or time.monotonic()-resources.get("sampled",0) > 5:
        return len(active)
    from media.resources import memory_reserve
    available = resources["ram_free"]-memory_reserve(resources["ram_total"])
    if any(not job.get("warmed") for job in active):
        return len(active)
    peak = measured.get(profile)
    if peak is None:
        return min(configured, len(active)+1) if available > 512<<20 else len(active)
    ram_need = max(256<<20, int(peak.get("ram_peak", 0)*1.25))
    if available < ram_need:
        return len(active)
    if peak.get("gpu_peak"):
        uuid = gpu_uuid(peak.get("gpu_uuid"))
        gpu = resources["gpus"].get(uuid)
        # Do not guess that the GPU with the most free memory was selected.
        if gpu is None:
            return len(active) if active else min(configured, 1)
        reserve = max(512<<20, int(gpu["total"]*.1))
        if gpu["free"]-reserve < int(peak["gpu_peak"]*1.25):
            return len(active)
    return min(configured, len(active)+1)
