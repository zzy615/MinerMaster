"""All registered vendor L1 days, bounded parallel decode and serial eligibility."""
import os
import sys

if __name__ == "__main__":
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[key] = "1"

import json
import sqlite3
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import psutil
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from minermaster.local_data import verify_source
from minermaster.resources import Budget, BudgetExceeded, Meter, MIB, commit_available, windows_memory_limit
from minermaster.stock_universe import StockUniverse

from minermaster.l1_daily import COLUMNS, FIELDS, reduce_file, workers


def sources():
    with sqlite3.connect("file:workspace/catalog.sqlite?mode=ro", uri=True) as db:
        rows = db.execute("""SELECT body FROM records WHERE kind='dataset'
                           AND json_extract(body,'$.adapter')='l1'""")
        record = max((json.loads(r[0]) for r in rows), key=lambda r: len(r["source_files"]))
    files = sorted(record["source_files"], key=lambda f: Path(f["path"]).name)
    if not files or record["mapping"].get("instrument_id") != "symbol" or any(record["scope"].values()):
        raise ValueError("需要完整、未裁剪的本地 L1 日分区")
    paths = {Path(f["path"]) for f in files}
    if len(paths) != len(files) or paths != set(Path(files[0]["path"]).parent.glob("*.parquet")):
        raise ValueError("登记范围与源目录不一致")
    return files


def main():
    started = time.monotonic()
    process = psutil.Process()
    meter = Meter(Budget(memory_mb=8192, seconds=None, scan_bytes=None))
    stop = threading.Event()
    report = dict(memory_mb=8192, fields=FIELDS, completed=0, rows=0, daily_rows=0, stage="startup")
    errors = []
    lock = threading.Lock()

    def check():
        if stop.is_set():
            raise InterruptedError("已停止")
        meter.check()
        info = process.memory_info()
        private = getattr(info, "private", info.rss)
        with lock:
            report["peak_private"] = max(report.get("peak_private", 0), private)
        if private >= 8192 * MIB:
            raise BudgetExceeded("私有内存达到 8 GiB")

    def fail(exc):
        with lock:
            if not errors:
                errors.append(exc)
            stop.set()

    def monitor():
        while not stop.wait(.05):
            try:
                check()
            except Exception as exc:
                fail(exc)

    def read(source):
        try:
            check()
            verify_source(source, meter)
            date = Path(source["path"]).stem.removeprefix("asof_")
            day = pd.Timestamp(date, tz="Asia/Shanghai")
            with pq.ParquetFile(source["path"], pre_buffer=False) as pf:
                if pf.metadata.num_rows > 2_000_000:
                    raise ValueError("分区超出日文件容量")
                chunks = []
                for batch in pf.iter_batches(65536, columns=COLUMNS, use_threads=False):
                    check()
                    chunks.append(batch)
                table = pa.Table.from_batches(chunks)
                result = reduce_file(table, day, check)
                verify_source(source, meter)
                return len(table), result
        except Exception as exc:
            fail(exc)
            raise

    try:
        windows_memory_limit(8192)
        meter.enable_l1()
        free = commit_available()
        logical = len(process.cpu_affinity()) if hasattr(process, "cpu_affinity") else os.cpu_count()
        cores = psutil.cpu_count(logical=False) or logical
        room = min(psutil.virtual_memory().available, free if free is not None else 8192*MIB)
        count = workers(cores, logical, room)
        pa.set_cpu_count(1)
        pa.set_io_thread_count(1)
        files = sources()
        report.update(physical=cores, logical=logical, max_workers=count, num_threads=1,
                      files=len(files), initial_commit_free=free, stage="read")
        universe = StockUniverse(dict(root=os.getenv("MINERMASTER_STOCK_STATUS_ROOT", "F:/daily_data/08_stock_status"),
                                      l1=True), meter)
        watcher = threading.Thread(target=monitor, daemon=True)
        watcher.start()
        pool = ThreadPoolExecutor(max_workers=count)
        pending = deque()
        try:
            inputs = iter(files)
            for _ in range(min(count, len(files))):
                check()
                source = next(inputs)
                pending.append((source, pool.submit(read, source)))
            while pending:
                source0, future = pending.popleft()
                report["current"] = Path(source0["path"]).name
                rows, frame = future.result()
                check()
                report["stage"] = "eligibility"
                filtered = universe.apply(frame, frame.timestamp.notna())
                report["completed"] += 1
                report["rows"] += rows
                report["daily_rows"] += len(filtered)
                report["universe"] = dict(universe.counts)
                report["stage"] = "read"
                if report["completed"] % 50 == 0:
                    print(report["completed"], round(time.monotonic()-started, 2), flush=True)
                source = next(inputs, None)
                if source is not None:
                    check()
                    pending.append((source, pool.submit(read, source)))
            check()
            report["status"] = "completed"
        finally:
            stop.set()
            pool.shutdown(wait=True, cancel_futures=True)
            watcher.join()
            if errors:
                raise errors[0]
    except Exception as exc:
        report.update(status="memory_stopped" if isinstance(exc, (MemoryError, BudgetExceeded)) else "failed",
                      error=str(exc), error_type=type(exc).__name__)
    finally:
        report.update(seconds=time.monotonic()-started, min_commit_free=meter.min_commit_free,
                      peak_rss=getattr(process.memory_info(), "peak_wset", meter.peak_rss))
        Path("reports/l1_hybrid_full.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf8")
        print(json.dumps(report, ensure_ascii=False))
    return 0 if report["status"] == "completed" else 2


if __name__ == "__main__":
    sys.exit(main())
