"""Plan bounded panel construction before allocating dense matrices."""
import time

from .auxiliary import attach_sources, bar_delay, sources_for
from .evaluation import utc
from .ingestion import indexed_sources, read_batches
from .research_cache import research_batches
from .research_protocol import research_config
from .resources import Budget, BudgetExceeded, Meter, MIB
from .stock_universe import StockUniverse, universe_version


RESEARCH_SCAN_BYTES = 2048 * MIB


def prepare(store, job, *, meter=None, materialize=True, progress=None, phase=None, freeze_id=None,
            replay_fields=None, replay_history=0, validation_fields=None):
    import pandas as pd

    config, protocol = research_config(job)
    if protocol is not None:
        phase = phase or "training"
        if phase not in {"training", "validation", "test", "holdout"}:
            raise ValueError("未知读取阶段")
        if phase == "validation" and protocol.version == 5:
            raise ValueError("两段协议没有独立验证区间")
        if phase in {"test", "holdout"}:
            frozen = store.find("frozen_research", freeze_id) if freeze_id else None
            if not frozen or frozen["task"] != job:
                raise ValueError("独立测试只能读取已冻结的配置")
        if phase == "holdout" and (protocol.version < 4 or not config.report_start):
            raise ValueError("任务未配置独立保留区间")
    elif phase is not None:
        raise ValueError("历史任务不支持分阶段读取")
    if replay_fields is not None and (not materialize or phase not in {"test", "holdout"}):
        raise ValueError("冻结字段投影仅用于测试或保留区间")
    if validation_fields is not None and (not materialize or phase != ("training" if protocol and protocol.version == 5 else "validation")
                                          or not set(validation_fields).issubset(job["fields"])):
        raise ValueError("验证字段投影须来自任务已选择的字段")
    record = store.get("dataset", job["dataset_id"])
    if record.get("financial_profile") or record.get("financial_imputation"):
        raise ValueError("严格财务数据须作为日线行情的辅助数据集")
    from . import l1_input
    l1 = l1_input.validate(record, job, config)
    auxiliary = sources_for(store, job, record)
    fundamental = bool(job.get("fundamental"))
    if fundamental:
        from .fundamental import settings
        directions = settings(job, record, auxiliary, config, protocol)
        if materialize and not directions["enabled"]:
            raise ValueError("没有可用的基本面方向：" + "，".join(directions["unavailable"].values()))
    if fundamental and (replay_fields is not None or validation_fields is not None):
        required = set(replay_fields if replay_fields is not None else validation_fields)
        auxiliary = [(dataset, {**source, "fields": subset}) for dataset, source in auxiliary
                     if (subset := {key: alias for key, alias in source["fields"].items() if alias in required})]
    budget = Budget(memory_mb=job.get("memory_mb", 2048), seconds=job.get("time_budget", 300),
                    scan_bytes=RESEARCH_SCAN_BYTES)
    meter = meter or Meter(budget)
    if l1 and l1.get("version")==2:
        from .l1_signals import preflight
        if materialize or phase!="training":
            raise ValueError("新版盘口按交易日流式执行")
        return preflight(store,job,config,meter,progress)
    if l1 and not materialize and not (job.get("id") or job.get("rerun_of")):
        raise ValueError("旧版 L1 仅可回放")
    meter.managed_daily = record.get("storage_mode") == "managed" and record.get("frequency") == "1d" and record.get("data_type") == "bars"
    if l1 or meter.managed_daily:
        meter.enable_l1()
    record = indexed_sources(store, record, meter)
    saved_universe = job.get("stock_universe")
    current_universe = universe_version(store, record) if saved_universe or not job.get("id") else None
    if saved_universe and saved_universe != current_universe:
        raise ValueError("每日股票状态来源已改变，原研究任务无法复现")
    universe = StockUniverse(current_universe, meter) if current_universe else None
    selected = (validation_fields if validation_fields is not None else
                job["fields"] if replay_fields is None else replay_fields)
    columns = list(dict.fromkeys(["timestamp", "symbol", *selected,
                                  config.reference_price, config.execution_price]))
    extra_fields = {alias for _, source in auxiliary for alias in source["fields"].values()}
    columns.extend(sorted(extra_fields - set(columns)))
    primary_columns = [name for name in columns if name not in extra_fields]
    if set((config.reference_price, config.execution_price)) & extra_fields:
        raise ValueError("参考价和执行价须来自主数据")
    keep_rows = materialize or bool(auxiliary)
    start = job.get("input_start")
    end = {"training": config.train_end, "validation": config.validation_end,
           "test": config.test_end, "holdout": config.report_end}.get(phase, config.test_end)
    if record.get("manifest_schema_version") == 2 and record.get("scope_required", True):
        if not start or (not job.get("symbols") and not job.get("all_symbols")):
            raise ValueError("新布局研究需要日期起点及明确的标的范围")
    if start and utc(start) >= utc(config.train_end):
        raise ValueError("数据起点需早于训练截止")
    symbols = job.get("symbols")
    if symbols == []:
        raise ValueError("标的范围为空")
    delay = bar_delay(record)
    physical_end = utc(end) - delay
    physical_start = utc(start) - delay if start else None
    engine = job.get("engine", "random")
    default_warmup = {"random": 20 * job.get("depth", 3), "gplearn": 0,
                      "alphaforge": 160, "minermaster": 320}.get(engine, 0)
    warmup_count = job.get("warmup_bars")
    warmup_count = default_warmup if warmup_count is None else warmup_count
    if type(warmup_count) is not int or not 0 <= warmup_count <= 100000:
        raise ValueError("预热 bar 数须为 0 至 100000 的整数")
    replay_start = None
    retained_from = None
    if (not l1 and replay_fields is not None and replay_history is not None and config.mode == "cross_sectional"
            and not auxiliary and physical_start is not None):
        replay_start = utc(config.test_start if phase == "test" else config.report_start) - delay
        floor = (indexed_warmup_start(store, record, meter, replay_start, symbols, replay_history)
                 if replay_history else replay_start)
        # If the formula needs the pre-training history, keep the original warmup and its eligibility rules.
        if floor is not None and floor >= physical_start:
            retained_from = floor
    frames, times, retained_times, found, warm = [], set(), set(), set(), None
    warm_times = []
    total, raw_bytes = 0, 0
    last_update = float("-inf")
    matrices = len(columns) + 16
    if universe:
        matrices += 4
    if fundamental:
        matrices += 2 * len(extra_fields) + 4
    if replay_fields is None and validation_fields is None and engine == "gplearn":
        matrices += job.get("population", 30)
    elif replay_fields is None and validation_fields is None and engine == "alphaforge":
        matrices += 64
    reader = research_batches if record.get("storage_mode") == "external" else read_batches
    read_start = None if physical_start and warmup_count else physical_start
    frozen_symbols = ()
    if retained_from is not None:
        read_start = physical_start
        if meter.managed_daily and phase == "test" and frozen.get("training_symbols"):
            frozen_symbols = frozen["training_symbols"]
            read_start = min(retained_from, utc(config.train_end) - delay + pd.Timedelta(nanoseconds=1))
    elif physical_start and warmup_count:
        if not l1:
            read_start = indexed_warmup_start(store, record, meter, physical_start, symbols, warmup_count)
    options = {"purpose": (protocol.version, phase)} if reader is research_batches and protocol and protocol.version >= 4 else {}
    key_only = (not materialize and record.get("storage_mode") == "managed"
                and (universe or any(source.get("industry_mode") for _, source in auxiliary)))
    estimated_value_bytes = 0
    if l1:
        reader = l1_input.batches
        options = dict(spec=l1, price=config.reference_price)
        if phase == "training" and record.get("storage_mode") == "external" and validation_fields is None:
            from .l1_handoff import handoff
            reader = handoff
            options.update(consume=materialize, context=[protocol.version, physical_start, warmup_count,
                                                        current_universe, job.get("auxiliary_sources") or []])
        key_only = False
    daily_transfer = (meter.managed_daily and phase == "training" and validation_fields is None
                      and not auxiliary and record.get("manifest_schema_version") == 2)
    if daily_transfer:
        import json
        from .l1_handoff import handoff
        key_only = False
        def daily_reader(*args):
            for block in read_batches(*args):
                if universe:
                    visible = block.timestamp.ge(physical_start) if physical_start else block.timestamp.notna()
                    block = universe.apply(block, visible)
                    block = block.reset_index(drop=True)
                    if block.empty:
                        continue
                    block["_mm_counts"] = None
                    block.at[0, "_mm_counts"] = json.dumps(dict(universe.counts))
                yield block
        reader = handoff
        options = dict(spec=None, price=config.reference_price, consume=materialize, daily_reader=daily_reader,
                       context=[protocol.version, physical_start, warmup_count, current_universe, str(delay)])
    if key_only:
        from pandas.api.types import pandas_dtype, is_numeric_dtype
        schema = {field["mapped_to"]: field["dtype"] for field in record["fields"]}
        if set(primary_columns) - schema.keys():
            raise ValueError("主行情缺少所选字段")
        for name in set(primary_columns) - {"timestamp", "symbol"}:
            try:
                numeric = is_numeric_dtype(pandas_dtype(schema[name]))
            except (ValueError, TypeError):
                numeric = False
            estimated_value_bytes += 8 if numeric else 128
    read_columns = ["timestamp", "symbol"] if key_only else primary_columns
    if universe and not l1:
        read_columns = list(dict.fromkeys([*read_columns, "isOpen"]))
    for frame in reader(store, record, meter, read_columns, read_start, physical_end, symbols, **options):
        if phase and (frame.timestamp > physical_end).any():
            raise ValueError("读取批次超出阶段授权截止")
        if progress and time.monotonic() - last_update >= 1:
            progress({**meter.report(), "phase": "market"})
            last_update = time.monotonic()
        if daily_transfer and universe:
            counts = frame.pop("_mm_counts").iloc[0]
            if counts and getattr(meter, "input_cache_hit", False):
                universe.counts.clear()
                universe.counts.update(json.loads(counts))
        elif universe:
            # Keep the common calendar and usable quotes for older holdings.
            frame = universe.apply(frame, frame.timestamp.ge(physical_start) if physical_start else frame.timestamp.notna())
        key_columns = ["timestamp", "symbol", "_research_eligible"] if universe else ["timestamp", "symbol"]
        if retained_from is None and physical_start and warmup_count:
            before = frame[frame.timestamp < physical_start]
            if not before.empty:
                meter.check((len(warm_times) + len(before)) * 160)
                prior = set(warm_times)
                prior.update(before.timestamp)
                warm_times = sorted(prior)[-warmup_count:]
                if keep_rows:
                    if not materialize:
                        before = before[key_columns]
                    old_size = 0 if warm is None else int(warm.memory_usage(deep=True).sum())
                    meter.check((old_size + int(before.memory_usage(deep=True).sum())) * 3)
                    merged = before if warm is None else pd.concat([warm, before], ignore_index=True)
                    warm = merged[merged.timestamp.isin(warm_times)]
            frame = frame[frame.timestamp >= physical_start]
        if frame.empty:
            continue
        total += len(frame)
        meter.rows = total
        if retained_from is not None:
            times.update(pd.DatetimeIndex(frame.timestamp.unique()))
            found.update(frame.symbol.unique())
            frame = frame.loc[frame.timestamp >= retained_from]
            if frame.empty:
                continue
        raw_bytes += int(frame.memory_usage(deep=True).sum()) + len(frame) * estimated_value_bytes
        meter.check(raw_bytes * 2 + (len(times) + len(found) + 2 * len(frame)) * 128)
        if retained_from is None:
            times.update(pd.DatetimeIndex(frame.timestamp.unique()))
            found.update(frame.symbol.unique())
        else:
            retained_times.update(pd.DatetimeIndex(frame.timestamp.unique()))
        materialized_bars = len(times) if retained_from is None else len(retained_times)
        estimate = 2 * (raw_bytes + 8 * matrices * (materialized_bars + len(warm_times)) * len(found))
        try:
            meter.check(estimate + (len(times) + len(found)) * 128)
        except BudgetExceeded as exc:
            if auxiliary:
                raise BudgetExceeded(f"{exc}。主行情累计 {total} 行，辅助来源 {len(auxiliary)} 个，选列 {len(columns)} 个，"
                                     f"预计合并和研究面板 {estimate / MIB:.1f} MiB") from exc
            raise
        if keep_rows:
            frames.append(frame if materialize else frame[key_columns])
    if not total:
        raise ValueError("选定研究范围内没有数据")
    found.update(frozen_symbols)
    if symbols and set(symbols) - found:
        raise ValueError("部分所选标的在研究区间内无数据")
    if retained_from is not None and not any(stamp >= replay_start for stamp in retained_times):
        raise ValueError("测试区间价格不足")
    warm_bytes = 0 if warm is None else int(warm.memory_usage(deep=True).sum()) + len(warm) * estimated_value_bytes
    materialized_bars = len(times) if retained_from is None else len(retained_times)
    estimate = 2 * (raw_bytes + warm_bytes + 8 * matrices * (materialized_bars + len(warm_times)) * len(found))
    meter.check(estimate)
    effective_start, effective_end = min(times) + delay, max(times) + delay
    plan = dict(dataset_id=record["id"], source_version=record["version"], start=start, end=end,
                requested_range={"start": start, "end": end, "symbols": symbols,
                                 "all_symbols": symbols is None},
                effective_range={"first": effective_start.isoformat(), "last": effective_end.isoformat()},
                symbols=sorted(found), columns=columns, rows=total, timestamps=len(times),
                source_files=record.get("source_files", []), budget=meter.budget.effective(),
                estimated_bytes=estimate, engine=engine, matrices=matrices, safety_multiplier=2,
                candidate_concurrency=1, input_cache_hit=getattr(meter, "input_cache_hit", False),
                warmup_bars=warmup_count, available_warmup_bars=len(warm_times),
                warmup_shortfall=bool(start and len(warm_times) < warmup_count),
                warmup_start=(warm_times[0] + delay).isoformat() if warm_times else None)
    if fundamental:
        plan["fundamental"] = directions
    raw = None
    if keep_rows:
        meter.check(estimate)
        if warm is not None:
            frames.insert(0, warm[warm.symbol.isin(found)])
        raw = pd.concat(frames, ignore_index=True)
    if retained_from is not None:
        warm_bars = sum(stamp < replay_start for stamp in retained_times)
        plan.update(materialized_range={"first": (min(retained_times) + delay).isoformat(),
                                        "last": (max(retained_times) + delay).isoformat()},
                    materialized_rows=len(raw), materialized_timestamps=len(retained_times),
                    warmup_bars=replay_history, available_warmup_bars=warm_bars,
                    warmup_shortfall=warm_bars < replay_history,
                    warmup_start=(min(retained_times) + delay).isoformat() if warm_bars else None)
    if universe:
        plan["stock_universe"] = {**current_universe, **dict(universe.counts)}
        if not universe.counts["eligible"]:
            raise ValueError("应用 A 股、ST 和停牌规则后，研究区间没有合格股票")
    if auxiliary:
        if any(source.get("industry_mode") for _, source in auxiliary):
            plan["industry_clock"] = {
                "bar_delay_seconds": delay.total_seconds(),
                "coverage_start": {"validation": config.validation_start, "test": config.test_start,
                                   "holdout": config.report_start}.get(phase) or effective_start.isoformat(),
            }
        if progress:
            progress({**meter.report(), "phase": "auxiliary"})
        if fundamental:
            from .financial_panel import EventBook, load_source
            calendar = pd.DatetimeIndex(raw.timestamp.unique()).sort_values().as_unit("ns").asi8
            if record.get("shards") and record.get("manifest_schema_version") == 2:
                days = sorted({item["path"][5:15] for item in record["shards"]})
                zone = record.get("partition_timezone", record["timezone"])
                clock = pd.Timestamp(int(calendar[0]), tz="UTC").tz_convert(zone) - delay
                calendar = (pd.DatetimeIndex(days, tz=zone) + (clock - clock.normalize()) + delay).as_unit("ns").asi8
                calendar = calendar[calendar <= effective_end.value]
            else:
                dates = set()
                for block in read_batches(store, record, meter, ["timestamp"], end=physical_end):
                    dates.update(block.timestamp.unique())
                calendar = (pd.DatetimeIndex(sorted(dates)) + delay).as_unit("ns").asi8
            book = EventBook(calendar, meter)
            book.caps = directions["caps"]
            financial = [(r, s) for r, s in auxiliary if r["data_type"] == "financials"]
            others = [(r, s) for r, s in auxiliary if r["data_type"] != "financials"]
            plan["auxiliary_sources"] = attach_sources(store, raw, others, meter, plan, materialize)
            for r, s in financial:
                if progress:
                    progress({**meter.report(), "phase": "financial"})
                plan["auxiliary_sources"].append(load_source(store, r, s, plan, raw, meter, book, materialize))
            plan["financial_schema"] = book.schema
            plan["financial_history"] = {"max_quarters": 400, "daily_warmup": warmup_count,
                                         "event_count": sum(len(rows) for column in book.events.values()
                                                            for rows in column.values())}
            raw.attrs["financial_book"] = book
        else:
            plan["auxiliary_sources"] = attach_sources(store, raw, auxiliary, meter, plan, materialize)
        if materialize and any(source.get("industry_mode") and source["blocked"] for source in plan["auxiliary_sources"]):
            raise ValueError(f"行业分类在 {phase or '研究'} 阶段没有可计算的分组，请检查时点证据和覆盖")
    if auxiliary or universe:
        # Universe filtering alone also creates a fingerprinted archive plan.
        plan.setdefault("auxiliary_sources", [])
        plan["input_fingerprint"] = store.cache_key({"primary": record["id"], "version": record["version"],
                                                     "sources": [source for _, source in auxiliary],
                                                     **({"financial": book.schema, "phase": phase, "end": end,
                                                         "rules": "pit-v1", "scope": job["fundamental"]}
                                                        if fundamental else {}),
                                                     **({"stock_universe": current_universe} if universe else {})})
    if l1:
        plan.setdefault("auxiliary_sources", [])
        plan.update(l1=l1, price=config.reference_price, frequency="1d" if l1["mode"] == "daily" else "1min")
        plan["input_fingerprint"] = store.cache_key([plan.get("input_fingerprint"), record["version"], l1, config.reference_price])
    plan.update(phase=phase or "legacy", indexed_read_start=read_start.isoformat() if read_start else None,
                read_metrics=meter.report())
    return plan, raw if materialize else None


def research_panels(raw, selected, config, strict):
    from .formula import panels
    from .stock_universe import EntryEligibility

    book = raw.attrs.pop("financial_book", None)
    if "_research_eligible" not in raw:
        fields = panels(raw, selected)
        if book is not None:
            fields[config.reference_price].attrs["financial_book"] = book
        return fields, fields[config.execution_price]
    flags = panels(raw, ["_research_eligible", "_research_open", config.execution_price])
    fields = panels(raw, selected)
    eligible = flags["_research_eligible"].eq(True)
    execution = flags[config.execution_price].where(flags["_research_open"].eq(True))
    execution.attrs["entry_eligibility"] = EntryEligibility(eligible)
    prices = {config.reference_price, config.execution_price}
    for name, values in fields.items():
        if book is None and name not in strict and name not in prices:
            values = values.fillna(0)
        fields[name] = values.where(eligible)
    fields[config.reference_price].attrs["stock_universe"] = True
    if book is not None:
        fields[config.reference_price].attrs["financial_book"] = book
    return fields, execution


def indexed_warmup_start(store, record, meter, start, symbols, count):
    import pandas as pd

    zone = record.get("partition_timezone", record.get("timezone", "UTC"))
    if record.get("storage_mode") == "external":
        indexed = [entry.get("verified_partition_date") for entry in record.get("source_files", ())]
        if not indexed or not all(indexed):
            return None
        dates = sorted(set(indexed))
    elif record.get("manifest_schema_version") == 2 and record.get("shards"):
        dates = sorted({shard["path"][5:15] for shard in record["shards"]})
    else:
        return None
    local_date = start.tz_convert(zone).date().isoformat()
    dates = [date for date in dates if date <= local_date]
    last = len(dates)
    while last:
        first = max(0, last - min(max(count, 1), 64))
        lower = pd.Timestamp(dates[first], tz=zone).tz_convert("UTC")
        upper = (pd.Timestamp(dates[last - 1]).date() + pd.Timedelta(days=1))
        upper = min(start - pd.Timedelta(nanoseconds=1),
                    pd.Timestamp(upper, tz=zone).tz_convert("UTC") - pd.Timedelta(nanoseconds=1))
        if lower <= upper:
            observed = set()
            for frame in read_batches(store, record, meter, ["timestamp"], lower, upper, symbols):
                observed.update(frame.timestamp.unique())
                meter.check(len(observed) * 128)
                if len(observed) >= count:
                    return lower
            count -= len(observed)
        last = first
    return utc(pd.Timestamp(dates[0], tz=zone)) if dates else start
