"""Register sources and publish filtered local data in bounded shards."""
from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil

import pandas as pd

from .batch_io import batches
from .local_data import select_sources, source_hint, source_record, verify_source, version_path
from .resources import Budget, BudgetExceeded, Meter
from .store import encode, uid


def preview(path, budget=None, meter=None):
    meter = meter or Meter(budget or Budget.for_local_read())
    reader = batches(path, meter, strings=("symbol", "ticker", "instrument_id", "ts_code"))
    try:
        sample = next(reader, None)
        if sample is None:
            raise ValueError("文件没有可预览的数据行")
        return dict(fields=[dict(name=name, dtype=str(sample[name].dtype)) for name in sample],
                    hints=source_hint(path),
                    sample=json.loads(sample.head(meter.budget.preview_rows).to_json(orient="records", date_format="iso")),
                    budget=meter.budget.effective(), resources=meter.report())
    finally:
        reader.close()


def normalize(frame, mapping, metadata):
    if table := metadata.get("financial_profile"):
        from .financial import candidate_dates, next_day
        available = next_day(candidate_dates(frame, table))
        result = frame.rename(columns={"ts_code": "symbol", "end_date": "period_end"})
        result["symbol"] = result.symbol.astype("string")
        result["available_at"] = result["timestamp"] = available
        return result
    if not set(mapping) <= set(frame):
        raise ValueError("字段映射引用不存在的列")
    if metadata.get("adapter") == "l1" and "timestamp" not in mapping.values():
        if "timestamp" in frame:
            raise ValueError("L1 合成时间列与源字段冲突")
        # Nanosecond time64 columns may appear as datetime.time in pandas.
        frame["timestamp"] = (
            pd.to_datetime(frame["trading_date"]).dt.strftime("%Y-%m-%d") + " " + frame["trade_time"].astype(str)
        )
    result = frame.rename(columns=mapping)
    if metadata["data_type"] == "financials" and "timestamp" not in result and "available_at" in result:
        result["timestamp"] = result.available_at
    if not result.columns.is_unique or not {"timestamp", "symbol"} <= set(result):
        raise ValueError("需有且仅有一列 timestamp 和 symbol")
    if result.symbol.isna().any():
        raise ValueError("标的标识不能为空")
    result["symbol"] = result.symbol.astype(str)
    unit, fmt = metadata.get("time_unit"), metadata.get("timestamp_format")
    if pd.api.types.is_numeric_dtype(result.timestamp) and not (unit or fmt):
        if metadata["data_type"] == "financials" and metadata.get("available_at_format"):
            fmt = metadata["available_at_format"]
        else:
            raise ValueError("数值时间需要显式 time_unit 或 timestamp_format")
    source_time = result.timestamp.astype(str) if fmt and not unit else result.timestamp
    stamp = pd.to_datetime(source_time, unit=unit, format=fmt, utc=bool(unit))
    if stamp.dt.tz is None:
        stamp = stamp.dt.tz_localize(metadata["timezone"], ambiguous="raise", nonexistent="raise")
    result["timestamp"] = stamp.dt.tz_convert("UTC")
    if metadata["data_type"] == "financials":
        if not {"available_at", "period_end"} <= set(result) or result.period_end.isna().any():
            raise ValueError("财务数据需要已确认的可用时间与报告期")
        available = pd.to_datetime(result.available_at.astype(str), format=metadata.get("available_at_format"))
        if available.dt.tz is None:
            available = available.dt.tz_localize(metadata["timezone"], ambiguous="raise", nonexistent="raise")
        rule = metadata.get("availability_rule")
        if metadata.get("adapter") == "daily_data" and rule not in {"actual_timestamp", "next_calendar_day"}:
            raise ValueError("日频财务需要确认实际可用时间或次自然日起可用规则")
        if rule == "next_calendar_day":
            available = available.dt.tz_convert(metadata["timezone"]).dt.normalize() + pd.DateOffset(days=1)
        result["available_at"] = available.dt.tz_convert("UTC")
        result["timestamp"] = result.available_at
    if result.timestamp.isna().any():
        raise ValueError("缺失有效时间")
    if metadata["data_type"] == "trades":
        if not {"price", "quantity"} <= set(result):
            raise ValueError("逐笔需映射 price 和 quantity")
        if result[["price", "quantity"]].isna().any().any() or (result.price <= 0).any() or (result.quantity < 0).any():
            raise ValueError("逐笔成交价格或数量无效")
    if metadata["data_type"] == "orderbook" and metadata.get("adapter") in {"l1", "tardis_snapshot"}:
        if metadata.get("book_kind") != "snapshot":
            raise ValueError("宽表盘口须明确指定 book_kind=snapshot")
        for side in ("bid", "ask"):
            if metadata["adapter"] == "l1":
                names = [(f"{side}_px_{i}", f"{side}_sz_{i}") for i in range(1, 6)]
            else:
                names = [(f"{side}s[{i}].price", f"{side}s[{i}].amount") for i in range(25)]
            for price, size in names:
                if price in result and size in result:
                    # L1 vendor snapshots retain sizes on some zero-price
                    # levels. Keep the raw values; zero quotes are unusable in
                    # the snapshot derivation. Tardis retains strict checks.
                    inconsistent_zero = (metadata["adapter"] != "l1"
                                         and ((result[price] == 0) & (result[size] > 0)).any())
                    if (result[price] < 0).any() or (result[size] < 0).any() or inconsistent_zero:
                        raise ValueError("盘口档位出现无效价格或数量")
    return result


def utc(value):
    return pd.Timestamp(value).tz_convert("UTC") if pd.Timestamp(value).tzinfo else pd.Timestamp(value, tz="UTC")


def source_batches(source, metadata, mapping, meter, fields=None, start=None, end=None, symbols=None, observe=None, *, early_filter=True):
    verify_source(source, meter)
    if metadata.get("industry_profile"):
        from .industry import snapshot_batches
        for data, _, _ in snapshot_batches(source, metadata, meter, projected=True):
            if start is not None:
                data = data[data.timestamp >= utc(start)]
            if end is not None:
                data = data[data.timestamp <= utc(end)]
            if symbols is not None:
                data = data[data.symbol.isin(symbols)]
            if not data.empty:
                yield data if fields is None else data[list(dict.fromkeys([*fields, "timestamp", "symbol"]))]
        verify_source(source, meter)
        return
    inverse = {renamed: raw for raw, renamed in mapping.items()}
    required = {"timestamp", "symbol"}
    if metadata["data_type"] == "financials":
        required.update(("available_at", "period_end"))
    if metadata["data_type"] == "trades":
        required.update(("price", "quantity"))
    projected = None
    if fields is not None:
        projected = [inverse.get(name, name) for name in dict.fromkeys([*fields, *sorted(required)])]
        if metadata.get("financial_profile"):
            projected = list(dict.fromkeys([*projected, "ann_date"]))
            if metadata["financial_profile"].startswith(("01_", "02_", "03_")):
                projected = list(dict.fromkeys([*projected, "report_type"]))
        if metadata.get("adapter") == "daily_data" and metadata["data_type"] == "financials" and "timestamp" not in inverse:
            projected.remove("timestamp")
        if metadata.get("adapter") == "l1" and "timestamp" not in inverse:
            projected.remove("timestamp")
            projected.extend(name for name in ("trading_date", "trade_time") if name not in projected)
    active_mapping = mapping if projected is None else {key: value for key, value in mapping.items() if key in projected}

    select_rows = None
    if early_filter and metadata.get("adapter") == "l1" and source.get("format") == "parquet":
        import pyarrow as pa
        import pyarrow.compute as pc
        from bisect import bisect_left
        zone = metadata["timezone"]
        lower_day = utc(start).tz_convert(zone).date() if start else None
        upper_day = utc(end).tz_convert(zone).date() if end else None
        requested = sorted(set(symbols)) if symbols is not None else None
        allowed = pa.array(requested, type=pa.string()) if requested is not None else None

        def select_rows(batch):
            symbol = batch.column(inverse.get("symbol", "symbol"))
            if allowed is not None and (pa.types.is_string(symbol.type) or pa.types.is_large_string(symbol.type)):
                batch = batch.filter(pc.is_in(symbol, value_set=allowed.cast(symbol.type)))
            if "timestamp" not in inverse and "trading_date" in batch.schema.names:
                dates = batch.column("trading_date")
                if pa.types.is_date(dates.type):
                    if lower_day:
                        batch = batch.filter(pc.greater_equal(dates, pa.scalar(lower_day, type=dates.type)))
                    if upper_day:
                        batch = batch.filter(pc.less_equal(batch.column("trading_date"), pa.scalar(upper_day, type=dates.type)))
            return batch

    def group_selected(group):
        symbol_name = inverse.get("symbol", "symbol")
        time_name = "trading_date" if metadata.get("adapter") == "l1" else inverse.get("timestamp", "timestamp")
        for index in range(group.num_columns):
            column = group.column(index)
            stats = column.statistics
            if not stats or not stats.has_min_max:
                continue
            if column.path_in_schema == symbol_name and symbols is not None and isinstance(stats.min, str):
                if select_rows is not None:
                    pos = bisect_left(requested, stats.min)
                    if pos == len(requested) or requested[pos] > stats.max:
                        return False
                elif not any(stats.min <= symbol <= stats.max for symbol in symbols):
                    return False
            if column.path_in_schema == time_name and metadata["data_type"] != "financials":
                try:
                    if metadata.get("adapter") == "l1":
                        if "timestamp" in inverse:
                            continue
                        if select_rows is not None:
                            lower, upper = lower_day, upper_day
                        else:
                            zone = metadata["timezone"]
                            lower = utc(start).tz_convert(zone).date() if start else None
                            upper = utc(end).tz_convert(zone).date() if end else None
                        left, right = pd.Timestamp(stats.min).date(), pd.Timestamp(stats.max).date()
                    elif isinstance(stats.min, datetime) and stats.min.tzinfo is not None:
                        lower, upper = utc(start) if start else None, utc(end) if end else None
                        left, right = utc(stats.min), utc(stats.max)
                    else:
                        continue
                    if (lower is not None and right < lower) or (upper is not None and left > upper):
                        return False
                except (TypeError, ValueError, OverflowError):
                    continue
        return True

    strings = ("ts_code", "ann_date", "f_ann_date", "end_date", "report_type") if metadata.get("financial_profile") else (
        inverse.get("symbol", "symbol"),)
    for raw in batches(source["path"], meter, projected, strings=strings,
                       accept_group=group_selected, select_rows=select_rows):
        meter.check(int(raw.memory_usage(deep=True).sum()) * 3)
        data = normalize(raw, active_mapping, metadata)
        if observe is not None and not data.empty:
            observe(data.timestamp.min(), data.timestamp.max())
        if start is not None:
            data = data[data.timestamp >= utc(start)]
        if end is not None:
            data = data[data.timestamp <= utc(end)]
        if symbols is not None:
            data = data[data.symbol.isin(symbols)]
        if not data.empty:
            yield data
    verify_source(source, meter)


def publish(store, paths, metadata, mapping, *, mode="external", output="parquet",
            fields=None, start=None, end=None, symbols=None, budget=None, meter=None,
            checksum=False, prefer=None, dataset_id=None, publication_id=None, progress=None, folder_summary=None,
            financial_evidence_path=None, industry=None):
    budget = budget or Budget.for_local_read(seconds=None)
    meter = meter or Meter(budget)
    if mode not in {"external", "managed"} or output not in {"parquet", "feather"}:
        raise ValueError("未知存储模式或转换格式")
    if not paths or (folder_summary is None and len(paths) > budget.discovery_entries):
        raise ValueError("请按扫描预算选择文件")
    if (start is None) != (end is None) or (start is not None and utc(start) > utc(end)):
        raise ValueError("需指定有效的起止范围")
    for key in ("asset_class", "market", "data_type", "frequency", "source", "timezone", "dataset_slug"):
        if not metadata.get(key):
            raise ValueError(f"缺少元数据 {key}")
    selected = select_sources(paths, prefer)
    from .financial import REVIEW_ONLY, profile
    from .financial_evidence import check_originals, evidence_source, snapshot_index
    table = metadata.get("financial_profile")
    profiles = {profile(path) for path in selected}
    if profiles - {None} and (profiles != {table} or table in REVIEW_ONLY or not folder_summary):
        raise ValueError("Tushare 财务文件须通过财务子表预设登记")
    if (table and profiles != {table}) or (financial_evidence_path and not table):
        raise ValueError("财务证据只能用于对应的 Tushare 子表")
    evidence = evidence_source(financial_evidence_path, meter) if financial_evidence_path else None
    if metadata.get("industry_profile"):
        from .industry import add_evidence, audited_snapshot, symbol_index
        import sqlite3
        from contextlib import closing
        if not industry or not folder_summary:
            raise ValueError("行业哑变量须通过行业目录登记")
        master = source_record(Path(industry["security_master"]).resolve(strict=True), meter, True)
        index, ambiguous = symbol_index(master["path"], meter)
        verify_source(master, meter)
        if not index:
            raise ValueError("证券主表没有可识别的交易所代码")
        metadata = {**metadata, "industry_symbols": index, "industry_ambiguous": ambiguous, "industry_excluded": {},
                    "industry_security_master": master}
        if industry.get("evidence_path"):
            evidence_source_record = source_record(Path(industry["evidence_path"]).resolve(strict=True), meter, True)
            metadata["industry_evidence"] = {**evidence_source_record, "index": "industry-evidence.sqlite"}
    sources = []
    for index, path in enumerate(selected):
        if index % budget.page_size == 0:
            meter.check()
        sources.append(source_record(path, meter, checksum))
        if metadata.get("industry_profile"):
            from datetime import date
            sources[-1]["verified_partition_date"] = date.fromisoformat(Path(path).name.split(".")[0]).isoformat()
    scope = dict(fields=fields, start=start, end=end, symbols=symbols)
    signature_parts = [sources, metadata, mapping, mode, output, scope, dataset_id]
    if evidence:
        signature_parts.append(evidence)
    if folder_summary is not None:
        signature_parts.append(folder_summary)
    signature = sha256(json.dumps(signature_parts, sort_keys=True).encode()).hexdigest()
    if publication_id:
        try:
            existing = store.get("dataset", publication_id)
        except KeyError:
            existing = None
        if existing:
            if existing.get("publication_signature") != signature:
                raise ValueError("发布标识对应另一份请求")
            return existing
        publication = store.find("publication", publication_id)
        if publication:
            dataset_id = publication["dataset_id"]
    dataset_id, version = dataset_id or uid(), publication_id or uid()
    relative = version_path(store, metadata, metadata["dataset_slug"], dataset_id, version)
    destination = store.path(relative)
    stage = store.path(f"staging/{version}")
    if destination.exists():
        record = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
        if record.get("publication_signature") != signature:
            raise ValueError("发布标识对应另一份请求")
        for shard in record["shards"]:
            if store.path(f"{relative}/{shard['path']}").stat().st_size != shard["bytes"]:
                raise ValueError("待恢复分片不完整")
        with store.connect(immediate=True) as db:
            job = store.find("data_job", version, db)
            if job and job["status"] in {"cancelled", "cancelling"}:
                raise InterruptedError("作业已取消")
            store.put("dataset", record, db)
            if job:
                complete_publication(store, record, job, meter, db)
        return record
    stage.mkdir()
    store.put("publication", {"id": version, "dataset_id": dataset_id, "path": relative})
    shards, counts, schema = [], defaultdict(int), None
    compression = "zstd" if output == "parquet" else "lz4"
    partition_timezone = metadata.get("partition_timezone", metadata["timezone"])

    def write_shard(part, day):
        meter.check(int(part.memory_usage(deep=True).sum()) * 3 + budget.batch_bytes)
        number = counts[day]
        if number > 999999:
            raise BudgetExceeded("日期分片超出编号上限")
        rel = f"date={day}/part-{number:06d}.{output}"
        target = stage / rel
        target.parent.mkdir(exist_ok=True)
        if shutil.disk_usage(stage).free < budget.shard_bytes:
            raise BudgetExceeded("暂存磁盘空间不足")
        if part.memory_usage(deep=True).sum() > budget.shard_decoded_bytes:
            size = budget.shard_bytes + 1
        else:
            if output == "parquet":
                part.to_parquet(target, compression=compression, index=False)
            else:
                part.reset_index(drop=True).to_feather(target, compression=compression)
            size = target.stat().st_size
        if size > budget.shard_bytes:
            target.unlink(missing_ok=True)
            if len(part) < 2:
                raise BudgetExceeded("单条记录超出分片上限")
            half = len(part) // 2
            write_shard(part.iloc[:half], day)
            write_shard(part.iloc[half:], day)
            return
        meter.output(size)
        counts[day] += 1
        shards.append(dict(path=rel, rows=len(part), bytes=size))

    finance_summary = defaultdict(int)
    industry_summary = defaultdict(int)
    def import_batches(index):
        nonlocal schema
        for ordinal, source in enumerate(sources, start=1):
            classified = bool(metadata.get("industry_profile"))
            if classified:
                data, diagnostics = audited_snapshot(source, metadata, meter)
                for key, count in diagnostics.items():
                    industry_summary[key] += count
                if data is not None:
                    if start is not None:
                        data = data[data.timestamp.between(utc(start), utc(end))]
                    if symbols is not None:
                        data = data[data.symbol.isin(symbols)]
                iterator = iter(()) if data is None or data.empty else iter([data])
            else:
                iterator = source_batches(source, metadata, mapping, meter, **scope)
            try:
                for data in iterator:
                    actual_fields = list(data.columns)
                    if schema is None:
                        inverse = {value: key for key, value in mapping.items()}
                        schema = [dict(name=inverse.get(name, name), dtype=str(data[name].dtype), mapped_to=name)
                                  for name in actual_fields]
                    schema_columns = [item["mapped_to"] for item in schema]
                    if actual_fields != schema_columns:
                        if folder_summary is None or set(actual_fields) != set(schema_columns):
                            raise ValueError(f"源文件映射后的列不一致: {source['path']}")
                        data = data[schema_columns]
                    if index is not None:
                        for key, count in check_originals(index, data, source).items():
                            finance_summary[key] += count
                    if mode == "managed":
                        days = data.timestamp.dt.tz_convert(partition_timezone).dt.strftime("%Y-%m-%d")
                        if metadata.get("financial_profile"):
                            days = days.fillna("0000-00-00")
                        for day, part in data.groupby(days, sort=False):
                            write_shard(part, day)
                    meter.rows += len(data)
                    if progress:
                        progress({**meter.report(), "files_total": len(sources), "files_processed": ordinal - 1})
                    if mode == "external" and index is None and not classified:
                        break
            finally:
                if not classified:
                    iterator.close()
            if mode == "external" and index is None and schema is not None and not classified:
                break
            if progress:
                progress({**meter.report(), "files_total": len(sources), "files_processed": ordinal})
    with (snapshot_index(stage / "original-financial.sqlite", evidence, table, meter) if evidence else nullcontext()) as index:
        import_batches(index)
    if industry_evidence := metadata.get("industry_evidence"):
        target = stage / industry_evidence["index"]
        with closing(sqlite3.connect(target)) as db:
            db.execute("PRAGMA cache_size=-2048")
            add_evidence(db, industry_evidence["path"], meter)
        meter.output(target.stat().st_size)
        verify_source({key: value for key, value in industry_evidence.items() if key != "index"}, meter)
    if not schema:
        raise ValueError("选定范围内没有可用数据")
    for index, source in enumerate(sources):
        if index % budget.page_size == 0:
            meter.check()
        verify_source({key: value for key, value in source.items() if key != "verified_partition_date"}, meter)
    record = {**metadata, "id": version, "dataset_id": dataset_id, "version": version, "path": relative,
              "manifest_schema_version": 2, "storage_mode": mode, "source_files": sources, "scope": scope,
              "publication_signature": signature,
              "mapping": mapping, "fields": schema, "shards": shards, "format": output if mode == "managed" else None,
              "compression": compression if mode == "managed" else None, "partition_timezone": partition_timezone,
              "partition_semantics": metadata.get("partition_semantics", "local_date"),
              "rows": meter.rows if mode == "managed" else None, "resources": meter.report(),
              "created_at": datetime.now(timezone.utc).isoformat()}
    if table:
        record["financial_evidence"] = ({**evidence, "index": "original-financial.sqlite", "counts": dict(finance_summary)}
                                        if evidence else None)
    pages = []
    for offset in range(0, len(sources), budget.page_size):
        name = f"sources-{len(pages):06d}.json"
        entries = sources[offset:offset + budget.page_size]
        data = encode(entries).encode("utf-8")
        meter.output(len(data))
        (stage / name).write_bytes(data)
        pages.append({"path": name, "count": len(entries)})
    record["source_pages"] = pages
    if folder_summary is not None:
        if table:
            folder_summary = {**folder_summary, "financial_evidence": record["financial_evidence"]}
        if record.get("industry_profile"):
            folder_summary = {**folder_summary, "industry_quality": dict(industry_summary), "data_type": "industry"}
        record["folder_import"] = folder_summary
    (stage / "manifest.json").write_text(encode(record), encoding="utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with store.connect(immediate=True) as db:
        meter.check()
        job = store.find("data_job", version, db)
        if job and job["status"] in {"cancelled", "cancelling"}:
            raise InterruptedError("作业已取消")
        os.replace(stage, destination)
        store.put("dataset", record, db)
        if job:
            complete_publication(store, record, job, meter, db)
    return record


def complete_publication(store, record, job, meter, db):
    folder = record.get("folder_import") or {}
    result = {"dataset_id": record["id"], "path": record["path"], **folder}
    if record.get("financial_profile") and folder:
        from .financial_import import schedule
        if outcome := schedule(store, record, db):
            result["imputation"] = outcome
    store.put("data_job", {**job, "status": "completed", "result": result,
                           "progress": {**meter.report(), **folder}}, db)


def source_index_key(store, record, source):
    return store.cache_key(["csv-date-v1", record["version"], source["path"], source.get("size"),
                            source.get("bytes"), source.get("mtime_ns")])


def has_daily_index(record, source):
    return (record.get("data_type") == "bars" and record.get("frequency") in {"1d", "1D"} and
            source.get("format") in {"csv", "csv.gz"} and source.get("integrity") == "size_mtime")


def indexed_sources(store, record, meter):
    if record.get("storage_mode") != "external":
        return record
    with store.connect() as db:
        entries = []
        for registered in record["source_files"]:
            meter.check()
            source = effective_source(store, record["id"], registered, db=db)
            index = store.find("source_time_index", source_index_key(store, record, source), db) if has_daily_index(record, source) else None
            entries.append({**registered, "verified_partition_date": index["date"]} if index else registered)
    return {**record, "source_files": entries}


def ordered_shards(files, meter, projected, workers):
    from concurrent.futures import ThreadPoolExecutor
    from collections import deque
    if workers == 1:
        for file in files:
            yield from batches(file, meter, projected)
        return
    pending = deque()
    def decode(file):
        meter.check()
        return list(batches(file, meter, projected))
    pool = ThreadPoolExecutor(workers, thread_name_prefix="daily")
    try:
        for file in files:
            meter.check()
            pending.append(pool.submit(decode, file))
            if len(pending) == workers:
                yield from pending.popleft().result()
        while pending:
            yield from pending.popleft().result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


def read_batches(store, record, meter, columns=None, start=None, end=None, symbols=None):
    if columns is not None and not set(columns) <= {field["mapped_to"] for field in record["fields"]}:
        raise ValueError("读取请求包含版本未登记的字段")
    projected = None if columns is None else list(dict.fromkeys([*columns, "timestamp", "symbol"]))
    if record.get("storage_mode") == "external":
        scope = record["scope"]
        start = max(filter(None, [start, scope["start"]]), key=utc, default=None)
        end = min(filter(None, [end, scope["end"]]), key=utc, default=None)
        if scope["symbols"] is not None:
            symbols = scope["symbols"] if symbols is None else sorted(set(symbols) & set(scope["symbols"]))
        if projected is None:
            projected = scope["fields"]
        zone = record.get("partition_timezone", record["timezone"])
        first = utc(start).tz_convert(zone).date().isoformat() if start else ""
        last = utc(end).tz_convert(zone).date().isoformat() if end else "9999"
        for registered in record["source_files"]:
            source = effective_source(store, record["id"], registered)
            date = registered.get("verified_partition_date")
            if date and not first <= date <= last:
                verify_source(source, meter)
                continue
            observed = set()
            def observe(low, high):
                if len(observed) < 2:
                    observed.update((low.tz_convert(zone).date().isoformat(), high.tz_convert(zone).date().isoformat()))
            collect = not date and has_daily_index(record, source)
            for frame in source_batches(source, record, record["mapping"], meter, projected, start, end, symbols,
                                        observe=observe if collect else None):
                yield frame if columns is None else frame[columns]
            if collect and len(observed) == 1:
                store.put("source_time_index", {"id": source_index_key(store, record, source), "date": observed.pop()})
        return
    folder = store.path(record["path"])
    if record.get("manifest_schema_version") == 2:
        zone = record["partition_timezone"]
        first = utc(start).tz_convert(zone).strftime("%Y-%m-%d") if start else ""
        last = utc(end).tz_convert(zone).strftime("%Y-%m-%d") if end else "9999"
        files = (store.path(f"{record['path']}/{item['path']}") for item in record["shards"]
                 if first <= item["path"][5:15] <= last)
    else:
        files = (file for file in sorted(folder.glob("*.parquet"))
                 if (not start or int(file.stem) >= utc(start).year) and (not end or int(file.stem) <= utc(end).year))
    workers = 1
    if (record.get("manifest_schema_version") == 2 and record.get("frequency") == "1d"
            and record.get("data_type") == "bars" and projected and getattr(meter, "managed_daily", False)
            and all(shard.get("rows", 99999) <= 8192 for shard in record["shards"])):
        import psutil
        from .resources import MIB, commit_available
        room = min(psutil.virtual_memory().available, commit_available() or 8192*MIB,
                   (meter.budget.memory_mb or 8192)*MIB - meter.process.memory_info().rss)
        workers = max(1, min(4,(psutil.cpu_count(logical=False) or 2)//2, room//(512*MIB)))
        meter.daily_workers = workers
    for frame in ordered_shards(files, meter, projected, workers):
        if start is not None:
            frame = frame[frame.timestamp >= utc(start)]
        if end is not None:
            frame = frame[frame.timestamp <= utc(end)]
        if symbols is not None:
            frame = frame[frame.symbol.isin(symbols)]
        if not frame.empty:
            yield frame if columns is None else frame[columns]


def materialize(store, record, meter, **scope):
    frames = []
    size = 0
    for batch in read_batches(store, record, meter, **scope):
        size += int(batch.memory_usage(index=True, deep=True).sum())
        meter.check(size * 2)
        frames.append(batch)
    if not frames:
        columns = scope.get("columns") or [field["mapped_to"] for field in record["fields"]]
        return pd.DataFrame(columns=columns)
    return pd.concat(frames, ignore_index=True)


def effective_source(store, dataset_id, source, db=None):
    key = store.cache_key({"dataset_id": dataset_id, "original_path": source["path"]})
    relocation = store.find("source_relocation", key, db)
    return relocation["replacement"] if relocation else {key: value for key, value in source.items()
                                                          if key != "verified_partition_date"}


def rebind_source(store, dataset_id, original_path, replacement, meter):
    dataset = store.get("dataset", dataset_id)
    if dataset.get("storage_mode") != "external":
        raise ValueError("仅外部引用可重新定位")
    source = next((item for item in dataset["source_files"] if item["path"] == original_path), None)
    if source is None:
        raise ValueError("源路径不属于该版本")
    if source.get("integrity") != "sha256":
        raise ValueError("当前版本仅记录大小和修改时间，请为新路径登记新版本")
    current = source_record(replacement, meter, checksum=True)
    if any(current[key] != source[key] for key in ("format", "size", "sha256")):
        raise ValueError("替代文件格式或内容与源版本不一致")
    key = store.cache_key({"dataset_id": dataset_id, "original_path": source["path"]})
    return store.put("source_relocation", dict(id=key, dataset_id=dataset_id,
                                                original_path=original_path, replacement=current))
