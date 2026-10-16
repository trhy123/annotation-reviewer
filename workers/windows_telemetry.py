"""Windows GPU process counters and native adapter identities."""
import ctypes
import re
import sys
import uuid


def windows_adapters():
    if sys.platform != 'win32':
        return []
    class Description(ctypes.Structure):
        _fields_ = [('name', ctypes.c_wchar*128), ('vendor', ctypes.c_uint32),
            ('device', ctypes.c_uint32), ('subsystem', ctypes.c_uint32), ('revision', ctypes.c_uint32),
            ('dedicated', ctypes.c_size_t), ('system', ctypes.c_size_t), ('shared', ctypes.c_size_t),
            ('low', ctypes.c_uint32), ('high', ctypes.c_int32), ('flags', ctypes.c_uint32)]
    def call(pointer, slot, arguments, *values):
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, *arguments)(table[slot])(pointer, *values)
    factory = ctypes.c_void_p()
    try:
        dxgi = ctypes.WinDLL('dxgi.dll')
    except OSError:
        return []
    identifier = (ctypes.c_ubyte*16).from_buffer_copy(uuid.UUID('770aae78-f26f-4dba-a829-253c83d1b387').bytes_le)
    if dxgi.CreateDXGIFactory1(ctypes.byref(identifier), ctypes.byref(factory)):
        return []
    result = []
    try:
        index = 0
        while True:
            adapter = ctypes.c_void_p()
            if call(factory, 12, [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)], index, ctypes.byref(adapter)):
                break
            try:
                desc = Description()
                if not call(adapter, 10, [ctypes.POINTER(Description)], ctypes.byref(desc)) and not desc.flags & 2:
                    result.append(dict(index=str(index), name=desc.name, total=desc.dedicated, vendor=desc.vendor,
                        key=f'luid_0x{desc.high & 0xffffffff:08x}_0x{desc.low:08x}_phys_0'))
            finally:
                call(adapter, 2, [])
            index += 1
    finally:
        call(factory, 2, [])
    return result


def aggregate_gpu_counters(counters, pids):
    """Aggregate each engine before taking the busiest one, never sum engines."""
    result = {}
    for metric, rows in counters.items():
        for name, value in rows.items():
            match = re.search(r'(luid_0x[0-9a-f]+_0x[0-9a-f]+_phys_\d+)', name, re.I)
            if not match:
                continue
            key = match.group(1).lower()
            item = result.setdefault(key, {})
            if metric in ('committed', 'system_dedicated'):
                item[metric] = value
                continue
            if metric == 'engines':
                engine = re.search(r'_eng_(\d+)', name)
                if not engine:
                    continue
                engine = engine.group(1)
                engines = item.setdefault('system_engines', {})
                engines[engine] = engines.get(engine, 0)+value
            pid = re.search(r'pid_(\d+)_', name)
            item.setdefault('utilization' if metric == 'engines' else metric, 0)
            if not pid or int(pid.group(1)) not in pids:
                continue
            if metric == 'engines':
                engines = item.setdefault('engines', {})
                engines[engine] = engines.get(engine, 0)+value
            else:
                item[metric] = item.get(metric, 0)+value
    for item in result.values():
        if 'system_engines' in item:
            item['system_utilization'] = min(100, max(item.pop('system_engines').values(), default=0))
        if 'engines' in item:
            item['utilization'] = min(100, max(item.pop('engines').values(), default=0))
    return result


class WindowsGpuCounters:
    def __init__(self):
        self.query = ctypes.c_void_p()
        self.counters = {}
        self.api = None
        if sys.platform != 'win32':
            return
        self.api = ctypes.WinDLL('pdh.dll')
        self.api.PdhOpenQueryW.argtypes = [ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        self.api.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
        self.api.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
        self.api.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        self.api.PdhCloseQuery.argtypes = [ctypes.c_void_p]
        if self.api.PdhOpenQueryW(None, 0, ctypes.byref(self.query)):
            return
        for key, path in (
            ('engines', r'\GPU Engine(*)\Utilization Percentage'),
            ('dedicated', r'\GPU Process Memory(*)\Dedicated Usage'),
            ('shared', r'\GPU Process Memory(*)\Shared Usage'),
            ('process_committed', r'\GPU Process Memory(*)\Total Committed'),
            ('committed', r'\GPU Adapter Memory(*)\Total Committed'),
            ('system_dedicated', r'\GPU Adapter Memory(*)\Dedicated Usage'),
        ):
            counter = ctypes.c_void_p()
            if not self.api.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(counter)):
                self.counters[key] = counter
        self.api.PdhCollectQueryData(self.query)

    def sample(self, pids):
        if not self.query or self.api.PdhCollectQueryData(self.query):
            return {}
        class Value(ctypes.Structure):
            _fields_ = [('status', ctypes.c_uint32), ('number', ctypes.c_double)]
        class Item(ctypes.Structure):
            _fields_ = [('name', ctypes.c_wchar_p), ('value', Value)]
        counters = {}
        for key, counter in self.counters.items():
            size, count = ctypes.c_uint32(), ctypes.c_uint32()
            self.api.PdhGetFormattedCounterArrayW(counter, 0x200, ctypes.byref(size), ctypes.byref(count), None)
            if not size.value:
                continue
            buffer = ctypes.create_string_buffer(size.value)
            if self.api.PdhGetFormattedCounterArrayW(counter, 0x200, ctypes.byref(size), ctypes.byref(count), buffer):
                continue
            rows = ctypes.cast(buffer, ctypes.POINTER(Item))
            counters[key] = {rows[i].name: rows[i].value.number for i in range(count.value)
                             if rows[i].value.status in (0, 1)}
        return aggregate_gpu_counters(counters, pids)

    def close(self):
        if self.query:
            self.api.PdhCloseQuery(self.query)
            self.query = ctypes.c_void_p()
