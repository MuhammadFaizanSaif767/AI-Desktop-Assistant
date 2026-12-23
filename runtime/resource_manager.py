import ctypes
import os
import threading
from dataclasses import dataclass

import psutil


@dataclass(frozen=True)
class MemorySnapshot:
    total_mb: float
    available_mb: float
    used_mb: float
    percent: float
    committed_mb: float
    commit_limit_mb: float
    commit_percent: float
    swap_used_mb: float


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class PERFORMANCE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("CommitTotal", ctypes.c_size_t),
        ("CommitLimit", ctypes.c_size_t),
        ("CommitPeak", ctypes.c_size_t),
        ("PhysicalTotal", ctypes.c_size_t),
        ("PhysicalAvailable", ctypes.c_size_t),
        ("SystemCache", ctypes.c_size_t),
        ("KernelTotal", ctypes.c_size_t),
        ("KernelPaged", ctypes.c_size_t),
        ("KernelNonpaged", ctypes.c_size_t),
        ("PageSize", ctypes.c_size_t),
        ("HandleCount", ctypes.c_ulong),
        ("ProcessCount", ctypes.c_ulong),
        ("ThreadCount", ctypes.c_ulong),
    ]


def memory_snapshot():
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(status)
    committed_mb = 0.0
    commit_limit_mb = 0.0
    commit_percent = 0.0
    if os.name == "nt":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                total_mb = status.ullTotalPhys / 1048576.0
                available_mb = status.ullAvailPhys / 1048576.0
            else:
                total_mb = vm.total / 1048576.0
                available_mb = vm.available / 1048576.0

            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            perf = PERFORMANCE_INFORMATION()
            perf.cb = ctypes.sizeof(perf)
            if psapi.GetPerformanceInfo(ctypes.byref(perf), perf.cb):
                page_size = perf.PageSize
                committed_mb = perf.CommitTotal * page_size / 1048576.0
                commit_limit_mb = perf.CommitLimit * page_size / 1048576.0
                commit_percent = (
                    committed_mb / commit_limit_mb * 100.0
                    if commit_limit_mb > 0
                    else 0.0
                )
        except Exception:
            total_mb = vm.total / 1048576.0
            available_mb = vm.available / 1048576.0
    else:
        total_mb = vm.total / 1048576.0
        available_mb = vm.available / 1048576.0

    if commit_limit_mb <= 0:
        commit_limit_mb = (vm.total + swap.total) / 1048576.0
        committed_mb = vm.used / 1048576.0
        commit_percent = committed_mb / commit_limit_mb * 100.0

    return MemorySnapshot(
        total_mb=round(total_mb, 1),
        available_mb=round(available_mb, 1),
        used_mb=round(vm.used / 1048576.0, 1),
        percent=round(vm.percent, 1),
        committed_mb=round(committed_mb, 1),
        commit_limit_mb=round(commit_limit_mb, 1),
        commit_percent=round(commit_percent, 1),
        swap_used_mb=round(swap.used / 1048576.0, 1),
    )


def process_usage(snapshot_names=None):
    names = set((snapshot_names or (
        "ultron", "python", "ollama", "llama", "chromium", "chrome", "msedge",
    )))
    result = {}
    for process in psutil.process_iter(
        ["name", "pid", "memory_info", "cpu_percent", "num_threads"]
    ):
        try:
            name = (process.info.get("name") or "").lower()
            category = None
            if "ollama" in name or "llama" in name:
                category = "ollama"
            elif "chromium" in name or "chrome" in name or "msedge" in name:
                category = "browser"
            elif "whisper" in name:
                category = "whisper"
            elif "ultron" in name:
                category = "ultron"
            elif name == "python.exe" or name == "pythonw.exe":
                category = "ultron"
            if category is None:
                continue
            memory = process.info.get("memory_info")
            rss_mb = memory.rss / 1048576.0 if memory else 0.0
            result.setdefault(category, {
                "process_count": 0,
                "rss_mb": 0.0,
                "working_set_mb": 0.0,
                "cpu_percent": 0.0,
                "threads": 0,
            })
            result[category]["process_count"] += 1
            result[category]["rss_mb"] += rss_mb
            result[category]["working_set_mb"] += rss_mb
            result[category]["threads"] += process.info.get("num_threads") or 0
            result[category]["cpu_percent"] += process.cpu_percent(None)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    for category in result:
        for key in ("rss_mb", "working_set_mb", "cpu_percent"):
            result[category][key] = round(result[category][key], 1)
    return result


class ResourceScheduler:
    LOW_MEMORY_AVAILABLE_MB = 1400.0
    HIGH_COMMIT_PERCENT = 88.0

    def __init__(self):
        self._lock = threading.RLock()
        self._inference_active = 0
        self._whisper_active = 0
        self._browser_active = 0

    def snapshot(self):
        return memory_snapshot()

    def under_memory_pressure(self):
        snapshot = memory_snapshot()
        return (
            snapshot.available_mb < self.LOW_MEMORY_AVAILABLE_MB
            or snapshot.commit_percent >= self.HIGH_COMMIT_PERCENT
            or snapshot.percent >= 90.0
        )

    def begin(self, workload):
        with self._lock:
            if workload == "inference":
                if self._whisper_active > 0:
                    return False, "ULTRON is using voice recognition. Wait until the voice task finishes."
                if self._browser_active > 0 and self.under_memory_pressure():
                    return False, (
                        "Low memory while browser automation is active: local inference is deferred "
                        "until memory pressure clears or the browser closes."
                    )
                self._inference_active += 1
                return True, ""
            if workload == "whisper":
                if self._inference_active > 0:
                    return False, "ULTRON is generating a local AI response. Voice recognition will retry afterward."
                if self.under_memory_pressure():
                    return False, "Low memory: ULTRON paused voice recognition to protect the system."
                self._whisper_active += 1
                return True, ""
            if workload == "browser":
                if self.under_memory_pressure() and self._inference_active > 0:
                    return False, "Low memory: browser automation will wait until local AI inference finishes."
                self._browser_active += 1
                return True, ""
            raise ValueError("Unknown workload type.")

    def end(self, workload):
        with self._lock:
            attribute = {
                "inference": "_inference_active",
                "whisper": "_whisper_active",
                "browser": "_browser_active",
            }.get(workload)
            if not attribute:
                raise ValueError("Unknown workload type.")
            current = getattr(self, attribute)
            setattr(self, attribute, max(0, current - 1))

    def counts(self):
        with self._lock:
            return {
                "inference": self._inference_active,
                "whisper": self._whisper_active,
                "browser": self._browser_active,
            }


resource_scheduler = ResourceScheduler()
