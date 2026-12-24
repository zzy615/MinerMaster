"""Resource limits shared by local ingestion and research."""
from dataclasses import asdict, dataclass
import os
import threading
import time

import psutil

MIB = 1024**2


class BudgetExceeded(ValueError):
    pass


@dataclass(frozen=True)
class Budget:
    memory_mb: int | None = 512
    preview_rows: int = 20
    page_size: int = 100
    discovery_entries: int = 1000
    batch_rows: int = 16384
    batch_bytes: int = 8 * MIB
    parse_bytes: int = MIB
    record_bytes: int = MIB
    shard_bytes: int = 64 * MIB
    shard_decoded_bytes: int = 128 * MIB
    scan_bytes: int | None = 1024 * MIB
    output_bytes: int | None = 5120 * MIB
    seconds: int | None = 300

    def __post_init__(self):
        for key, value in asdict(self).items():
            if key in {"seconds", "memory_mb", "scan_bytes", "output_bytes"} and value is None:
                continue
            if type(value) is not int or value <= 0:
                raise ValueError(f"{key} 必须为正整数")
        if self.page_size > self.discovery_entries:
            raise ValueError("每页大小不得超过扫描条目上限")
        if self.record_bytes > self.parse_bytes or self.parse_bytes > self.batch_bytes:
            raise ValueError("记录、解析块及批次字节上限必须依次递增")
        if self.memory_mb is not None and 4 * self.batch_bytes > self.memory_mb * MIB:
            raise ValueError("内存额度不足以容纳批次及转换缓冲")

    def effective(self):
        return asdict(self)

    @classmethod
    def for_local_read(cls, **limits):
        limits.update(memory_mb=None, scan_bytes=None, output_bytes=None)
        return cls(**limits)


from functools import lru_cache


@lru_cache(maxsize=1)
def _performance_info():
    if os.name != "nt":
        return None
    import ctypes as c
    # PERFORMANCE_INFORMATION: cb, ten SIZE_T counters, three DWORDs.
    class Info(c.Structure):
        _fields_ = [("cb", c.c_uint32), ("counts", c.c_size_t * 10), ("tail", c.c_uint32 * 3)]
    return Info


def commit_available():
    if os.name != "nt":
        return None
    import ctypes as c
    info = _performance_info()()
    info.cb = c.sizeof(info)
    if not c.windll.psapi.GetPerformanceInfo(c.byref(info), info.cb):
        raise c.WinError()
    return (info.counts[1] - info.counts[0]) * info.counts[9]


class Meter:
    def __init__(self, budget, cancelled=None):
        self.budget = budget
        self.cancelled = cancelled
        self.started = time.monotonic()
        self.process = psutil.Process()
        self.peak_rss = self.process.memory_info().rss
        self.scanned = self.written = self.rows = self.source_bytes = 0
        self.lock = threading.RLock()
        self.l1 = False
        self.min_commit_free = None

    def enable_l1(self):
        self.l1 = True
        self.check()

    def check(self, extra=0):
        if self.cancelled is not None and self.cancelled():
            raise InterruptedError("作业已取消")
        if self.budget.seconds is not None and time.monotonic() - self.started >= self.budget.seconds:
            raise BudgetExceeded("达到时间预算")
        rss = self.process.memory_info().rss
        with self.lock:
            self.peak_rss = max(self.peak_rss, rss)
            if self.l1:
                free = commit_available()
                if free is not None:
                    self.min_commit_free = min(self.min_commit_free or free, free)
                    if free <= extra + 256 * MIB:
                        raise BudgetExceeded(f"Windows 提交内存余量不足，剩余 {free // MIB} MiB，预计新增 {extra // MIB} MiB，保留 256 MiB")
                if rss + extra >= 8192 * MIB:
                    raise BudgetExceeded("达到 8 GiB 内存上限")
        if self.budget.memory_mb is not None and rss + extra > self.budget.memory_mb * MIB:
            raise BudgetExceeded("内存预算不足，请缩小日期、标的或字段范围")

    def scan(self, count):
        with self.lock:
            self.scanned += count
        if self.budget.scan_bytes is not None and self.scanned > self.budget.scan_bytes:
            raise BudgetExceeded("达到扫描字节预算，扫描未完成")

    def output(self, count):
        with self.lock:
            self.written += count
        if self.budget.output_bytes is not None and self.written > self.budget.output_bytes:
            raise BudgetExceeded("达到输出磁盘预算")

    def report(self):
        return dict(scan_bytes=self.scanned, source_bytes=self.source_bytes, written_bytes=self.written, rows=self.rows,
                    peak_rss=self.peak_rss, seconds=time.monotonic() - self.started,
                    min_commit_free=self.min_commit_free, daily_workers=getattr(self, "daily_workers", 0), arrow_threads=getattr(self, "arrow_threads", 0))


class ResourcePool:
    def __init__(self, limit_mb=None, service_reserve_mb=128):
        available = psutil.virtual_memory().available // MIB
        self.limit_mb = limit_mb if limit_mb is not None else max(0, min(4096, available // 4) - service_reserve_mb)
        self.reserve_mb = service_reserve_mb
        self.active = {}
        self.lock = threading.Lock()

    def available_limit_mb(self):
        available = psutil.virtual_memory().available // MIB - self.reserve_mb
        return max(0, min(self.limit_mb, available))

    def acquire(self, ident, kind, memory_mb):
        if memory_mb is not None and (memory_mb <= 0 or memory_mb > self.limit_mb):
            raise BudgetExceeded("请求内存超过本机共享额度")
        with self.lock:
            if ident in self.active:
                return False
            if any(active_kind == kind for active_kind, _ in self.active.values()):
                return False
            reserved = sum(amount for _, amount in self.active.values())
            if memory_mb is not None and reserved + memory_mb > self.available_limit_mb():
                return False
            self.active[ident] = (kind, memory_mb or 0)
            return True

    def release(self, ident):
        with self.lock:
            self.active.pop(ident, None)

    def allocate(self, ident, kind, requested, *, fixed):
        if fixed and not 128 <= requested <= self.limit_mb:
            raise BudgetExceeded("请求内存超过本机共享额度")
        with self.lock:
            if ident in self.active or any(active_kind == kind for active_kind, _ in self.active.values()):
                return None
            reserved = sum(amount for _, amount in self.active.values())
            room = self.available_limit_mb() - reserved
            amount = requested if fixed else min(requested, room)
            if not 128 <= amount <= room:
                return None
            self.active[ident] = (kind, amount)
            return amount


def process_tree(pid):
    """Windows virtual-environment Python may start through a launcher process."""
    leader = psutil.Process(pid)
    return [leader, *leader.children(recursive=True)]


def process_tree_rss(pid):
    total = 0
    for child in process_tree(pid):
        try:
            total += child.memory_info().rss
        except psutil.NoSuchProcess:
            continue
    return total


def stop_process_tree(pid):
    try:
        children = process_tree(pid)
    except psutil.NoSuchProcess:
        return
    for child in reversed(children):
        try:
            child.kill()
        except psutil.NoSuchProcess:
            continue


def windows_memory_limit(limit_mb):
    """Cap committed memory before worker imports/decodes source data."""
    if limit_mb is None or os.name != "nt":
        return None
    import ctypes as c
    from ctypes import wintypes as w

    class Basic(c.Structure):
        _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64),
                    ("flags", w.DWORD), ("min_working", c.c_size_t),
                    ("max_working", c.c_size_t), ("active", w.DWORD),
                    ("affinity", c.c_size_t), ("priority", w.DWORD),
                    ("scheduling", w.DWORD)]

    class Extended(c.Structure):
        _fields_ = [("basic", Basic), ("io", c.c_uint64 * 6),
                    ("process_limit", c.c_size_t), ("job_limit", c.c_size_t),
                    ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]

    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise c.WinError(c.get_last_error())
    info = Extended()
    info.basic.flags = 0x100
    info.process_limit = limit_mb * MIB
    if not kernel.SetInformationJobObject(handle, 9, c.byref(info), c.sizeof(info)) or not kernel.AssignProcessToJobObject(handle, kernel.GetCurrentProcess()):
        error = c.WinError(c.get_last_error())
        kernel.CloseHandle(handle)
        raise error
    return handle
