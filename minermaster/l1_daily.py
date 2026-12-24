"""Ordered daily partitions for registered mainland L1 snapshot files."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import re

import numpy as np
import pandas as pd
import psutil
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from .formula import ROLLING
from .resources import MIB, commit_available
from .local_data import verify_source
from .ingestion import effective_source

FIELDS = ["last_px", "bid_sz_1", "ask_sz_1", "delta_volume", "spread_1", "book_imbalance_1"]
COLUMNS = ["instrument_id", "trading_date", "trade_time", *FIELDS]


def workers(cores, logical, available):
    return max(1, min(4, cores // 4, logical // 3, available // (768 * MIB)))


def reduce_file(table, day, check, fields=FIELDS, rules=None):
    check()
    if not len(table) or any(table[k].null_count for k in COLUMNS[:3]):
        raise ValueError("缺失日期、时间、股票代码或空分区")
    dates = pc.min_max(table["trading_date"]).as_py()
    if not all(d == day.date() for d in dates.values()):
        raise ValueError("分区日期不一致")
    ids = table["instrument_id"].combine_chunks().dictionary_encode()
    codes = ids.indices.to_numpy()
    n = len(ids.dictionary)
    t, rem = np.divmod(table["trade_time"].cast(pa.int64()).to_numpy(), 60_000_000_000)
    if (rem.any() or not (((570 <= t) & (t <= 690)) | ((780 <= t) & (t <= 900))).all()
            or t.min() > 571 or t.max() < 897):
        raise ValueError("非法或不完整交易时段")
    keys = codes.astype(np.int64) * 331 + t - 570
    if not (np.diff(keys) > 0).all() and len(np.unique(keys)) != len(keys):
        raise ValueError("重复的 L1 股票时间键")
    order = None if (np.diff(keys) > 0).all() else np.argsort(keys)
    del keys, rem
    values = {"symbol": ids.dictionary.to_pylist(),
              "timestamp": day.tz_convert("UTC") + pd.Timedelta(hours=15)}
    for name in fields:
        check()
        x = table[name].to_numpy().astype(float, copy=False)
        valid = ~np.isnan(x)
        if name.startswith("cum_"):
            seq, groups = (x, codes) if order is None else (x[order], codes[order])
            if ((groups[1:] == groups[:-1]) & (seq[1:] < seq[:-1])).any():
                raise ValueError("日内累计值回退 " + name)
        if name == "mid_px":
            bid = table["bid_px_1"].to_numpy()
            valid &= (bid > 0) & (table["ask_px_1"].to_numpy() >= bid)
        if re.fullmatch(r"(ask|bid)_(px|sz)_[1-5]", name) and (x < 0).any():
            raise ValueError("盘口档位出现负值")
        rule = (rules or {}).get(name, "sum" if name.startswith("delta_") else ("last" if rules is not None or name == "last_px" else "mean"))
        if name in ("last_px", "mid_px"):
            valid &= x > 0
        if rule == "last":
            last = np.full(n, -1, dtype=np.int64)
            np.maximum.at(last, codes[valid], t[valid])
            use = valid & (t == last[codes])
            result = np.full(n, np.nan)
            result[codes[use]] = x[use]
        else:
            method = ROLLING["ts_" + rule]
            grouped = pd.Series(x[valid]).groupby(codes[valid], sort=False)
            result = grouped.agg(method).reindex(range(n)).to_numpy(dtype=float)
        values[name] = result
    return pd.DataFrame(values).sort_values("symbol").reset_index(drop=True)


def partitions(store, record, columns, start, end, symbols, price):
    fields = set(columns) - {"timestamp", "symbol"}
    if (record.get("storage_mode") != "external" or price != "last_px" or symbols
            or not fields <= {f["mapped_to"] for f in record.get("fields", [])}.union(FIELDS) or any(record.get("scope", {}).values())
            or record.get("mapping") != {"instrument_id": "symbol"}
            or record.get("timestamp_format") or record.get("time_unit")):
        return None
    files = []
    previous = None
    for source in record["source_files"]:
        match = re.fullmatch(r"asof_(\d{8})\.parquet", Path(source["path"]).name)
        if not match or source.get("format") != "parquet":
            return None
        day = pd.Timestamp(match[1], tz="Asia/Shanghai")
        if previous is not None and day <= previous:
            return None
        previous = day
        close = day.tz_convert("UTC") + pd.Timedelta(hours=15)
        if close <= end and (start is None or close >= start):
            files.append((day, effective_source(store, record["id"], source)))
    return files


def run(files, columns, spec, meter):
    fields = [k for k in columns if k not in ("timestamp", "symbol")]
    projection = list(fields)
    if "mid_px" in fields:
        projection = list(dict.fromkeys(fields + ["bid_px_1", "ask_px_1"]))
    room = min(psutil.virtual_memory().available, commit_available() or 8192*MIB,
               (meter.budget.memory_mb or 8192)*MIB-meter.process.memory_info().rss)
    cores = psutil.cpu_count(logical=False) or 1
    logical = psutil.cpu_count() or 1
    profile = spec.get("parallelism", "auto")
    count = workers(cores, logical, room)
    if profile == "fast":
        count = max(1, min(6, cores//2, logical//2, (room-512*MIB)//(512*MIB)))
    if profile == "serial":
        count = 1
    count = max(1, min(count, len(files)))
    count = min(count, max(1, (room-512*MIB)//((384+20*len(projection))*MIB)))
    threads = 1 if profile == "serial" else min(4 if profile == "fast" else 2, max(1, cores-count))
    if threads > 1:
        pa.set_cpu_count(threads)
    meter.arrow_threads = threads
    meter.daily_workers = count
    stopped = threading.Event()
    errors = []
    def check():
        if stopped.is_set():
            raise InterruptedError("日频批处理停止")
        meter.check()

    def read(item):
        try:
            day, source = item
            check()
            verify_source(source, meter)
            chunks = []
            with pq.ParquetFile(source["path"], pre_buffer=False) as pf:
                if not 0 < pf.metadata.num_rows <= 2_000_000:
                    raise ValueError("L1 日分区行数异常")
                for batch in pf.iter_batches(65536, columns=COLUMNS[:3]+projection, use_threads=threads > 1):
                    check()
                    chunks.append(batch)
            result = reduce_file(pa.Table.from_batches(chunks), day, check, fields, spec.get("rules", {}))
            verify_source(source, meter)
            with meter.lock:
                meter.source_bytes += source["size"]
            return result[columns]
        except Exception as exc:
            errors.append(exc)
            stopped.set()
            raise

    pending = deque()
    pool = ThreadPoolExecutor(count, thread_name_prefix="l1-day")
    try:
        for item in files:
            check()
            pending.append(pool.submit(read, item))
            if len(pending) == count:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()
    except Exception:
        if errors:
            raise errors[0]
        raise
    finally:
        stopped.set()
        pool.shutdown(wait=True, cancel_futures=True)
