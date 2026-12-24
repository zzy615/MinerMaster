"""Projected minute snapshots and bounded daily reductions. No disk panels."""
import re
import pandas as pd

from .ingestion import read_batches


def validate(record, job, config):
    spec = job.get("l1")
    if record["data_type"] != "orderbook":
        if spec:
            raise ValueError("非盘口主源不能使用 L1 配置")
        return
    if (record.get("adapter") != "l1" or record.get("book_kind") != "snapshot"
            or record.get("frequency") not in ("1min", "1m") or record.get("timezone") != "Asia/Shanghai"
            or job.get("engine") != "minermaster" or not isinstance(spec, dict)
            or spec.get("mode") not in ("minute", "daily","intraday","factor_daily")):
        raise ValueError("请选择 MinerMaster 中国 L1 分钟快照及研究模式")
    if spec.get("parallelism", "auto") not in ("auto", "fast", "serial"):
        raise ValueError("无效的日频线程配置")
    if job.get("dataset_version") != record["version"]:
        raise ValueError("L1 数据版本不匹配")
    available = {f["mapped_to"] for f in record["fields"]
                 if re.match(r"u?int|float|bool", f["dtype"].lower())}
    price = config.reference_price
    if (price != config.execution_price or price not in available or
            not re.fullmatch(r"last_px|mid_px|(?:bid|ask)_px_[1-5]|vwap_1m|close", price)):
        raise ValueError("请从源列选择有效的 L1 标签和回测价格")
    if price == "mid_px" and not {"bid_px_1","ask_px_1"} <= available:
        raise ValueError("中间价需要有效买卖一档")
    extra = {v for src in job.get("auxiliary_sources", []) if isinstance(src, dict) for v in src.get("fields", {}).values()}
    if not job.get("fields") or set(job["fields"]) - available - extra:
        raise ValueError("L1 研究字段缺失或不是数值列")
    if spec.get("version")==2:
        from .l1_signals import validate as validate_v2
        return validate_v2(spec,job,config,available)
    if spec.get("mode") not in ("minute","daily") or "version" in spec:
        raise ValueError("L1 研究版本无效")
    rules = spec.get("rules", {})
    if not isinstance(rules, dict):
        raise ValueError("聚合规则无效")
    for col, rule in rules.items():
        if (spec["mode"] != "daily" or col not in available or col not in job["fields"]
                or col == price or rule not in ("mean", "min", "max", "last", "sum")
                or rule == "sum" and not col.startswith("delta_")
                or col.startswith("cum_") and rule != "last"):
            raise ValueError("非法日频聚合规则 " + col)
    return spec


def reduce_day(frame, spec, price, columns):
    frame = frame.sort_values(["symbol", "timestamp"])
    if frame.duplicated(["symbol","timestamp"]).any():
        raise ValueError("重复的 L1 股票时间键")
    local = frame.timestamp.dt.tz_convert("Asia/Shanghai")
    minutes = local.dt.hour * 60 + local.dt.minute
    if not ((minutes.between(570,690) | minutes.between(780,900)) & local.eq(local.dt.floor("min"))).all():
        raise ValueError("快照不属于交易分钟")
    for col in set(frame) & {"mid_px", "last_px", price}:
        frame[col] = frame[col].where(frame[col].gt(0))
    if "mid_px" in columns:
        frame["mid_px"] = frame.mid_px.where(frame.bid_px_1.gt(0) & frame.ask_px_1.ge(frame.bid_px_1))
    if spec["mode"] == "minute":
        return frame[columns]
    if minutes.min() > 571 or minutes.max() < 897:
        raise ValueError("L1 交易日缺少开盘或尾盘快照")
    grouped = frame.groupby("symbol", sort=False)
    result = {}
    for col in set(columns) - {"timestamp","symbol"}:
        rule = spec.get("rules", {}).get(col, "sum" if col.startswith("delta_") and col != price else "last")
        if col.startswith("cum_") and grouped[col].diff().lt(0).any():
            raise ValueError("日内累计值回退 " + col)
        result[col] = grouped[col].sum(min_count=1) if rule == "sum" else grouped[col].agg(rule)
    out = pd.DataFrame(result).reset_index()
    out["timestamp"] = local.iloc[0].normalize().tz_convert("UTC") + pd.Timedelta(hours=15)
    return out[columns]


def batches(store, record, meter, columns, start, end, symbols, *, spec, price):
    source = list(columns)
    if "mid_px" in columns:
        source = list(dict.fromkeys(source + ["bid_px_1", "ask_px_1"]))
    daily = spec["mode"] == "daily"
    lower = start.tz_convert("Asia/Shanghai").normalize().tz_convert("UTC") if daily and start is not None else start
    meter.enable_l1()
    if daily:
        from .l1_daily import partitions, run
        files = partitions(store, record, columns, start, end, symbols, price)
        if files is not None:
            yield from run(files, columns, spec, meter)
            return
    active, parts, count = None, [], 0
    for batch in read_batches(store, record, meter, source, lower, end, symbols):
        for day, chunk in batch.groupby(batch.timestamp.dt.tz_convert("Asia/Shanghai").dt.normalize()):
            close = day.tz_convert("UTC") + pd.Timedelta(hours=15)
            if daily and (close > end or start is not None and close < start):
                continue
            if active is not None and day < active:
                raise ValueError("L1 数据需按交易日升序分片")
            if active is not None and day != active:
                yield reduce_day(pd.concat(parts, ignore_index=True), spec, price, columns)
                parts, count = [], 0
            active = day
            count += len(chunk)
            meter.check(count * (100 + len(source)*8) * 3)
            parts.append(chunk)
    if parts:
        yield reduce_day(pd.concat(parts, ignore_index=True), spec, price, columns)
