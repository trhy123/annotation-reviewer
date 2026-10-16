"""System telemetry without importing inference libraries."""
import csv
import ctypes
import io
import os
import shutil
import subprocess
import sys
import time

import psutil
from PySide6.QtCore import QObject, QTimer, Signal, Slot
from workers.windows_telemetry import WindowsGpuCounters, windows_adapters


def committed_memory():
    if sys.platform != 'win32':
        return None
    class PerformanceInformation(ctypes.Structure):
        _fields_ = [('cb', ctypes.c_uint32)] + [
            (name, ctypes.c_size_t) for name in ('CommitTotal','CommitLimit','CommitPeak',
                'PhysicalTotal','PhysicalAvailable','SystemCache','KernelTotal','KernelPaged',
                'KernelNonpaged','PageSize')] + [
            (name, ctypes.c_uint32) for name in ('HandleCount','ProcessCount','ThreadCount')]
    info = PerformanceInformation()
    info.cb = ctypes.sizeof(info)
    if not ctypes.windll.psapi.GetPerformanceInfo(ctypes.byref(info), info.cb):
        return None
    return info.CommitTotal * info.PageSize, info.CommitLimit * info.PageSize


def parse_gpu_metrics(text):
    def number(value):
        try:
            return float(value.strip())
        except ValueError:
            return None
    result = []
    for row in csv.reader(io.StringIO(text)):
        if len(row) != 5:
            continue
        index, name, utilization, used, total = row
        used, total = number(used), number(total)
        result.append(dict(index=index.strip(), name=name.strip(), utilization=number(utilization),
            used=None if used is None else used*1024**2, total=None if total is None else total*1024**2))
    return result


def cpu_packages(count):
    if sys.platform == 'win32':
        size = ctypes.c_uint32()
        api = ctypes.windll.kernel32.GetLogicalProcessorInformationEx
        api(3, None, ctypes.byref(size))  # RelationProcessorPackage
        if size.value:
            buffer = ctypes.create_string_buffer(size.value)
            if api(3, buffer, ctypes.byref(size)):
                data, offset, packages = buffer.raw, 0, []
                width = ctypes.sizeof(ctypes.c_size_t)
                while offset < size.value:
                    length = int.from_bytes(data[offset+4:offset+8], 'little')
                    groups = int.from_bytes(data[offset+30:offset+32], 'little')
                    cpus = []
                    for group in range(groups):
                        start = offset+32+group*(width+8)
                        mask = int.from_bytes(data[start:start+width], 'little')
                        number = int.from_bytes(data[start+width:start+width+2], 'little')
                        cpus.extend((number, bit) for bit in range(width*8) if mask & (1 << bit))
                    packages.append(cpus)
                    offset += length
                order = {cpu: i for i, cpu in enumerate(sorted(cpu for group in packages for cpu in group))}
                return [[order[cpu] for cpu in group if order[cpu] < count] for group in packages]
    if sys.platform.startswith('linux'):
        from pathlib import Path
        packages = {}
        for cpu in range(count):
            try:
                package = int(Path(f'/sys/devices/system/cpu/cpu{cpu}/topology/physical_package_id').read_text())
            except (OSError, ValueError):
                return [list(range(count))]
            packages.setdefault(package, []).append(cpu)
        return list(packages.values())
    return [list(range(count))]


def merge_gpu_metrics(adapters, native, driver):
    if not adapters:
        return [dict(gpu, key='nvidia:'+gpu['index'], nvidia_index=gpu['index'], own={}, committed=None) for gpu in driver]
    # RDP can enumerate extra aliases of a physical adapter. Only adapters
    # actually reported by the kernel counters participate when available.
    active = [gpu for gpu in adapters if not native or gpu['key'] in native]
    result = []
    for adapter in active:
        counters = native.get(adapter['key'], {})
        item = dict(adapter, utilization=counters.get('system_utilization'),
                    used=counters.get('system_dedicated'), committed=counters.get('committed'),
                    own={key: counters.get(key) for key in ('utilization', 'dedicated', 'shared', 'process_committed')})
        matches = [gpu for gpu in driver if gpu['name'] == adapter['name']]
        if len(matches) == 1 and sum(gpu['name'] == adapter['name'] for gpu in active) == 1:
            item.update({key: matches[0][key] for key in ('utilization', 'used', 'total')})
            item['nvidia_index'] = matches[0]['index']
        result.append(item)
    for gpu in driver:
        if not any(item['name'] == gpu['name'] for item in result):
            result.append(dict(gpu, key='nvidia:'+gpu['index'], nvidia_index=gpu['index'], own={}, committed=None))
    return result


class ResourceSampler:
    def __init__(self, root_pid=None):
        self.command = shutil.which('nvidia-smi')
        self.next_gpu_query = 0
        self.gpus = []
        self.gpu_error = ''
        self.root = psutil.Process(root_pid or os.getpid())
        self.processes = {}
        self.packages = cpu_packages(psutil.cpu_count() or 1)
        self.adapters = windows_adapters()
        self.gpu_counters = WindowsGpuCounters()

    def process_metrics(self):
        processes = [self.root]
        try:
            processes.extend(self.root.children(recursive=True))
        except psutil.Error:
            pass
        active, affinity = {}, set()
        cpu, rss, private = 0, 0, 0 if sys.platform == 'win32' else None
        for candidate in processes:
            process = self.processes.get(candidate.pid, candidate)
            if process != candidate:
                process = candidate
            try:
                with process.oneshot():
                    cpu += process.cpu_percent(interval=None)
                    memory = process.memory_info()
                    rss += memory.rss
                    if private is not None:
                        private += memory.private
                    if hasattr(process, 'cpu_affinity'):
                        try:
                            affinity.update(process.cpu_affinity())
                        except psutil.Error:
                            pass
                active[process.pid] = process
            except psutil.Error:
                continue
        self.processes = active
        return dict(pids=list(active), cpu=cpu/(psutil.cpu_count() or 1), memory=rss,
                    commit=private, affinity=sorted(affinity))

    def prime(self):
        psutil.cpu_percent(interval=None, percpu=True)
        self.process_metrics()

    def sample(self):
        cpu = psutil.cpu_percent(interval=None, percpu=True)
        own = self.process_metrics()
        memory = psutil.virtual_memory()
        if time.monotonic() >= self.next_gpu_query:
            self.next_gpu_query = time.monotonic()+2
            self.gpus = []
            driver = []
            if self.command:
                try:
                    output = subprocess.run([self.command,
                        '--query-gpu=index,name,utilization.gpu,memory.used,memory.total',
                        '--format=csv,noheader,nounits'], capture_output=True, text=True,
                        encoding='utf-8', errors='replace', timeout=1,
                        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    driver = parse_gpu_metrics(output.stdout) if output.returncode == 0 else []
                    self.gpu_error = output.stderr.strip() if not driver else ''
                except (OSError, subprocess.TimeoutExpired) as exc:
                    self.gpu_error = str(exc)
            else:
                self.gpu_error = 'nvidia-smi is not available.'
            native = self.gpu_counters.sample(set(own['pids']))
            self.gpus = merge_gpu_metrics(self.adapters, native, driver)
            if native and self.adapters:
                self.gpu_error = ''
        return dict(cpu=sum(cpu)/len(cpu) if cpu else 0, cpu_values=cpu, cpu_packages=self.packages,
                    own=own, memory=(memory.total-memory.available, memory.total),
                    commit=committed_memory(), gpus=self.gpus, gpu_error=self.gpu_error)

    def close(self):
        self.gpu_counters.close()


class PerformanceMonitorWorker(QObject):
    sampled = Signal(object)
    finished = Signal()

    def __init__(self):
        super().__init__()
        self.timer = None
        self.sampler = None

    @Slot(bool)
    def set_active(self, active):
        if self.timer is None:
            self.sampler = ResourceSampler()
            self.timer = QTimer(self)
            self.timer.setInterval(1000)
            self.timer.timeout.connect(self.sample)
        if active:
            self.sampler.prime()
            self.timer.start()
        else:
            self.timer.stop()

    @Slot()
    def sample(self):
        self.sampled.emit(self.sampler.sample())

    @Slot()
    def stop(self):
        if self.timer is not None:
            self.timer.stop()
            self.sampler.close()
        self.finished.emit()
