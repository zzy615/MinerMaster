"""Versioned, point-in-time auxiliary fields on the primary bar index."""
from collections import Counter
from contextlib import closing
from keyword import iskeyword
import os
import sqlite3
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from .ingestion import read_batches
from .resources import BudgetExceeded
from .financial_evidence import QUARTER_FIELDS, canonical_symbol, timeline


def bar_delay(record):
    return pd.Timedelta(record["frequency"]) if record.get("timestamp_semantics") == "bar_open" else pd.Timedelta(0)


def sources_for(store, job, primary):
    if job.get("dataset_version") and job["dataset_version"] != primary["version"]:
        raise ValueError("原始主数据版本不一致")
    sources = job.get("auxiliary_sources", [])
    if not isinstance(sources, list):
        raise ValueError("辅助数据集须为列表")
    if primary.get("adapter") == "l1" and job.get("l1"):
        primary = {**primary, "data_type": "bars", "frequency": "1d" if job["l1"]["mode"] == "daily" else "1min"}
    if sources and primary["data_type"] != "bars":
        raise ValueError("多来源研究须选择行情数据集作为主时钟")
    aliases = {field["mapped_to"] for field in primary["fields"]}
    found = []
    for config in sources:
        if not isinstance(config, dict) or set(config) - {"dataset_id", "version", "fields", "time_match", "symbol_map", "max_age_seconds",
                                                         "industry_mode", "signal_time", "financial_mode"}:
            raise ValueError("辅助来源配置包含未知选项")
        ident, version = config.get("dataset_id"), config.get("version")
        if not isinstance(ident, str) or not isinstance(version, str) or not ident or not version or ident == primary["id"]:
            raise ValueError("辅助来源需要与主行情不同的固定数据集及版本")
        record = store.find("dataset", ident)
        if record is None or record["version"] != version:
            raise ValueError(f"辅助数据版本不可用：{ident}@{version}")
        kind = record["data_type"]
        if kind not in {"financials", "bars", "risk_exposure", "risk_returns", "funding", "industry"}:
            raise ValueError(f"辅助数据 {ident} 需要先转为支持的面板")
        semantics = record.get("timestamp_semantics")
        if kind == "financials":
            if "available_at" not in {field["mapped_to"] for field in record["fields"]}:
                raise ValueError(f"辅助财务数据 {ident} 缺少实际可用时间")
        elif kind != "industry" and semantics not in {"bar_open", "bar_close", "event_time", "available_at", "availability"} and not (kind == "bars" and not semantics):
            raise ValueError(f"辅助数据 {ident} 的可用时间语义不明确")
        time_match = config.get("time_match")
        if time_match not in {"exact", "asof"}:
            raise ValueError("辅助来源必须选择精确时点或向后可用时间")
        if (record.get("financial_profile") or record.get("financial_imputation")) and time_match != "asof":
            raise ValueError("时点财务数据须使用向后可用时间匹配")
        if time_match == "exact" and kind == "bars" and pd.Timedelta(primary["frequency"]) != pd.Timedelta(record["frequency"]):
            raise ValueError(f"辅助数据 {ident} 的频率不同，请使用向后可用时间或先转换")
        fields = config.get("fields")
        available = {field["mapped_to"] for field in record["fields"]} - {"timestamp", "symbol", "available_at", "period_end"}
        if record.get("financial_profile"):
            if record["financial_profile"].startswith(("01_", "03_")):
                available |= {field + "__quarter" for field in available & QUARTER_FIELDS}
            available -= {"ann_date", "f_ann_date", "report_type", "comp_type", "end_type", "update_flag"}
            available = {field for field in available if not field.startswith("_")}
        if not isinstance(fields, dict) or not fields or not set(fields) <= available:
            raise ValueError(f"辅助数据 {ident} 缺少所选字段")
        for alias in fields.values():
            if not isinstance(alias, str) or not alias.isidentifier() or iskeyword(alias) or alias in aliases:
                raise ValueError(f"辅助字段别名冲突或无效：{alias}")
            aliases.add(alias)
        mapping = config.get("symbol_map")
        if mapping is not None and (not isinstance(mapping, dict) or not mapping or any(
            not isinstance(key, str) or not key.strip() or not isinstance(value, str) or not value.strip()
            for key, value in mapping.items()
        )):
            raise ValueError("标的映射须为非空的主标的到辅助标的字典")
        age = config.get("max_age_seconds")
        if age is not None and (time_match != "asof" or type(age) is not int or not 1 <= age <= 36500 * 86400):
            raise ValueError("最大匹配时差仅用于向后匹配，须为有效的正整数秒")
        normalized = {"dataset_id": ident, "version": version, "fields": fields, "time_match": time_match,
                      "symbol_map": mapping, "max_age_seconds": age}
        if config.get("financial_mode") is not None:
            from .financial import FINANCIAL_TABLES
            profile = record.get("financial_profile", "")
            if (profile not in FINANCIAL_TABLES
                    or config["financial_mode"] not in {"verified_original", "vendor_disclosure"}
                    or (config["financial_mode"] == "vendor_disclosure"
                        and not profile.startswith(("01_", "02_", "03_", "04_")))):
                raise ValueError("财务披露口径只适用于已识别的四张 Tushare 财务表")
            normalized["financial_mode"] = config["financial_mode"]
        if kind == "industry":
            from .industry import LABEL, industry_settings
            normalized.update(industry_settings(primary, record, config, job))
            if set(fields) != {LABEL} or age is not None:
                raise ValueError("行业来源仅支持 industryID1 分类字段")
            if any(source.get("industry_mode") for _, source in found):
                raise ValueError("任务只可选择一个行业分类来源")
        elif {"industry_mode", "signal_time"} & config.keys():
            raise ValueError("行业对齐配置只用于行业来源")
        found.append((record, normalized))
    return found


def attach_sources(store, raw, sources, meter, plan, materialize):
    if raw.duplicated(["symbol", "timestamp"]).any():
        raise ValueError("主行情包含重复的标的和时间键")
    summaries = []
    for record, config in sources:
        try:
            if config.get("industry_mode"):
                from .industry import attach
                summaries.append(attach(store, raw, record, config, meter, plan, materialize))
            else:
                summaries.append(_attach(store, raw, record, config, meter, plan, materialize))
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"辅助数据 {record['id']} 包含重复的标的和可用时间键") from exc
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorname", "") == "SQLITE_FULL":
                raise BudgetExceeded("辅助数据合并暂存磁盘预算耗尽") from exc
            raise
    return summaries


def _attach(store, raw, record, config, meter, plan, materialize):
    aliases = config["fields"]
    mapping = config["symbol_map"]
    strict = bool(record.get("financial_profile"))
    derived = record.get("financial_imputation")
    vendor = config.get("financial_mode") == "vendor_disclosure"
    diagnostics = Counter()
    if strict or derived:
        mapping = {key: value for key in plan["symbols"]
                   if (value := canonical_symbol(mapping.get(key) if mapping else key))}
        if len(set(mapping.values())) != len(mapping):
            raise ValueError("财务标的映射存在多个主标的指向同一证券")
    if mapping and not set(mapping).intersection(plan["symbols"]):
        raise ValueError(f"辅助数据 {record['id']} 的标的映射未覆盖研究范围")
    symbols = sorted({mapping[key] for key in plan["symbols"] if key in mapping}) if strict or derived or mapping else plan["symbols"]
    declared = record.get("symbols")
    if mapping and declared and (not derived or config["symbol_map"]) and set(symbols) - set(declared):
        raise ValueError(f"辅助数据 {record['id']} 的映射引用了不存在的标的")
    delay = bar_delay(record)
    age = pd.Timedelta(seconds=config["max_age_seconds"]) if config["max_age_seconds"] else None
    exact = config["time_match"] == "exact"
    first, last = raw.timestamp.min(), raw.timestamp.max()
    earliest = first - delay if exact else first - age - delay if age is not None else None
    start_bytes, rows = meter.scanned, 0
    meter.check(plan["estimated_bytes"] + 8 * len(raw) * len(aliases))
    available_column = "available_at" if record["data_type"] == "financials" else "timestamp"
    selected = list(dict.fromkeys(["timestamp", "symbol", available_column, *aliases]))
    sql_columns = ", ".join(f"v{i} REAL" for i in range(len(aliases)))
    values = ",".join("?" for _ in range(2 + len(aliases)))
    match = "=" if exact else "<="
    query = f"SELECT * FROM known WHERE symbol=? AND stamp{match}? ORDER BY stamp DESC LIMIT 1"
    matched, total = 0, 0
    field_counts = dict.fromkeys(aliases.values(), 0)
    visible = raw.timestamp.ge(pd.Timestamp(plan["effective_range"]["first"]))
    if "_research_eligible" in raw:
        visible &= raw["_research_eligible"]
    evidence = record.get("financial_evidence")
    counts = (evidence or {}).get("counts", {})

    def summary():
        blocked = not all(field_counts.values())
        if (strict or derived) and materialize and blocked:
            reason = "财务可用时点覆盖不足" if vendor or derived else "财务首发证据覆盖不足"
            raise ValueError(f"{reason}，所选区间有字段无法用于回测，请查看预检")
        return {**config, "name": record.get("display_name") or record.get("name") or record.get("dataset_slug"),
                "rows_read": rows, "scan_bytes": meter.scanned - start_bytes,
                "matched_rows": matched, "unmatched_rows": total - matched, "coverage": matched / total if total else 0.0,
                **({"first_disclosure": not vendor, "mapped_symbols": len(mapping), "field_matches": field_counts,
                    "evidence_counts": counts, "evidence_available": bool(evidence), "blocked": blocked} if strict else {}),
                **({"financial_imputation": derived, "field_matches": field_counts, "blocked": blocked} if derived else {})}

    if strict and not vendor and not counts.get("verified"):
        total = int(visible.sum())
        return summary()
    with TemporaryDirectory(dir=store.path("staging"), prefix="auxiliary-") as folder:
        with closing(sqlite3.connect(f"{folder}/data.sqlite")) as db:
            db.execute("PRAGMA journal_mode=OFF")
            db.execute("PRAGMA cache_size=-2048")
            pages = (meter.budget.output_bytes - meter.written) // db.execute("PRAGMA page_size").fetchone()[0]
            if pages < 2:
                raise BudgetExceeded("辅助数据合并暂存磁盘预算不足")
            db.execute(f"PRAGMA max_page_count={pages}")
            db.execute(f"CREATE TABLE known(symbol TEXT, stamp INTEGER, {sql_columns}, PRIMARY KEY(symbol, stamp)) WITHOUT ROWID")
            if strict:
                if vendor:
                    from .vendor_financial import vendor_snapshots
                    source = vendor_snapshots(store, record, aliases, symbols, last, meter, plan["estimated_bytes"], diagnostics)
                else:
                    source = timeline(store, record, aliases, symbols, last, meter)
                db.executemany(f"INSERT INTO known VALUES ({values})", source)
                rows = db.execute("SELECT COUNT(*) FROM known").fetchone()[0]
            reader = () if strict else read_batches(store, record, meter, selected, earliest, last - delay, symbols)
            for batch in reader:
                meter.check(plan["estimated_bytes"] + int(batch.memory_usage(deep=True).sum()) * 3)
                stamps = pd.to_datetime(batch[available_column], utc=True, errors="raise") + delay
                if stamps.isna().any():
                    raise ValueError(f"辅助数据 {record['id']} 有缺失的可用时间")
                numeric = batch[list(aliases)].apply(pd.to_numeric, errors="raise").astype(float)
                db.executemany(f"INSERT INTO known VALUES ({values})",
                               ((symbol, stamp.value, *data) for symbol, stamp, data in
                                zip(batch.symbol, stamps, numeric.itertuples(index=False, name=None))))
                rows += len(batch)
            db.commit()
            meter.output(os.path.getsize(f"{folder}/data.sqlite"))
            if vendor or derived:
                total = int(visible.sum())
                eligible = visible.to_numpy()
                stamps = raw.timestamp.dt.as_unit("ns").array.asi8
                output = np.full((len(raw), len(aliases)), np.nan) if materialize else None
                for symbol, positions in raw.groupby("symbol", sort=False).indices.items():
                    meter.check(plan["estimated_bytes"])
                    observations = db.execute("SELECT stamp," + ",".join(f"v{i}" for i in range(len(aliases)))
                                              + " FROM known WHERE symbol=? ORDER BY stamp", (mapping.get(symbol),)).fetchall()
                    if not observations:
                        continue
                    event_stamps = np.array([row[0] for row in observations], dtype=np.int64)
                    index = np.searchsorted(event_stamps, stamps[positions], side="right") - 1
                    valid = index >= 0
                    if age is not None:
                        valid &= stamps[positions] - event_stamps[index] <= age.value
                    positions, selected_index = positions[valid], index[valid]
                    counted = eligible[positions]
                    values_at_time = np.array([row[1:] for row in observations], dtype=float)[selected_index]
                    matched += int(counted.sum())
                    for alias, count in zip(field_counts, np.isfinite(values_at_time[counted]).sum(axis=0)):
                        field_counts[alias] += int(count)
                    if output is not None:
                        output[positions] = values_at_time
                if output is not None:
                    raw[list(aliases.values())] = output
                return {**summary(), **({"vendor_diagnostics": dict(diagnostics)} if vendor else {})}
            if materialize:
                for alias in aliases.values():
                    raw[alias] = float("nan")
            for start in range(0, len(raw), meter.budget.batch_rows):
                meter.check(plan["estimated_bytes"])
                stop = min(start + meter.budget.batch_rows, len(raw))
                payload = []
                for symbol, stamp, counted in zip(raw.symbol.iloc[start:stop], raw.timestamp.iloc[start:stop],
                                                   visible.iloc[start:stop]):
                    key = mapping.get(symbol) if strict or mapping else symbol
                    entry = db.execute(query, (key, stamp.value)).fetchone() if key is not None else None
                    valid = entry is not None and (age is None or stamp.value - entry[1] <= age.value)
                    if counted:
                        total += 1
                        matched += int(valid)
                        if strict and valid:
                            for alias, value in zip(field_counts, entry[2:]):
                                field_counts[alias] += value is not None
                    if materialize:
                        payload.append(entry[2:] if valid else (None,) * len(aliases))
                if materialize:
                    raw.loc[raw.index[start:stop], list(aliases.values())] = pd.DataFrame(
                        payload, index=raw.index[start:stop], columns=list(aliases.values()), dtype=float,
                    )
    return summary()
