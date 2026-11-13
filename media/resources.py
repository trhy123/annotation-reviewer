"""Small, sampled RAM budgets for background indexing and image buffers."""
from __future__ import annotations
import os


def memory_status():
    try:
        import psutil
        info = psutil.virtual_memory()
        return int(getattr(info, 'total', 8 << 30)), int(info.available)
    except (ImportError, OSError):
        return 8 << 30, 2 << 30


def memory_reserve(total):
    return max(512 << 20, int(total * .1))


def reverse_budget(configured_mib=0):
    total, available = memory_status()
    usable = max(0, available - memory_reserve(total))
    requested = int(configured_mib) << 20
    return min(requested, usable // 4) if requested else min(4 << 30, usable // 8)


class IndexConcurrency:
    """Change admission of new segments; never interrupt a running scan."""
    def __init__(self, workers, pixels):
        self.automatic = not workers
        self.maximum = max(1, min(8, int(workers) if workers else min(4, max(1, (os.cpu_count() or 1)//4))))
        self.limit = 1 if self.automatic else self.maximum
        self.worker_bytes = max(96 << 20, int(pixels)*48 + (64 << 20))
        self.last_rate = None

    def capacity(self, active):
        total, available = memory_status()
        room = max(0, available-memory_reserve(total)) // self.worker_bytes
        return min(self.limit, active+int(room))

    def completed(self, rate):
        if not self.automatic or rate <= 0:
            return
        if self.last_rate is not None and rate < self.last_rate*.85:
            self.limit = max(1, self.limit-1)
        elif self.last_rate is None or rate >= self.last_rate*.95:
            self.limit = min(self.maximum, self.limit+1)
        self.last_rate = rate
